"""First-class asynchronous facade for agent-control-plane."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from agent_control_plane.engine.token_budget_tracker import TokenBudgetTracker
from uuid import UUID

from sqlalchemy.exc import StatementError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from agent_control_plane._projections import (
    checkpoints_from_events,
    count_budget_denials,
    find_checkpoint,
    plan_progress_from_events,
)
from agent_control_plane._scorecard import ScorecardAcc, accumulate_scorecard_event, finalize_scorecard, normalize_utc
from agent_control_plane._session_end import abort_details_from_payload, replace_unserializable, session_end_fields
from agent_control_plane.engine.concurrency import CycleAlreadyActiveError
from agent_control_plane.engine.state_integrity import (
    SessionStateIntegrityError,
    validate_session_integrity,
    violations_payload,
)
from agent_control_plane.models.reference import Base, register_models
from agent_control_plane.models.registry import RegistryProtocol, ScopedModelRegistry, registry_scope
from agent_control_plane.storage.sqlalchemy_async import AsyncSqlAlchemyUnitOfWork
from agent_control_plane.sync import (
    CMD_ABORT_SESSION,
    CMD_APPROVE_TICKET,
    CMD_CLOSE_SESSION,
    CMD_CREATE_PROPOSAL,
    CMD_CREATE_TICKET,
    CMD_DENY_TICKET,
    CMD_EMIT,
    CMD_OPEN_SESSION,
    CMD_REVOKE_TICKET,
    AppEventMapper,
    ApprovalTicketUpdateFields,
    KillResult,
    SessionLifecycleResult,
    UnknownAppEventError,
    guardrail_event_kind,
    kill_command_operation,
)
from agent_control_plane.types.agentic import (
    ControlPlaneScorecard,
    EvaluationResult,
    Goal,
    GuardrailDecision,
    HandoffResult,
    Plan,
    PlanProgress,
    PlanStep,
    RollbackResult,
    SessionCheckpoint,
)
from agent_control_plane.types.approvals import ApprovalScope, ApprovalTicket
from agent_control_plane.types.enums import (
    AbortReason,
    ApprovalDecisionType,
    ApprovalStatus,
    EvaluationDecision,
    EventKind,
    ExecutionMode,
    GoalStatus,
    GuardrailPhase,
    KillSwitchScope,
    PlanStepStatus,
    ProposalStatus,
    SessionStatus,
    UnknownAppEventPolicy,
)
from agent_control_plane.types.frames import EmitMetadata, EventFrame, EventMetadata
from agent_control_plane.types.ids import AgentId, IdempotencyKey
from agent_control_plane.types.proposals import ActionProposal
from agent_control_plane.types.query import Page, SessionHealth, StateChange, StateChangePage
from agent_control_plane.types.run_handle import RunHandle
from agent_control_plane.types.sessions import SessionState

logger = logging.getLogger(__name__)


@dataclass
class _OwnedEngine:
    """The engine a facade created itself (if any): lazy schema creation and disposal."""

    engine: AsyncEngine | None = None
    initialized: bool = False
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def ensure_schema(self, registry: RegistryProtocol) -> None:
        if self.engine is None or self.initialized:
            return
        async with self.lock:
            if not self.initialized:
                with registry_scope(registry):
                    async with self.engine.begin() as conn:
                        await conn.run_sync(Base.metadata.create_all)
                self.initialized = True

    async def dispose(self) -> None:
        if self.engine is not None:
            await self.engine.dispose()


# Type alias for the session_scope callable passed to gateways
_SessionScope = Callable[[], AbstractAsyncContextManager[AsyncSession]]
_UowFactory = Callable[[AsyncSession], AsyncSqlAlchemyUnitOfWork]


class _AsyncGatewayBase:
    """Shared helpers for async gateways."""

    def __init__(self, session_scope: _SessionScope, uow_factory: _UowFactory) -> None:
        self._session_scope = session_scope
        self._uow_factory = uow_factory

    async def _cached(
        self,
        uow: AsyncSqlAlchemyUnitOfWork,
        command_id: IdempotencyKey | None,
        operation: str,
    ) -> dict[str, object] | None:
        if command_id is None:
            return None
        cached = await uow.command_repo.get_command(str(command_id))
        if cached is None:
            return None
        if cached.operation != operation:
            raise ValueError(f"Command id {command_id} already used for operation {cached.operation}")
        return cached.result

    async def _record(
        self,
        uow: AsyncSqlAlchemyUnitOfWork,
        command_id: IdempotencyKey | None,
        operation: str,
        result: dict[str, object],
        *,
        session_id: UUID | None = None,
    ) -> None:
        if command_id is None:
            return
        await uow.command_repo.record_command(str(command_id), operation, result, session_id=session_id)

    async def _emit_event(
        self,
        session_id: UUID,
        event_kind: EventKind,
        payload: dict[str, object],
        *,
        state_bearing: bool = False,
        metadata: EventMetadata | None = None,
    ) -> int:
        async with self._session_scope() as db:
            uow = self._uow_factory(db)
            seq = await uow.event_repo.append(
                session_id=session_id,
                event_kind=event_kind,
                payload=dict(payload),
                state_bearing=state_bearing,
                metadata=metadata,
            )
            await uow.commit()
            return seq

    async def _replay_events(self, session_id: UUID, *, limit: int = 10_000) -> list[EventFrame]:
        async with self._session_scope() as db:
            uow = self._uow_factory(db)
            return await uow.event_repo.replay(session_id, after_seq=0, limit=limit)

    async def _list_sessions(
        self, *, statuses: list[SessionStatus] | None = None, limit: int = 50
    ) -> list[SessionState]:
        async with self._session_scope() as db:
            uow = self._uow_factory(db)
            return await uow.session_repo.list_sessions(statuses=statuses, limit=limit)

    async def _get_pending_tickets(self, session_id: UUID | None = None) -> list[ApprovalTicket]:
        async with self._session_scope() as db:
            uow = self._uow_factory(db)
            return await uow.approval_repo.get_pending_tickets(session_id)


class AsyncSessionGateway(_AsyncGatewayBase):
    """Session lifecycle, event emission, and kill switches."""

    def __init__(
        self,
        session_scope: _SessionScope,
        uow_factory: _UowFactory,
        mapper: AppEventMapper | None,
        unknown_policy: UnknownAppEventPolicy,
    ) -> None:
        super().__init__(session_scope, uow_factory)
        self._mapper = mapper
        self._unknown_policy = unknown_policy

    async def open_session(
        self,
        name: str,
        *,
        max_cost: Decimal = Decimal("10000"),
        max_action_count: int = 50,
        execution_mode: ExecutionMode = ExecutionMode.DRY_RUN,
        command_id: IdempotencyKey | None = None,
    ) -> UUID:
        """Create a session. Raises ``DuplicateSessionNameError`` if ``name`` was ever used before."""
        async with self._session_scope() as db:
            uow = self._uow_factory(db)
            cached = await self._cached(uow, command_id, CMD_OPEN_SESSION)
            if cached is not None:
                raw = cached.get("session_id")
                if not isinstance(raw, str):
                    raise ValueError("Invalid cached idempotency payload for open_session")
                return UUID(raw)
            cs = await uow.session_repo.create_session(
                session_name=name,
                status=SessionStatus.CREATED,
                execution_mode=execution_mode,
                max_cost=max_cost,
                max_action_count=max_action_count,
            )
            await uow.session_repo.create_seq_counter(cs.id)
            await self._record(uow, command_id, CMD_OPEN_SESSION, {"session_id": str(cs.id)}, session_id=cs.id)
            await uow.commit()
            return cs.id

    async def close_session(
        self,
        session_id: UUID,
        *,
        final_event_kind: EventKind | None = None,
        payload: dict[str, object] | None = None,
        command_id: IdempotencyKey | None = None,
    ) -> SessionLifecycleResult:
        """End a session, writing ``final_event_kind`` (if given) in the same transaction.

        The status is ``completed``, or ``aborted`` when ``final_event_kind`` is
        ``SESSION_ABORTED``; the abort details then come from the payload's ``abort_reason``
        or ``reason``. A session that is already aborted stays aborted.
        """
        async with self._session_scope() as db:
            uow = self._uow_factory(db)
            cached = await self._cached(uow, command_id, CMD_CLOSE_SESSION)
            if cached is not None:
                return SessionLifecycleResult.model_validate(cached)
            await self._end_session(uow, session_id, final_event_kind, payload, abort_details_from_payload(payload))
            session = await uow.session_repo.get_session(session_id)
            if session is None:
                raise ValueError(f"Session not found after completion: {session_id}")
            result = SessionLifecycleResult(session=session, events_appended=int(final_event_kind is not None))
            await self._record(
                uow, command_id, CMD_CLOSE_SESSION, result.model_dump(mode="json"), session_id=session_id
            )
            await uow.commit()
            return result

    async def abort_session(
        self,
        session_id: UUID,
        *,
        reason: str = "Session aborted",
        abort_reason: AbortReason = AbortReason.OPERATOR_REQUEST,
        command_id: IdempotencyKey | None = None,
    ) -> SessionLifecycleResult:
        async with self._session_scope() as db:
            uow = self._uow_factory(db)
            cached = await self._cached(uow, command_id, CMD_ABORT_SESSION)
            if cached is not None:
                return SessionLifecycleResult.model_validate(cached)
            await uow.session_repo.update_session(
                session_id,
                status=SessionStatus.ABORTED,
                abort_reason=abort_reason,
                abort_details=reason,
                active_cycle_id=None,
                updated_at=datetime.now(UTC),
            )
            session = await uow.session_repo.get_session(session_id)
            if session is None:
                raise ValueError(f"Session not found after abort: {session_id}")
            result = SessionLifecycleResult(session=session)
            await self._record(
                uow, command_id, CMD_ABORT_SESSION, result.model_dump(mode="json"), session_id=session_id
            )
            await uow.commit()
            return result

    async def _end_session(
        self,
        uow: AsyncSqlAlchemyUnitOfWork,
        session_id: UUID,
        final_event_kind: EventKind | None,
        payload: Mapping[str, Any] | None,
        abort_details: str | None,
    ) -> None:
        """Write the final status and event into the caller's transaction."""
        current = await uow.session_repo.get_session_for_update(session_id)
        await uow.session_repo.update_session(
            session_id, **session_end_fields(current.status, final_event_kind, abort_details)
        )
        if final_event_kind is not None:
            await uow.event_repo.append(
                session_id=session_id,
                event_kind=final_event_kind,
                payload=dict(payload or {}),
                state_bearing=True,
            )

    async def _abort_run(
        self, session_id: UUID, exc: BaseException, tags: Mapping[str, Any], *, body_finished: bool
    ) -> None:
        """Record a run that raised or was interrupted, keeping the error even if a tag cannot be stored."""
        try:
            await self._write_run_abort(session_id, exc, tags, body_finished=body_finished)
        except StatementError:
            storable = replace_unserializable(tags)
            if storable is None:
                raise
            await self._write_run_abort(session_id, exc, storable, body_finished=body_finished)

    async def _write_run_abort(
        self, session_id: UUID, exc: BaseException, tags: Mapping[str, Any], *, body_finished: bool
    ) -> None:
        error = repr(exc)
        async with self._session_scope() as db:
            uow = self._uow_factory(db)
            if body_finished:
                session = await uow.session_repo.get_session_for_update(session_id)
                if session.status == SessionStatus.COMPLETED:
                    return  # interrupted after the successful close had already committed
            await self._end_session(uow, session_id, EventKind.SESSION_ABORTED, {"abort_reason": error, **tags}, error)
            await uow.commit()

    async def emit(
        self,
        session_id: UUID,
        event_kind: EventKind,
        payload: dict[str, object],
        *,
        state_bearing: bool = False,
        metadata: EmitMetadata | None = None,
    ) -> int:
        meta = metadata or EmitMetadata()
        async with self._session_scope() as db:
            uow = self._uow_factory(db)
            cached = await self._cached(uow, meta.command_id, CMD_EMIT)
            if cached is not None:
                seq = cached.get("seq")
                if not isinstance(seq, int):
                    raise ValueError("Invalid cached idempotency payload for emit")
                return seq
            seq = await uow.event_repo.append(
                session_id=session_id,
                event_kind=event_kind,
                payload=dict(payload),
                state_bearing=state_bearing,
                metadata=meta.as_event_metadata(),
            )
            await self._record(uow, meta.command_id, CMD_EMIT, {"seq": seq}, session_id=session_id)
            await uow.commit()
            return seq

    async def emit_app(
        self,
        session_id: UUID,
        event_name: str,
        payload: Mapping[str, object],
        *,
        state_bearing: bool | None = None,
        agent_id: AgentId | None = None,
        correlation_id: UUID | None = None,
        idempotency_key: IdempotencyKey | None = None,
    ) -> int | None:
        if self._mapper is None:
            raise ValueError("No app event mapper configured")
        mapped = self._mapper.map_event(event_name, payload)
        if mapped is None:
            if self._unknown_policy == UnknownAppEventPolicy.IGNORE:
                return None
            raise UnknownAppEventError(f"Unknown app event: {event_name}")
        return await self.emit(
            session_id=session_id,
            event_kind=mapped.event_kind,
            payload=mapped.payload,
            state_bearing=mapped.state_bearing if state_bearing is None else state_bearing,
            metadata=EmitMetadata(
                agent_id=mapped.agent_id if agent_id is None else agent_id,
                correlation_id=mapped.correlation_id if correlation_id is None else correlation_id,
                routing_decision=mapped.routing_decision,
                routing_reason=mapped.routing_reason,
                idempotency_key=mapped.idempotency_key if idempotency_key is None else idempotency_key,
            ),
        )

    async def replay(self, session_id: UUID, *, after_seq: int = 0, limit: int = 100) -> list[EventFrame]:
        async with self._session_scope() as db:
            uow = self._uow_factory(db)
            return await uow.event_repo.replay(session_id, after_seq=after_seq, limit=limit)

    async def get_session(self, session_id: UUID) -> SessionState | None:
        async with self._session_scope() as db:
            uow = self._uow_factory(db)
            return await uow.session_repo.get_session(session_id)

    async def kill_session(
        self,
        session_id: UUID,
        *,
        reason: str = "Kill switch triggered",
        command_id: IdempotencyKey | None = None,
    ) -> KillResult:
        return await self._trigger_kill(
            KillSwitchScope.SESSION_ABORT, session_id=session_id, reason=reason, command_id=command_id
        )

    async def kill_system(self, *, reason: str = "System halt", command_id: IdempotencyKey | None = None) -> KillResult:
        return await self._trigger_kill(KillSwitchScope.SYSTEM_HALT, reason=reason, command_id=command_id)

    async def _trigger_kill(
        self,
        scope: KillSwitchScope,
        *,
        session_id: UUID | None = None,
        reason: str = "Kill switch triggered",
        command_id: IdempotencyKey | None = None,
    ) -> KillResult:
        async with self._session_scope() as db:
            uow = self._uow_factory(db)
            operation = kill_command_operation(scope)
            cached = await self._cached(uow, command_id, operation)
            if cached is not None:
                return KillResult.model_validate(cached)
            if scope == KillSwitchScope.SESSION_ABORT:
                if session_id is None:
                    raise ValueError("session_id required for session_abort")
                await uow.session_repo.update_session(
                    session_id,
                    status=SessionStatus.ABORTED,
                    abort_reason=AbortReason.KILL_SWITCH,
                    abort_details=reason,
                    active_cycle_id=None,
                    updated_at=datetime.now(UTC),
                )
                denied = await uow.approval_repo.deny_all_pending(session_id)
                await uow.event_repo.append(
                    session_id,
                    EventKind.SESSION_ABORTED,
                    {"reason": reason, "tickets_denied": denied},
                    state_bearing=True,
                )
                result = KillResult(scope=KillSwitchScope.SESSION_ABORT, session_id=session_id, tickets_denied=denied)
                await self._record(uow, command_id, operation, result.model_dump(mode="json"), session_id=session_id)
                await uow.commit()
                return result
            if scope == KillSwitchScope.SYSTEM_HALT:
                sessions = await uow.session_repo.list_sessions(statuses=[SessionStatus.ACTIVE, SessionStatus.CREATED])
                denied_total = 0
                for cs in sessions:
                    await uow.session_repo.update_session(
                        cs.id,
                        status=SessionStatus.ABORTED,
                        abort_reason=AbortReason.KILL_SWITCH,
                        abort_details=reason,
                        active_cycle_id=None,
                        updated_at=datetime.now(UTC),
                    )
                    denied_total += await uow.approval_repo.deny_all_pending(cs.id)
                    await uow.event_repo.append(
                        cs.id,
                        EventKind.KILL_SWITCH_TRIGGERED,
                        {"scope": "system_halt", "reason": reason},
                        state_bearing=True,
                    )
                result = KillResult(
                    scope=KillSwitchScope.SYSTEM_HALT, sessions_aborted=len(sessions), tickets_denied=denied_total
                )
                await self._record(uow, command_id, operation, result.model_dump(mode="json"))
                await uow.commit()
                return result
            raise ValueError(f"Unsupported kill scope: {scope}")


