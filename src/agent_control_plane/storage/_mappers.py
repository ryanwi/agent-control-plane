"""Pure ORM-row to DTO mappers shared by the sync and async SQLAlchemy backends."""

from __future__ import annotations

from typing import Any

from agent_control_plane.types.agents import AgentCapability, AgentMetadata
from agent_control_plane.types.approvals import ApprovalTicket
from agent_control_plane.types.enums import BudgetPeriod
from agent_control_plane.types.frames import EventFrame
from agent_control_plane.types.ids import ModelId, OrgId, TeamId, UserId
from agent_control_plane.types.preconditions import decode_preconditions_from_metadata
from agent_control_plane.types.proposals import ActionProposal
from agent_control_plane.types.sessions import SessionState
from agent_control_plane.types.token_governance import IdentityContext, TokenBudgetConfig


def session_to_dto(row: Any) -> SessionState:
    return SessionState(
        id=row.id,
        session_name=row.session_name,
        status=row.status,
        execution_mode=row.execution_mode,
        asset_scope=getattr(row, "asset_scope", None),
        max_cost=row.max_cost,
        used_cost=row.used_cost,
        max_action_count=row.max_action_count,
        used_action_count=row.used_action_count,
        active_policy_id=getattr(row, "active_policy_id", None),
        active_cycle_id=getattr(row, "active_cycle_id", None),
        dry_run_session_id=getattr(row, "dry_run_session_id", None),
        steering_history=getattr(row, "steering_history", {}),
        abort_reason=getattr(row, "abort_reason", None),
        abort_details=getattr(row, "abort_details", None),
        killed_at=getattr(row, "killed_at", None),
        created_at=row.created_at,
        started_at=getattr(row, "started_at", None),
        updated_at=getattr(row, "updated_at", None),
    )


def event_to_dto(row: Any) -> EventFrame:
    return EventFrame(
        event_id=row.id,
        session_id=row.session_id,
        seq=row.seq,
        kind=row.event_kind,
        agent_id=row.agent_id,
        correlation_id=row.correlation_id,
        payload=row.payload,
        state_bearing=getattr(row, "state_bearing", False),
        routing_decision=row.routing_decision,
        routing_reason=row.routing_reason,
        created_at=row.created_at,
    )


def ticket_to_dto(row: Any) -> ApprovalTicket:
    return ApprovalTicket(
        id=row.id,
        session_id=row.session_id,
        proposal_id=row.proposal_id,
        scope_resource_ids=getattr(row, "scope_resource_ids", None),
        scope_max_cost=getattr(row, "scope_max_cost", None),
        scope_max_count=getattr(row, "scope_max_count", None),
        scope_expiry=getattr(row, "scope_expiry", None),
        status=row.status,
        decision_type=getattr(row, "decision_type", None),
        decided_by=getattr(row, "decided_by", None),
        decision_reason=getattr(row, "decision_reason", None),
        timeout_at=getattr(row, "timeout_at", None),
        created_at=row.created_at,
        decided_at=getattr(row, "decided_at", None),
        revoked_by=getattr(row, "revoked_by", None),
        revocation_reason=getattr(row, "revocation_reason", None),
        revoked_at=getattr(row, "revoked_at", None),
    )


def proposal_to_dto(row: Any) -> ActionProposal:
    metadata, preconditions = decode_preconditions_from_metadata(getattr(row, "metadata_json", {}) or {})
    return ActionProposal(
        id=row.id,
        session_id=row.session_id,
        agent_id=getattr(row, "agent_id", None),
        cycle_event_seq=getattr(row, "cycle_event_seq", None),
        resource_id=row.resource_id,
        resource_type=row.resource_type,
        decision=row.decision,
        reasoning=row.reasoning,
        metadata=metadata,
        preconditions=preconditions,
        weight=row.weight,
        score=row.score,
        risk_factors=getattr(row, "risk_factors", []) or [],
        supporting_signals=getattr(row, "supporting_signals", []) or [],
        action_tier=row.action_tier,
        risk_level=row.risk_level,
        status=row.status,
        created_at=row.created_at,
    )


def budget_config_to_dto(row: Any) -> TokenBudgetConfig:
    allowed_models_raw = getattr(row, "allowed_models", None)
    allowed_models = [ModelId(m) for m in allowed_models_raw] if allowed_models_raw else None
    return TokenBudgetConfig(
        id=row.id,
        identity=IdentityContext(
            user_id=UserId(row.user_id) if row.user_id else None,
            org_id=OrgId(row.org_id) if row.org_id else None,
            team_id=TeamId(row.team_id) if row.team_id else None,
        ),
        period=BudgetPeriod(row.period),
        max_tokens=row.max_tokens,
        max_cost_usd=row.max_cost_usd,
        allowed_models=allowed_models,
    )


def agent_to_dto(row: Any) -> AgentMetadata:
    return AgentMetadata(
        id=row.id,
        name=row.name,
        version=row.version,
        tags=row.tags,
        capabilities=[AgentCapability(**c) for c in row.capabilities],
        created_at=row.created_at,
    )