class AsyncLifecycleGateway(_AsyncGatewayBase):
    """Async-specific session state transitions and cycle management."""

    @staticmethod
    async def _assert_integrity(uow: AsyncSqlAlchemyUnitOfWork, cs: SessionState) -> None:
        """Record and raise if persisted session state violates an invariant."""
        violations = validate_session_integrity(cs)
        if not violations:
            return
        await uow.event_repo.append(
            session_id=cs.id,
            event_kind=EventKind.SESSION_STATE_INVALID,
            payload=violations_payload(violations),
            state_bearing=True,
        )
        await uow.commit()
        raise SessionStateIntegrityError(violations)

    async def activate_session(self, session_id: UUID) -> SessionLifecycleResult:
        async with self._session_scope() as db:
            uow = self._uow_factory(db)
            cs = await uow.session_repo.get_session_for_update(session_id)
            if cs.status != SessionStatus.CREATED:
                raise ValueError(f"Cannot activate session in state {cs.status}")
            if cs.killed_at is not None:
                raise ValueError(f"Cannot activate a killed session (killed_at={cs.killed_at})")
            await self._assert_integrity(uow, cs)
            now = datetime.now(UTC)
            await uow.session_repo.update_session(
                session_id, status=SessionStatus.ACTIVE, started_at=now, updated_at=now
            )
            await uow.commit()
            session = await uow.session_repo.get_session(session_id)
            if session is None:
                raise ValueError(f"Session not found after activation: {session_id}")
            return SessionLifecycleResult(session=session)

    async def pause_session(self, session_id: UUID) -> SessionLifecycleResult:
        async with self._session_scope() as db:
            uow = self._uow_factory(db)
            cs = await uow.session_repo.get_session_for_update(session_id)
            if cs.status != SessionStatus.ACTIVE:
                raise ValueError(f"Cannot pause session in state {cs.status}")
            await uow.session_repo.update_session(session_id, status=SessionStatus.PAUSED, updated_at=datetime.now(UTC))
            await uow.commit()
            session = await uow.session_repo.get_session(session_id)
            if session is None:
                raise ValueError(f"Session not found after pause: {session_id}")
            return SessionLifecycleResult(session=session)

    async def resume_session(
        self,
        session_id: UUID,
        resolved_parameters: dict[str, Any] | None = None,
    ) -> SessionLifecycleResult:
        async with self._session_scope() as db:
            uow = self._uow_factory(db)
            cs = await uow.session_repo.get_session_for_update(session_id)
            if cs.status not in {SessionStatus.PAUSED, SessionStatus.SUSPENDED_FOR_CLARIFICATION}:
                raise ValueError(f"Cannot resume session in state {cs.status}")
            if cs.killed_at is not None:
                raise ValueError(f"Cannot resume a killed session (killed_at={cs.killed_at})")

            if cs.status == SessionStatus.SUSPENDED_FOR_CLARIFICATION:
                if not resolved_parameters:
                    raise ValueError("Resolved parameters are required to resume a session suspended for clarification")

                await uow.event_repo.append(
                    session_id=session_id,
                    event_kind=EventKind.CLARIFICATION_RESOLVED,
                    payload={"resolved_parameters": resolved_parameters},
                    state_bearing=True,
                )
            await self._assert_integrity(uow, cs)
            await uow.session_repo.update_session(session_id, status=SessionStatus.ACTIVE, updated_at=datetime.now(UTC))
            await uow.commit()
            session = await uow.session_repo.get_session(session_id)
            if session is None:
                raise ValueError(f"Session not found after resume: {session_id}")
            return SessionLifecycleResult(session=session)

    async def unkill_session(self, session_id: UUID) -> SessionLifecycleResult:
        """Clear the killed_at flag, re-enabling resume/activate for an operator-reviewed session."""
        async with self._session_scope() as db:
            uow = self._uow_factory(db)
            await uow.session_repo.update_session(session_id, killed_at=None, updated_at=datetime.now(UTC))
            await uow.commit()
            session = await uow.session_repo.get_session(session_id)
            if session is None:
                raise ValueError(f"Session not found: {session_id}")
            return SessionLifecycleResult(session=session)

    async def set_active_cycle(self, session_id: UUID, cycle_id: UUID | None) -> None:
        async with self._session_scope() as db:
            uow = self._uow_factory(db)
            await uow.session_repo.set_active_cycle(session_id, cycle_id)
            await uow.commit()

    async def acquire_cycle(self, session_id: UUID, cycle_id: UUID) -> None:
        async with self._session_scope() as db:
            uow = self._uow_factory(db)
            cs = await uow.session_repo.get_session_for_update(session_id)
            if cs.active_cycle_id is not None:
                raise CycleAlreadyActiveError(f"Session {session_id} already has active cycle {cs.active_cycle_id}")
            await uow.session_repo.set_active_cycle(session_id, cycle_id)
            await uow.commit()

    async def release_cycle(self, session_id: UUID) -> None:
        await self.set_active_cycle(session_id, None)


class AsyncApprovalGateway(_AsyncGatewayBase):
    """Approval tickets, action proposals, and expiry."""

    async def create_ticket(
        self,
        session_id: UUID,
        proposal_id: UUID,
        timeout_at: datetime,
        *,
        command_id: IdempotencyKey | None = None,
    ) -> ApprovalTicket:
        async with self._session_scope() as db:
            uow = self._uow_factory(db)
            cached = await self._cached(uow, command_id, CMD_CREATE_TICKET)
            if cached is not None:
                return ApprovalTicket.model_validate(cached)
            ticket = await uow.approval_repo.create_ticket(session_id, proposal_id, timeout_at)
            await self._record(
                uow, command_id, CMD_CREATE_TICKET, ticket.model_dump(mode="json"), session_id=session_id
            )
            await uow.commit()
            return ticket

    async def create_proposal(
        self,
        proposal: ActionProposal,
        *,
        command_id: IdempotencyKey | None = None,
    ) -> ActionProposal:
        async with self._session_scope() as db:
            uow = self._uow_factory(db)
            cached = await self._cached(uow, command_id, CMD_CREATE_PROPOSAL)
            if cached is not None:
                return ActionProposal.model_validate(cached)
            created = await uow.proposal_repo.create_proposal(proposal)
            await self._record(
                uow, command_id, CMD_CREATE_PROPOSAL, created.model_dump(mode="json"), session_id=proposal.session_id
            )
            await uow.commit()
            return created

    async def approve_ticket(
        self,
        ticket_id: UUID,
        *,
        decided_by: str = "operator",
        reason: str | None = None,
        decision_type: ApprovalDecisionType = ApprovalDecisionType.ALLOW_ONCE,
        scope: ApprovalScope | None = None,
        command_id: IdempotencyKey | None = None,
    ) -> ApprovalTicket:
        s = scope or ApprovalScope()
        async with self._session_scope() as db:
            uow = self._uow_factory(db)
            cached = await self._cached(uow, command_id, CMD_APPROVE_TICKET)
            if cached is not None:
                return ApprovalTicket.model_validate(cached)
            ticket = await uow.approval_repo.get_pending_ticket_for_update(ticket_id)
            fields: ApprovalTicketUpdateFields = {
                "status": ApprovalStatus.APPROVED,
                "decision_type": decision_type,
                "decided_by": decided_by,
                "decision_reason": reason,
                "decided_at": datetime.now(UTC),
            }
            if decision_type == ApprovalDecisionType.ALLOW_FOR_SESSION:
                fields["scope_resource_ids"] = s.resource_ids if s.resource_ids else None
                fields["scope_max_cost"] = s.max_cost
                fields["scope_max_count"] = s.max_count
                fields["scope_expiry"] = s.expiry
            await uow.approval_repo.update_ticket(ticket_id, **fields)
            await uow.proposal_repo.update_status(ticket.proposal_id, ProposalStatus.APPROVED)
            result = ticket.model_copy(update=fields)
            await self._record(
                uow, command_id, CMD_APPROVE_TICKET, result.model_dump(mode="json"), session_id=ticket.session_id
            )
            await uow.commit()
            return result

    async def deny_ticket(
        self,
        ticket_id: UUID,
        *,
        reason: str = "",
        command_id: IdempotencyKey | None = None,
    ) -> ApprovalTicket:
        async with self._session_scope() as db:
            uow = self._uow_factory(db)
            cached = await self._cached(uow, command_id, CMD_DENY_TICKET)
            if cached is not None:
                return ApprovalTicket.model_validate(cached)
            ticket = await uow.approval_repo.get_pending_ticket_for_update(ticket_id)
            fields: ApprovalTicketUpdateFields = {
                "status": ApprovalStatus.DENIED,
                "decision_reason": reason,
                "decided_at": datetime.now(UTC),
            }
            await uow.approval_repo.update_ticket(ticket_id, **fields)
            await uow.proposal_repo.update_status(ticket.proposal_id, ProposalStatus.DENIED)
            result = ticket.model_copy(update=fields)
            await self._record(
                uow, command_id, CMD_DENY_TICKET, result.model_dump(mode="json"), session_id=ticket.session_id
            )
            await uow.commit()
            return result

    async def revoke_ticket(
        self,
        ticket_id: UUID,
        *,
        revoked_by: str = "system",
        reason: str = "",
        trigger: str = "manual",
        command_id: IdempotencyKey | None = None,
    ) -> ApprovalTicket:
        """Revoke an approved ticket, resetting the proposal to PENDING for re-approval.

        The caller is responsible for re-issuing a ticket via create_ticket() if manual
        re-approval is needed. This method only revokes; it does not create a new ticket.
        """
        async with self._session_scope() as db:
            uow = self._uow_factory(db)
            cached = await self._cached(uow, command_id, CMD_REVOKE_TICKET)
            if cached is not None:
                return ApprovalTicket.model_validate(cached)
            ticket = await uow.approval_repo.get_ticket_for_update(ticket_id)
            if ticket.status != ApprovalStatus.APPROVED:
                raise ValueError(f"Ticket {ticket_id} is not approved (status={ticket.status})")
            proposal = await uow.proposal_repo.get_proposal(ticket.proposal_id)
            if proposal is not None and proposal.status in {ProposalStatus.EXECUTED, ProposalStatus.FAILED}:
                raise ValueError(
                    f"Cannot revoke ticket {ticket_id}: proposal {ticket.proposal_id} is already "
                    f"{proposal.status} (action already executed)"
                )
            revoked_at = datetime.now(UTC)
            fields: ApprovalTicketUpdateFields = {
                "status": ApprovalStatus.REVOKED,
                "revoked_by": revoked_by,
                "revocation_reason": reason,
                "revoked_at": revoked_at,
            }
            await uow.approval_repo.update_ticket(ticket_id, **fields)
            await uow.proposal_repo.update_status(ticket.proposal_id, ProposalStatus.PENDING)
            await uow.event_repo.append(
                session_id=ticket.session_id,
                event_kind=EventKind.APPROVAL_REVOKED,
                payload={
                    "ticket_id": str(ticket_id),
                    "proposal_id": str(ticket.proposal_id),
                    "revoked_by": revoked_by,
                    "reason": reason,
                    "trigger": trigger,
                },
                state_bearing=True,
            )
            result = ticket.model_copy(update=fields)
            await self._record(
                uow, command_id, CMD_REVOKE_TICKET, result.model_dump(mode="json"), session_id=ticket.session_id
            )
            await uow.commit()
            return result

    async def get_ticket(self, ticket_id: UUID) -> ApprovalTicket | None:
        async with self._session_scope() as db:
            uow = self._uow_factory(db)
            return await uow.approval_repo.get_ticket(ticket_id)

    async def list_tickets(
        self,
        *,
        session_id: UUID | None = None,
        statuses: list[ApprovalStatus] | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> Page[ApprovalTicket]:
        async with self._session_scope() as db:
            uow = self._uow_factory(db)
            rows = await uow.approval_repo.list_tickets(
                session_id=session_id, statuses=statuses, limit=limit + 1, offset=offset
            )
            has_more = len(rows) > limit
            return Page(items=rows[:limit], next_offset=(offset + limit if has_more else None))

    async def get_pending_tickets(self, session_id: UUID | None = None) -> list[ApprovalTicket]:
        return await self._get_pending_tickets(session_id)

    async def get_proposal(self, proposal_id: UUID) -> ActionProposal | None:
        async with self._session_scope() as db:
            uow = self._uow_factory(db)
            return await uow.proposal_repo.get_proposal(proposal_id)

    async def list_proposals(
        self,
        *,
        session_id: UUID | None = None,
        statuses: list[ProposalStatus] | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> Page[ActionProposal]:
        async with self._session_scope() as db:
            uow = self._uow_factory(db)
            rows = await uow.proposal_repo.list_proposals(
                session_id=session_id, statuses=statuses, limit=limit + 1, offset=offset
            )
            has_more = len(rows) > limit
            return Page(items=rows[:limit], next_offset=(offset + limit if has_more else None))

    async def expire_timed_out_tickets(self) -> int:
        async with self._session_scope() as db:
            uow = self._uow_factory(db)
            expired = await uow.approval_repo.expire_timed_out()
            for ticket in expired:
                await uow.event_repo.append(
                    ticket.session_id,
                    EventKind.APPROVAL_TIMEOUT,
                    {"ticket_id": str(ticket.id), "proposal_id": str(ticket.proposal_id)},
                    state_bearing=False,
                )
            await uow.commit()
            return len(expired)


class AsyncBudgetGateway(_AsyncGatewayBase):
    """Session cost and action-count budget."""

    async def check_budget(self, session_id: UUID, cost: Decimal = Decimal("0"), action_count: int = 1) -> bool:
        async with self._session_scope() as db:
            uow = self._uow_factory(db)
            info = await uow.session_repo.get_budget(session_id)
            return cost <= info.remaining_cost and action_count <= info.remaining_count

    async def increment_budget(self, session_id: UUID, cost: Decimal, action_count: int = 1) -> None:
        async with self._session_scope() as db:
            uow = self._uow_factory(db)
            await uow.session_repo.increment_budget(session_id, cost, action_count)
            await uow.commit()

    async def get_remaining_budget(self, session_id: UUID) -> dict[str, Decimal | int]:
        async with self._session_scope() as db:
            uow = self._uow_factory(db)
            info = await uow.session_repo.get_budget(session_id)
            return {
                "remaining_cost": info.remaining_cost,
                "remaining_count": info.remaining_count,
                "used_cost": info.used_cost,
                "used_count": info.used_count,
                "max_cost": info.max_cost,
                "max_count": info.max_count,
            }


class AsyncAgenticGateway(_AsyncGatewayBase):
    """Agentic planning, evaluation, guardrails, and checkpoints."""

    async def create_goal(
        self,
        session_id: UUID,
        *,
        name: str,
        description: str = "",
        metadata: dict[str, object] | None = None,
    ) -> Goal:
        goal = Goal(
            session_id=session_id,
            name=name,
            description=description,
            status=GoalStatus.ACTIVE,
            metadata=dict(metadata or {}),
        )
        await self._emit_event(session_id, EventKind.GOAL_CREATED, goal.model_dump(mode="json"), state_bearing=True)
        return goal

    async def create_plan(self, session_id: UUID, goal_id: UUID, *, title: str, steps: list[str]) -> Plan:
        plan_steps = [PlanStep(plan_id=UUID(int=0), step_index=i, title=step) for i, step in enumerate(steps)]
        plan = Plan(session_id=session_id, goal_id=goal_id, title=title, steps=plan_steps)
        plan.steps = [step.model_copy(update={"plan_id": plan.id}) for step in plan.steps]
        await self._emit_event(session_id, EventKind.PLAN_CREATED, plan.model_dump(mode="json"), state_bearing=True)
        return plan

    async def start_plan_step(self, session_id: UUID, plan_id: UUID, *, step_index: int) -> PlanStep:
        step = PlanStep(
            plan_id=plan_id, step_index=step_index, title=f"step-{step_index}", status=PlanStepStatus.RUNNING
        )
        await self._emit_event(
            session_id, EventKind.PLAN_STEP_STARTED, step.model_dump(mode="json"), state_bearing=True
        )
        return step

    async def complete_plan_step(
        self, session_id: UUID, plan_id: UUID, *, step_index: int, notes: str | None = None
    ) -> PlanStep:
        step = PlanStep(
            plan_id=plan_id,
            step_index=step_index,
            title=f"step-{step_index}",
            status=PlanStepStatus.SUCCEEDED,
            notes=notes,
        )
        await self._emit_event(
            session_id, EventKind.PLAN_STEP_COMPLETED, step.model_dump(mode="json"), state_bearing=True
        )
        return step

    async def get_plan_progress(self, session_id: UUID, goal_id: UUID) -> PlanProgress:
        events = await self._replay_events(session_id)
        return plan_progress_from_events(events, goal_id)

    async def record_evaluation(
        self,
        session_id: UUID,
        *,
        operation: str,
        decision: EvaluationDecision,
        score: float,
        reasons: list[str],
        actions: list[str] | None = None,
    ) -> EvaluationResult:
        result = EvaluationResult(
            session_id=session_id,
            operation=operation,
            decision=decision,
            score=score,
            reasons=reasons,
            actions=list(actions or []),
        )
        event_kind = (
            EventKind.EVALUATION_PASSED if decision == EvaluationDecision.PASS else EventKind.EVALUATION_BLOCKED
        )
        await self._emit_event(session_id, event_kind, result.model_dump(mode="json"), state_bearing=False)
        return result

    async def apply_guardrail(
        self,
        session_id: UUID,
        *,
        phase: GuardrailPhase,
        allow: bool,
        policy_code: str,
        reason: str,
        metadata: dict[str, object] | None = None,
    ) -> GuardrailDecision:
        result = GuardrailDecision(
            session_id=session_id,
            phase=phase,
            allow=allow,
            policy_code=policy_code,
            reason=reason,
            metadata=dict(metadata or {}),
        )
        await self._emit_event(
            session_id, guardrail_event_kind(phase), result.model_dump(mode="json"), state_bearing=False
        )
        return result

    async def request_handoff(
        self,
        session_id: UUID,
        *,
        source_agent_id: str,
        target_agent_id: str,
        allowed_actions: list[str],
        accepted: bool = True,
        lease_seconds: int = 900,
        metadata: dict[str, object] | None = None,
    ) -> HandoffResult:
        """Record a handoff between agents (advisory/audit only).

        ``allowed_actions`` is descriptive metadata for the audit trail; it does NOT grant the
        target any authority. The target is always authorized against its own registered
        capabilities (``AgentMetadata.is_capable``) — handoff does not elevate trust.
        """
        expires_at = datetime.now(UTC) + timedelta(seconds=lease_seconds)
        result = HandoffResult(
            session_id=session_id,
            source_agent_id=source_agent_id,
            target_agent_id=target_agent_id,
            allowed_actions=allowed_actions,
            accepted=accepted,
            lease_expires_at=expires_at,
            metadata=dict(metadata or {}),
        )
        event_kind = EventKind.HANDOFF_ACCEPTED if accepted else EventKind.HANDOFF_REJECTED
        await self._emit_event(session_id, event_kind, result.model_dump(mode="json"), state_bearing=False)
        return result

    async def create_checkpoint(
        self,
        session_id: UUID,
        *,
        label: str,
        metadata: dict[str, object] | None = None,
        created_by: str = "system",
        command_id: IdempotencyKey | None = None,
    ) -> SessionCheckpoint:
        operation = "checkpoint:create"
        async with self._session_scope() as db:
            uow = self._uow_factory(db)
            cached = await self._cached(uow, command_id, operation)
            if cached is not None:
                return SessionCheckpoint.model_validate(cached)
            last = await uow.event_repo.get_last_event(session_id)
            cp = SessionCheckpoint(
                session_id=session_id,
                event_seq=last.seq if last is not None else 0,
                label=label,
                metadata=dict(metadata or {}),
                created_by=created_by,
            )
            await uow.event_repo.append(
                session_id, EventKind.CHECKPOINT_CREATED, cp.model_dump(mode="json"), state_bearing=True
            )
            await self._record(uow, command_id, operation, cp.model_dump(mode="json"), session_id=session_id)
            await uow.commit()
            return cp

    async def list_checkpoints(self, session_id: UUID, *, limit: int = 50, offset: int = 0) -> Page[SessionCheckpoint]:
        rows = await self._replay_events(session_id)
        checkpoints = checkpoints_from_events(rows)
        sliced = checkpoints[offset : offset + limit + 1]
        has_more = len(sliced) > limit
        return Page(items=sliced[:limit], next_offset=(offset + limit if has_more else None))

    async def rollback_to_checkpoint(
        self,
        session_id: UUID,
        checkpoint_id: UUID,
        *,
        reason: str,
        command_id: IdempotencyKey | None = None,
    ) -> RollbackResult:
        operation = "checkpoint:rollback"
        async with self._session_scope() as db:
            uow = self._uow_factory(db)
            cached = await self._cached(uow, command_id, operation)
            if cached is not None:
                return RollbackResult.model_validate(cached)
            events = await uow.event_repo.replay(session_id, after_seq=0, limit=10_000)
            target = find_checkpoint(events, checkpoint_id)
            if target is None:
                raise ValueError(f"Checkpoint not found: {checkpoint_id}")
            last = await uow.event_repo.get_last_event(session_id)
            from_seq = last.seq if last is not None else 0
            await uow.event_repo.append(
                session_id,
                EventKind.ROLLBACK_REQUESTED,
                {"checkpoint_id": str(checkpoint_id), "reason": reason},
                state_bearing=True,
            )
            result = RollbackResult(
                session_id=session_id,
                from_seq=from_seq,
                to_seq=target.event_seq,
                restored_fields=["session_state", "proposal_state", "approval_state"],
                events_appended=2,
            )
            await uow.event_repo.append(
                session_id, EventKind.ROLLBACK_COMPLETED, result.model_dump(mode="json"), state_bearing=True
            )
            await self._record(uow, command_id, operation, result.model_dump(mode="json"), session_id=session_id)
            await uow.commit()
            return result


class AsyncControlPlaneObserver(_AsyncGatewayBase):
    """Read-only queries, health checks, and operational metrics."""

    async def list_sessions(
        self,
        *,
        statuses: list[SessionStatus] | None = None,
        limit: int = 50,
    ) -> list[SessionState]:
        return await self._list_sessions(statuses=statuses, limit=limit)

    async def get_state_change_feed(
        self,
        *,
        session_id: UUID | None = None,
        cursor: int = 0,
        limit: int = 100,
    ) -> StateChangePage:
        async with self._session_scope() as db:
            uow = self._uow_factory(db)
            rows = await uow.event_repo.list_state_bearing_events(session_id=session_id, offset=cursor, limit=limit + 1)
            has_more = len(rows) > limit
            items = [StateChange(cursor=cursor + idx + 1, event=row) for idx, row in enumerate(rows[:limit])]
            return StateChangePage(items=items, next_cursor=(cursor + limit if has_more else None))

    async def get_health_snapshot(self) -> SessionHealth:
        created = await self._list_sessions(statuses=[SessionStatus.CREATED], limit=10_000)
        active = await self._list_sessions(statuses=[SessionStatus.ACTIVE], limit=10_000)
        paused = await self._list_sessions(statuses=[SessionStatus.PAUSED], limit=10_000)
        pending = await self._get_pending_tickets()
        sessions_with_cycles = sum(1 for s in created + active + paused if s.active_cycle_id is not None)
        return SessionHealth(
            total_sessions=len(created) + len(active) + len(paused),
            active_sessions=len(active),
            created_sessions=len(created),
            paused_sessions=len(paused),
            sessions_with_active_cycles=sessions_with_cycles,
            pending_tickets=len(pending),
        )

    async def get_operational_scorecard(
        self,
        *,
        session_id: UUID | None = None,
        window_start: datetime | None = None,
        window_end: datetime | None = None,
    ) -> ControlPlaneScorecard:
        all_sessions = (
            [session_id] if session_id is not None else [s.id for s in await self._list_sessions(limit=10_000)]
        )
        scorecard = ControlPlaneScorecard()
        ws = normalize_utc(window_start) if window_start is not None else None
        we = normalize_utc(window_end) if window_end is not None else None
        acc = ScorecardAcc()
        for sid in all_sessions:
            events = await self._replay_events(sid)
            for event in events:
                accumulate_scorecard_event(event, scorecard, acc, ws, we)
            scorecard.budget_denied_count += count_budget_denials(events)
        finalize_scorecard(scorecard, acc)
        return scorecard


class AsyncMaintenanceGateway(_AsyncGatewayBase):
    """Background maintenance: stuck cycle recovery and timeout checking."""

    async def recover_stuck_sessions(self) -> dict[str, int]:
        sessions = await self._list_sessions(statuses=[SessionStatus.ACTIVE], limit=1000)
        stuck_sessions = recovered = aborted = 0
        for cs in sessions:
            if cs.active_cycle_id is None:
                continue
            stuck_sessions += 1
            async with self._session_scope() as db:
                uow = self._uow_factory(db)
                try:
                    await uow.session_repo.update_session(cs.id, active_cycle_id=None, updated_at=datetime.now(UTC))
                    await uow.event_repo.append(
                        cs.id,
                        EventKind.CYCLE_RECOVERED,
                        {"previous_cycle_id": str(cs.active_cycle_id)},
                        state_bearing=True,
                    )
                    recovered += 1
                except Exception:
                    await uow.session_repo.update_session(
                        cs.id,
                        status=SessionStatus.ABORTED,
                        abort_reason=AbortReason.SYSTEM_ERROR,
                        abort_details="Failed to recover stuck cycle safely",
                        active_cycle_id=None,
                        updated_at=datetime.now(UTC),
                    )
                    await uow.event_repo.append(
                        cs.id,
                        EventKind.SESSION_ABORTED,
                        {"reason": "stuck_cycle_recovery_failed"},
                        state_bearing=True,
                    )
                    aborted += 1
                await uow.commit()
        return {"stuck_sessions": stuck_sessions, "recovered": recovered, "aborted": aborted}

    async def check_stuck_cycles(self, timeout_seconds: int = 900) -> dict[str, int]:
        sessions = await self._list_sessions(statuses=[SessionStatus.ACTIVE], limit=1000)
        checked = escalated = 0
        cutoff = datetime.now(UTC) - timedelta(seconds=timeout_seconds)
        for cs in sessions:
            if cs.active_cycle_id is None:
                continue
            checked += 1
            async with self._session_scope() as db:
                uow = self._uow_factory(db)
                last_event = await uow.event_repo.get_last_event(cs.id)
                if last_event is None or last_event.created_at < cutoff:
                    await uow.session_repo.update_session(cs.id, active_cycle_id=None, updated_at=datetime.now(UTC))
                    await uow.event_repo.append(
                        cs.id,
                        EventKind.KILL_SWITCH_TRIGGERED,
                        {"scope": "cycle_timeout", "timeout_seconds": timeout_seconds},
                        state_bearing=True,
                    )
                    escalated += 1
                await uow.commit()
        return {"checked": checked, "escalated": escalated}


class AsyncAgentGateway(_AsyncGatewayBase):
    """Per-session agent revocation: revoke / reinstate / is_revoked."""

    async def revoke(self, session_id: UUID, agent_id: str, *, reason: str = "") -> None:
        """Revoke an agent's authority for one session; records a state-bearing audit event."""
        async with self._session_scope() as db:
            uow = self._uow_factory(db)
            await uow.agent_repo.record_revocation(session_id, agent_id, reason)
            await uow.event_repo.append(
                session_id=session_id,
                event_kind=EventKind.AGENT_REVOKED,
                payload={"agent_id": agent_id, "reason": reason},
                state_bearing=True,
            )
            await uow.commit()

    async def reinstate(self, session_id: UUID, agent_id: str) -> None:
        """Clear a prior revocation, restoring the agent's authority for the session."""
        async with self._session_scope() as db:
            uow = self._uow_factory(db)
            await uow.agent_repo.clear_revocation(session_id, agent_id)
            await uow.event_repo.append(
                session_id=session_id,
                event_kind=EventKind.AGENT_REINSTATED,
                payload={"agent_id": agent_id},
                state_bearing=True,
            )
            await uow.commit()

    async def is_revoked(self, session_id: UUID, agent_id: str) -> bool:
        """Whether ``agent_id`` is currently revoked for ``session_id``."""
        async with self._session_scope() as db:
            uow = self._uow_factory(db)
            return await uow.agent_repo.is_agent_revoked(session_id, agent_id)


class AsyncControlPlaneFacade:
    """Async entry point — composes focused async gateway objects."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        engine: AsyncEngine | None = None,
        mapper: AppEventMapper | None = None,
        unknown_policy: UnknownAppEventPolicy = UnknownAppEventPolicy.RAISE,
        registry: RegistryProtocol | None = None,
        uow_factory: Callable[[AsyncSession], AsyncSqlAlchemyUnitOfWork] | None = None,
        register_reference_models: bool = True,
    ) -> None:
        self._owned_engine = _OwnedEngine(engine)
        self._session_factory = session_factory
        self._registry = registry or ScopedModelRegistry()
        self._uow_factory = uow_factory or AsyncSqlAlchemyUnitOfWork
        if register_reference_models:
            register_models(registry=self._registry)
        self.sessions: AsyncSessionGateway = AsyncSessionGateway(
            self.session_scope, self._uow_factory, mapper, unknown_policy
        )
        self.lifecycle: AsyncLifecycleGateway = AsyncLifecycleGateway(self.session_scope, self._uow_factory)
        self.approvals: AsyncApprovalGateway = AsyncApprovalGateway(self.session_scope, self._uow_factory)
        self.budget: AsyncBudgetGateway = AsyncBudgetGateway(self.session_scope, self._uow_factory)
        self.agentic: AsyncAgenticGateway = AsyncAgenticGateway(self.session_scope, self._uow_factory)
        self.observer: AsyncControlPlaneObserver = AsyncControlPlaneObserver(self.session_scope, self._uow_factory)
        self.maintenance: AsyncMaintenanceGateway = AsyncMaintenanceGateway(self.session_scope, self._uow_factory)
        self.agents: AsyncAgentGateway = AsyncAgentGateway(self.session_scope, self._uow_factory)

    @classmethod
    def from_database_url(
        cls,
        database_url: str,
        *,
        mapper: AppEventMapper | None = None,
        unknown_policy: UnknownAppEventPolicy = UnknownAppEventPolicy.RAISE,
        registry: RegistryProtocol | None = None,
        uow_factory: Callable[[AsyncSession], AsyncSqlAlchemyUnitOfWork] | None = None,
        register_reference_models: bool = True,
    ) -> AsyncControlPlaneFacade:
        engine = create_async_engine(database_url, future=True)
        session_factory = async_sessionmaker(bind=engine, expire_on_commit=False, class_=AsyncSession)
        return cls(
            session_factory=session_factory,
            engine=engine,
            mapper=mapper,
            unknown_policy=unknown_policy,
            registry=registry,
            uow_factory=uow_factory,
            register_reference_models=register_reference_models,
        )

    @classmethod
    def from_session_factory(
        cls,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        mapper: AppEventMapper | None = None,
        unknown_policy: UnknownAppEventPolicy = UnknownAppEventPolicy.RAISE,
        registry: RegistryProtocol | None = None,
        uow_factory: Callable[[AsyncSession], AsyncSqlAlchemyUnitOfWork] | None = None,
        register_reference_models: bool = True,
    ) -> AsyncControlPlaneFacade:
        return cls(
            session_factory=session_factory,
            mapper=mapper,
            unknown_policy=unknown_policy,
            registry=registry,
            uow_factory=uow_factory,
            register_reference_models=register_reference_models,
        )

    async def close(self) -> None:
        await self._owned_engine.dispose()

    @asynccontextmanager
    async def session_scope(self) -> AsyncIterator[AsyncSession]:
        await self._owned_engine.ensure_schema(self._registry)
        with registry_scope(self._registry):
            async with self._session_factory() as db:
                yield db

    @asynccontextmanager
    async def token_budget_tracker(self) -> AsyncIterator[TokenBudgetTracker]:
        """Yield a TokenBudgetTracker bound to a fresh DB session.

        Commits on clean exit. Commits on TokenBudgetExhaustedError so the
        ledger row persists even when the budget is exceeded. Other exceptions
        still trigger rollback.
        """
        from agent_control_plane.engine.token_budget_tracker import (
            TokenBudgetExhaustedError,
            TokenBudgetTracker,
        )
        from agent_control_plane.storage.sqlalchemy_async import AsyncSqlAlchemyTokenBudgetRepo

        async with self.session_scope() as db:
            tracker = TokenBudgetTracker(AsyncSqlAlchemyTokenBudgetRepo(db))
            try:
                yield tracker
                await db.commit()
            except TokenBudgetExhaustedError:
                await db.commit()
                raise
            except Exception:
                await db.rollback()
                raise

    @asynccontextmanager
    async def run(
        self,
        name: str,
        *,
        max_cost: Decimal = Decimal("10000"),
        max_action_count: int = 50,
        execution_mode: ExecutionMode = ExecutionMode.DRY_RUN,
    ) -> AsyncIterator[RunHandle]:
        """Open a tracked agent run and yield a handle for tagging.

        ``name`` must be unique: session names are never released, so a second run with
        the same name raises ``DuplicateSessionNameError`` before the body executes. For
        recurring jobs, include something distinct per run, such as a timestamp or run ID.

        Opens a session, activates it, and closes it on exit. Tags accumulated
        via ``handle.tag()`` are written into the session's close payload.
        On any exception, including cancellation and interrupts: aborts the session (status
        ``aborted``, reason ``system_error``, the error in ``abort_details``), writes a
        ``SESSION_ABORTED`` event carrying the error and tags, and re-raises. A tag that
        cannot be stored as JSON is recorded as its repr. A session killed during the run
        stays aborted with its kill reason, even if the body then exits normally.
        """
        session_id = await self.sessions.open_session(
            name,
            max_cost=max_cost,
            max_action_count=max_action_count,
            execution_mode=execution_mode,
        )
        await self.lifecycle.activate_session(session_id)
        handle = RunHandle(session_id=session_id)
        body_finished = False
        try:
            yield handle
            body_finished = True
            await self.sessions.close_session(
                session_id,
                final_event_kind=EventKind.EXECUTION_COMPLETED,
                payload=handle._tags or None,
            )
        except BaseException as exc:
            # BaseException: cancellation and interrupts must not leave the session active.
            try:
                # Shielded so that a repeated cancellation cannot interrupt the abort write.
                await asyncio.shield(
                    self.sessions._abort_run(session_id, exc, handle._tags, body_finished=body_finished)
                )
            except Exception:
                if isinstance(exc, Exception):
                    raise
                logger.exception("Could not record interrupted run %s as aborted", session_id)
            raise

    async def create_policy(self, **fields: Any) -> UUID:
        async with self.session_scope() as db:
            uow = self._uow_factory(db)
            policy_id = await uow.session_repo.create_policy(**fields)
            await uow.commit()
            return policy_id
