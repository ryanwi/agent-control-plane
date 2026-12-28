# Changelog

## [Unreleased]

## [0.29.0] - 2026-12-27

### Changed

- **Session status now agrees with how the session ended** *(behavior change)* — see
  [Upgrading](docs/compatibility.md#behavior-changes). Failed and interrupted `run()`
  sessions, and `close_session(final_event_kind=SESSION_ABORTED)`, are stored as `aborted`.
  Closing an already aborted session leaves it `aborted`. Queries that expect `completed`
  in these cases need updating. Existing rows are not changed.

### Added

- **`DuplicateSessionNameError`** — opening a session, or calling `run()`, with a name that
  already exists now raises an error that names the duplicate. Session names have always
  been unique and are not released when a session ends; the docstrings now say so. The
  error subclasses SQLAlchemy's `IntegrityError`, so existing handlers still match.

### Fixed

- **`run()` recorded failures as `completed`** — when the body raised or a precondition
  failed, the sync and async `run()` stored status `completed` with no `abort_reason` or
  `abort_details`. They now store `aborted`, `system_error`, and the error, in the same
  transaction as the `session_aborted` event.

- **Killed sessions could end as `completed`** — a session killed inside `run()`, or closed
  after being killed, was overwritten to `completed`. It now stays `aborted` with its
  `kill_switch` reason.

- **Interrupted runs stayed `active`** — `run()` ignored `asyncio.CancelledError`,
  `KeyboardInterrupt`, `SystemExit`, and `GeneratorExit`. These now abort the session too.

- **A tag that JSON cannot store hid the run's own exception** — the caller got a
  `StatementError` and the session stayed `active`. Such tags are now recorded as their
  repr on the abort event, and the original exception is re-raised.

- **Async `close_session()` and `abort_session()` ignored `command_id` on retry** — the
  idempotency record was never committed, so a retried close wrote its final event twice.

- **Sync `close_session()` is atomic** — the final event, status, and idempotency record are
  now committed together, as in the async facade.

- **Sync `get_session_for_update()` now locks the row** — on PostgreSQL, a kill concurrent
  with a run ending could have its abort reason overwritten.

- **0.25.0 → 0.26.0 migration failed on 0.25.0 databases** — the Alembic template and the
  SQL in `docs/compatibility.md` also added columns from 0.24.0 and 0.25.0, and the
  template's downgrade dropped them. Both now cover only `policy_snapshots.max_steering_retries`
  and `agent_runs.steering_history`. The PostgreSQL SQL now uses `JSON`, matching the model.

## [0.28.0] - 2026-12-27

### Added

- **`EventConfig` validates `event_map` values at construction** — passing a raw string
  instead of an `EventKind` member (e.g. `{"evt": "cycle_started"}` instead of
  `{"evt": EventKind.CYCLE_STARTED}`) now raises `ValueError` immediately at startup
  rather than failing silently or raising at the first `emit_app` call.

- **`examples/governed_agent_demo.py` and `make demo`** — a 15-second tour in which one
  agent hits every governance outcome through `McpGateway` (allowed, approval required,
  blocked, unknown tool, budget exhausted, kill switch) and prints the audit trail. The
  README now leads with a recording of it.

### Changed

- **`registry_from_base()` docstring expanded** — now explains that auto-discovery
  is based on mixin inheritance, not class or table names, so hosts using custom
  naming conventions require no extra configuration.

- **`McpGateway` persists approval proposals through the proposal repository** — the
  gateway previously built the `ActionProposal` ORM row itself; it now calls
  `uow.proposal_repo.create_proposal()`, so a custom `uow_factory` or proposal repository
  is honoured for MCP tool calls. The stored row is unchanged.

- **`ProposalRouter.route()` reads session state lazily** — the session is loaded only when
  a proposal needs clarification or is routed to `STEER`, saving one read per proposal on
  the auto-approve, always-approve, and blocked paths. A session-repository error no longer
  surfaces on routes that never use the session.

- **`rollback_to_checkpoint()` validates only the target checkpoint** — it reuses its open
  session and no longer fails because an unrelated checkpoint payload is malformed.

- **Fewer queries in the SQLAlchemy backends** — token budget config lookups by id use the
  session identity map, and `has_pending_for_resource()` issues an `EXISTS` query instead
  of loading a proposal row.

- **Internal de-duplication, no API change** — row-to-DTO mappers shared by the sync and
  async backends moved to `storage/_mappers.py`; plan-progress, checkpoint, and
  budget-denial event scans shared by both facades moved to `_projections.py`;
  `SyncControlPlane` is now composed from private wiring and session-lifecycle base
  classes with the same public methods.

### Removed

- **`agent_control_plane.builders.AsyncProposalRepositoryNoop`** — an unused protocol that
  was never exported from the package root. Use `AsyncProposalRepository` instead.

### Fixed

- **Duplicate names in `agent_control_plane.__all__`** — six names were listed twice; each
  is now listed once.

- **Example and demo scripts run again** — 21 scripts in `examples/` and both demo
  runners in `scripts/` had drifted from the current API (`EmitMetadata` on
  `sessions.emit()`, proposal persistence through the repository, renamed tables) and
  failed when run. All are updated, and `make examples` now runs every example instead
  of one, so `make check` and CI catch future drift.

## [0.27.0] - 2026-06-14

### Added

- **`registry_from_base(base)` — declarative-base registry factory** — given any
  SQLAlchemy `DeclarativeBase` subclass, scans all mapped classes and returns a
  `ScopedModelRegistry` pre-populated with the correct registry keys for every
  control-plane mixin found in the class hierarchy (`ControlSession`, `PolicySnapshot`,
  `ControlEvent`, `ActionProposal`, `ApprovalTicket`, `AgentRecord`, `DelegationRecord`,
  `AgentSessionRevocation`, `CommandLedger`, `TokenBudgetConfig`, `TokenBudgetState`,
  `TokenUsageLedger`). Hosts that define custom models on their own `Base` can now build
  an isolated registry with a single call instead of manually calling `register()` for
  every key. Exported from `agent_control_plane` and `agent_control_plane.models`.

  ```python
  from agent_control_plane import registry_from_base, registry_scope

  scoped = registry_from_base(MyBase)   # discovers all ACP mixins on MyBase
  with registry_scope(scoped):
      cp.sessions.open_session(...)
  ```

  `ScopedModelRegistry` and `registry_scope` were already available since 0.18.0; this
  factory removes the need to enumerate every model name manually.

- **`docs/migrations/` — per-release Alembic migration templates** — starting with
  `v0.25.0_to_v0.26.0_migration.py`, each release that adds or renames columns ships a
  copy-paste Alembic script in `docs/migrations/`. These templates include both `upgrade`
  and `downgrade` paths and use exact SQLAlchemy types from the mixins.

## [0.26.0] - 2026-06-12

> **Database migration required.** This release adds `policy_snapshots.max_steering_retries`
> and `agent_runs.steering_history`. Without them, opening a session fails with
> `column "steering_history" does not exist`. Run the
> [Alembic template](docs/migrations/v0.25.0_to_v0.26.0_migration.py) or the
> [SQL in the upgrade guide](docs/compatibility.md#upgrading) before upgrading.

### Added

- **`ActionTier.CLARIFY` — clarification governance tier** — `ProposalRouter` now
  supports a new `CLARIFY` routing tier. When a proposal's `ActionProposal.preconditions`
  list contains a `ClarificationPrecondition` (or when the policy engine returns
  `ActionTier.CLARIFY`), the router suspends the session with
  `SessionStatus.SUSPENDED_FOR_CLARIFICATION`, emits a state-bearing
  `EventKind.CLARIFICATION_REQUESTED` event, and returns a `RoutingDecision` carrying a
  `ClarificationRequest` DTO (new type, exported from `agent_control_plane`). Hosts
  resolve clarification by re-submitting the proposal after supplying missing fields;
  `EventKind.CLARIFICATION_RESOLVED` is emitted on resolution.

- **Steering loop limit with escalation** — `ProposalRouter` now tracks per-decision
  steering retries via `SessionState.steering_history` (new `dict[str, int]` field). When
  a proposal would be routed to `ActionTier.STEER` but its decision key has reached
  `policy.max_steering_retries` (default `3`), the router escalates automatically to
  `ActionTier.ALWAYS_APPROVE` (requiring human sign-off) and emits a state-bearing
  `EventKind.STEERING_LIMIT_EXCEEDED` event with the count and threshold in its payload.
  `SessionState.steering_history` is persisted via `update_session()`.

- **`FreshnessPrecondition` / `FreshnessStateProvider`** — built-in precondition type and
  provider for TTL-based resource staleness checks. Accepts an optional
  `get_timestamp_fn(resource_id) -> float | None` hook; falls back to
  `metadata["resource_timestamp"]`. Returns `"fresh"` or `"stale_context"`. Exported
  from `agent_control_plane`.

- **`ConsensusPrecondition` / `ConsensusStateProvider`** — built-in precondition type and
  provider for multi-source state agreement checks. Delegates to a list of
  `PreconditionStateProvider` instances and returns `"conflicting_context"` if any
  provider disagrees; returns the agreed value otherwise. Exported from
  `agent_control_plane`.

- **`ClarificationRequest` DTO** — new Pydantic model (`id`, `session_id`, `proposal_id`,
  `required_fields`, `created_at`) carried in `RoutingDecision` when `tier=CLARIFY`.
  Exported from `agent_control_plane`.

- **`SessionStatus.SUSPENDED_FOR_CLARIFICATION`** — new session status emitted during
  clarification routing; complements existing suspension statuses.

- **`EventKind.STEERING_LIMIT_EXCEEDED`, `CLARIFICATION_REQUESTED`,
  `CLARIFICATION_RESOLVED`** — three new event kinds covering the steering and
  clarification governance paths.

- **`CONTEXT.md` domain glossary** — Pocock-style ubiquitous-language reference covering
  ACP core concepts (proposal flow, tiers, sessions, budgets, approvals, events,
  gateways) so hosts and agents can reason about ACP without re-explanation in every
  prompt.

### Fixed

- **`McpGateway` storage bypass** — `McpGateway._create_approval_request` was importing
  `SyncSqlAlchemyUnitOfWork` directly, bypassing the `SyncControlPlane` abstraction.
  Replaced with `self._cp.uow_factory(db)` so the configured factory is always used.

- **`TokenBudgetTracker.from_session()` restored** — the method was removed in
  `f893825` as part of import-boundary enforcement (it imported `sqlalchemy_async` inside
  the engine layer). Restored with an explicit `# noqa: PLC0415` import-linter carve-out
  and a comment explaining why the lazy import is acceptable here, preserving the public
  API contract.

### Changed

- **Import boundary contracts enforced** — two new `import-linter` contracts prevent:
  1. `engine/` from importing concrete storage backends or `mcp/`.
  2. `evaluators/` from importing `engine/`.
  Both are checked in CI alongside the existing `ruff` and `mypy` steps.

- **Governance invariant rules (Semgrep)** — `lint/semgrep/governance_invariants.yml`
  adds four static-analysis rules enforced in CI via `returntocorp/semgrep-action`:
  `fail-open-return-true-in-except`, `bare-pass-swallow`, `state-bearing-exception-swallowed`,
  and `fail-open-budget-override`. `pylint` and `lint-imports` steps were also added to
  the CI lint job (both were previously missing).

- **Routing log moved** — the `logger.info("Routed proposal…")` call in `ProposalRouter`
  is now emitted immediately before the return statement rather than after building the
  decision object, making the log line deterministic with respect to the returned value.

## [0.25.0] - 2026-06-05

### Added

- **Cooperative mid-execution interrupt (`RuntimeMonitor`)** — ACP can now ask a host
  executor to stop an action that is *already running* when session risk spikes, closing
  the gap between "cleared the kill switch" and "EventStore records the outcome". Hosts
  opt in by implementing the `CancellableExecution` protocol (`async cancel(reason)` +
  `is_running`); ACP never reaches across the abstraction boundary to force a stop. The
  `RuntimeMonitor` polls `SessionRiskAccumulator.peek()` (a new non-mutating assessment)
  while an execution is in flight and, on escalation at/above a configurable threshold
  (default `HIGH`, 250 ms poll), records a state-bearing `RUNTIME_INTERRUPT_REQUESTED`
  event and calls `execution.cancel()` — exactly once. `McpGateway` wires this in as an
  optional path via `McpGatewayConfig.execution_factory`; whether the executor actually
  stops remains the executor's responsibility. The monitor never intercepts the
  execution result or swallows executor errors.

- **Optional session-risk routing integration** — `ProposalRouter` now accepts a
  `SessionRiskAccumulator`. When provided, routed decisions use the accumulator's
  effective risk for auto-approval and tier classification, and expose
  `RoutingDecision.risk_escalated` plus `RoutingDecision.risk_escalation`.

- **Pre-execution preconditions** — `ActionProposal.preconditions` can now carry
  optional resource-state checks that run immediately before execution, after
  kill-switch checks. `PreconditionVerifier` records state-bearing
  `PRECONDITION_FAILED` events with expected/actual divergence details and uses the
  distinct `GovernanceOutcome.PRECONDITION_FAILED` telemetry outcome. Built-in
  providers cover SHA-256 file hashes and environment variables; hosts can supply
  `PreconditionStateProvider` implementations for other resource types. ACP reserves
  the internal `metadata_json` key `__acp_preconditions` for migration-free proposal
  persistence.

- **`write_html_report(results, path)`** — stdlib-only HTML reporter for benchmark runs.
  Takes a `list[BenchmarkRunResult]` and emits a self-contained static file with a
  summary table and per-result drill-down (metrics, fitness breakdown, notes, run ID).
  Exported from `agent_control_plane` alongside the existing benchmark API.

- **`BenchmarkRunResult` shape test** — `test_benchmark_run_result_shape` asserts every
  field on the DTO (types, UTC-awareness, `config_hash` length, timestamp ordering) to
  serve as a stable contract for downstream consumers.

- **`McpGateway.simulate_action(proposal)`** — synchronous, side-effect-free policy
  preview: classifies a proposal through the full `PolicyEngine` path and returns a
  `RoutingDecision` without storing the proposal, creating approval tickets, or
  emitting events. Risk accumulator is excluded (simulated tier may differ from the
  live tier if session risk has accumulated); agent revocation is not checked. Useful
  for pre-flight tier inspection before committing an action.

- **Approval ticket revocation** — `ApprovalGateway.revoke_ticket()` (sync and async,
  including the resilient wrapper) revokes an approved ticket, resets the associated
  proposal to `PENDING`, and appends a state-bearing `APPROVAL_REVOKED` event. Callers
  are responsible for re-issuing a ticket via `create_ticket()` when manual re-approval
  is needed. `ApprovalStatus.REVOKED` and `EventKind.APPROVAL_REVOKED` are new enum
  values. `ApprovalTicket` gains `revoked_by`, `revocation_reason`, and `revoked_at`
  fields (all nullable). The underlying `get_ticket_for_update()` lock method is added
  to `ApprovalRepository` and `AsyncApprovalRepository` protocols.

- **`SyncControlPlane.route_proposal()` and `ControlPlaneFacade.route_proposal()`** —
  new method on both types exposes the full routing path (policy classification + optional
  session-risk escalation) to sync callers without manual engine construction. Both accept
  `(proposal, policy_snapshot)` and return a `RoutingDecision`. Passing a
  `risk_accumulator` at construction time wires it into every `route_proposal()` call —
  the same escalation path as `ProposalRouter` in the async stack. A non-state-bearing
  `SESSION_RISK_ESCALATED` event is written to the audit log when escalation fires.

  `ControlPlaneFacade.__init__()` and `ControlPlaneFacade.from_database_url()` now accept
  `risk_accumulator: SessionRiskAccumulator | None = None` (default `None`; no breaking
  change). `ControlPlaneSetup.build()` auto-constructs a `SessionRiskAccumulator` from
  `GovernanceConfig.risk_patterns` when patterns are present, so the standard setup path
  now wires session-risk routing without host-app engine construction.

### Fixed

- **Sync ticket reads now hold a row lock** — `SyncSqlAlchemyUnitOfWork.get_pending_ticket_for_update()`
  and `get_ticket_for_update()` were missing `.with_for_update()`. On PostgreSQL,
  concurrent sync callers (e.g. `revoke_ticket` + `approve_ticket` on the same ticket)
  could both read the same row without a lock, both pass the application-level status
  guard, and both write — last write wins silently. The async backend already locked the
  row; the sync backend now does too.

- **`revoke_ticket()` rejects revocation of already-executed proposals** — both the sync
  and async facades called `update_status(proposal_id, PENDING)` unconditionally. A
  proposal already in `EXECUTED` or `FAILED` state would be silently reset to `PENDING`,
  making it eligible for re-approval and re-execution of an action that had already run.
  Both facades now fetch the current proposal status before writing and raise `ValueError`
  when the proposal is in a terminal state.

- **Removed orphaned `ApprovalGate.revoke_approval()` engine method** — the method was
  never called; both facades implement revoke logic inline. The engine version also
  mutated the DTO in-place rather than using `model_copy`, diverging from the facade
  pattern. Callers using `ApprovalGate` directly should use the facade's
  `revoke_ticket()` instead.

- **`ControlPlaneFacade.run()` now enforces preconditions automatically** — `run()`
  accepts `preconditions`, `proposal_id`, `action_id`, and `precondition_providers`
  kwargs. When supplied, preconditions are verified after the kill-switch check and
  before the body executes. A failing check appends a state-bearing
  `PRECONDITION_FAILED` event, aborts the session, and raises
  `RuntimeError("precondition_failed")` without entering the body. Previously
  non-MCP callers using `run()` had no automatic precondition enforcement — the
  feature failed open by omission unless callers manually invoked
  `verify_preconditions()`.

- **`McpGateway` precondition failure now raises `PreconditionFailedError` and emits
  `TOOL_CALL_BLOCKED`** — previously the only denial path that returned `ok=False`
  instead of raising, breaking callers written against the `McpGovernanceError`
  exception contract. The `TOOL_CALL_ALLOWED` event emitted before the precondition
  check was also left without a corresponding outcome event, leaving an unclosed
  governance cycle in the MCP stream. Both are corrected: `TOOL_CALL_BLOCKED` (with
  `reason="precondition_failed"` and `outcome=GovernanceOutcome.PRECONDITION_FAILED`)
  is emitted before the raise. `PreconditionFailedError` is a new `McpGovernanceError`
  subclass exported from `agent_control_plane`.

## [0.24.0] - 2026-06-01

### Fixed (security)

- **Killed sessions can no longer be reactivated** — `SessionManager.activate_session()`
  and `resume_session()` now raise when `killed_at` is set on the session. Previously a
  session paused by the kill switch could be silently resumed. `unkill_session()` added
  for explicit operator recovery. `KillSwitch._abort_agent` stamps `killed_at` on every
  affected session. (`SessionState.killed_at` and `SessionSummary.killed_at` are new
  fields — existing rows default to `NULL`.)

- **Event sequence monotonicity enforced on replay** — `EventStore.replay()` now raises
  `SessionStateIntegrityError` if the returned sequence contains gaps or duplicates,
  guarding against tampered or racy event logs.

### Added

- **`SessionState.started_at` and `SessionSummary.started_at`** — timestamp set when a
  session first transitions to `ACTIVE`. `None` until activation; preserved through
  pause/resume cycles so it always reflects the first start time. Enables duration
  computation: `completed_at - started_at` (use `updated_at` as a proxy for
  `completed_at`).

  ```python
  session = await cp.sessions.get_session(session_id)
  if session.started_at and session.updated_at:
      duration = session.updated_at - session.started_at
  ```

- **`ControlPlaneObserver.list_sessions()`** — the sync facade's observer gateway now
  exposes `list_sessions(statuses=..., limit=...)`, matching the async counterpart that
  was already present.

  ```python
  # list recent runs
  sessions = facade.observer.list_sessions(limit=10)
  for s in sessions:
      print(s.session_name, s.status, s.used_cost, s.started_at)
  ```

### Changed (breaking)

- **`ActionName` stripped to `UNKNOWN` sentinel only** — 35 hardcoded domain-specific
  action names (`EXECUTE_TRADE`, `WIRE_TRANSFER`, `DELETE_CLUSTER`, `WIPE_DISK`,
  `BAN_USER`, etc.) have been removed from the enum. These example domains had no place
  in a general-purpose governance library.

  `ActionValue = ActionName | str` is unchanged — plain strings are and have always been
  valid everywhere an action name is accepted. No migration is required if you were
  already passing string literals. If you were referencing `ActionName.STATUS` etc.,
  replace with the equivalent string:

  ```python
  # before
  decision=ActionName.WIRE_TRANSFER

  # after
  decision="wire_transfer"
  ```

- **`parse_action_name()` no longer coerces unrecognized strings to `UNKNOWN`** — any
  non-empty, non-`"unknown"` string is now returned as-is. `ActionName.UNKNOWN` is
  reserved for the literal sentinel value and for `ToolPolicyMap` misses in the MCP
  gateway. Calling `register_action_names()` is no longer required before using a
  domain action name.

- **Unlisted actions now reach the engine's default tier** — previously, a string not
  in the builtin enum was coerced to `UNKNOWN` and blocked. Now it passes through as a
  plain string and is classified by the `PolicyEngine` against the configured
  `ActionTiers` normally (defaulting to `AUTO_APPROVE` when no tier matches and
  conditions pass). Explicitly block actions you do not want approved.

## [0.23.0] - 2026-06-01

### Changed (breaking)

- **ID type aliases are now plain `str`** — `AgentId`, `OrgId`, `UserId`, `TeamId`,
  `ModelId`, `ResourceId`, and `IdempotencyKey` were `NewType` wrappers over `str` with no
  added behavior. They are now `TypeAlias = str`. Any call site that explicitly wrapped a
  value (e.g. `OrgId(my_str)`, `cast(AgentId, x)`) can drop the wrapping — plain strings
  assign directly to these annotated fields without a type error.

- **Agentic planning and guardrail types moved to `agent_control_plane.experimental`** —
  `Goal`, `GoalStatus`, `Plan`, `PlanStep`, `PlanStepStatus`, `PlanProgress`,
  `EvaluationResult`, `EvaluationDecision`, `GuardrailDecision`, `GuardrailPhase`, and
  `HandoffResult` are no longer exported from the top-level `agent_control_plane` package.
  Import them from `agent_control_plane.experimental` instead. The types themselves are
  unchanged; only the import path moves.

  `SessionCheckpoint`, `RollbackResult`, and `ControlPlaneScorecard` remain in the stable
  top-level namespace.

## [0.22.0] - 2026-06-01

### Added

- **`cp.run()` context manager** — new `RunHandle`-yielding context manager on
  `AsyncControlPlaneFacade`, `AsyncResilientControlPlane`, `ControlPlaneFacade`, and
  `ResilientControlPlane`. Opens a session, activates it, and closes it on exit.
  Tags accumulated via `handle.tag(**metadata)` are written into the session's close
  payload. On exception: closes with `SESSION_ABORTED` (error repr in payload) and
  re-raises. Mirrors `token_budget_tracker()` ergonomics for the audit-trail use case.
- **`SyncControlPlane.activate_session()`** — explicit session activation for the sync
  path, used internally by `ControlPlaneFacade.run()`.
- **`RunHandle`** exported from the top-level `agent_control_plane` package.
- **`examples/audit_trail.py`** — runnable Tier 2 example showing `cp.run()` with cost
  recording, tagging, and the error/abort path.

### Changed (breaking)

- **Table renames** — four SQL table names changed to remove implementation-noise prefixes.
  Python class names are unchanged; only the `__tablename__` values differ.

  | Old | New |
  |---|---|
  | `control_sessions` | `agent_runs` |
  | `control_events` | `audit_events` |
  | `action_proposals` | `proposals` |
  | `command_ledger` | `idempotency_ledger` |

  New deployments (`create_tables()`) get the new names automatically. Existing deployments
  must run `ALTER TABLE … RENAME TO …` before upgrading — see
  [docs/compatibility.md](docs/compatibility.md) for the exact SQL.

### Docs

- README: new **Adoption tiers** section (Tier 1: cost tracking, Tier 2: audit trail,
  Tier 3: full governance) with runnable example pointers for each tier.
- `docs/compatibility.md`: 0.22.0 migration section with SQLite + Postgres rename SQL.

## [0.21.0] - 2026-06-01

### Security

Seven security hardening fixes across three severity tiers, guided by a formal security
review of the 0.20.x codebase.

**Critical — fixed:**

- **Resilient budget gate is now fail-closed** — `_DEFAULT_MIXED_MODES` previously set
  `OperationCategory.BUDGET → FAIL_OPEN`, so any database exception in `check_budget`
  returned `True` (allow), silently opening the budget gate under load or a DB partition.
  Budget operations in MIXED mode now fail closed (raise). Hosts that intentionally want
  fail-open budget semantics must opt in via
  `category_overrides={OperationCategory.BUDGET: ResilienceMode.FAIL_OPEN}`.

- **`McpGatewayConfig.auto_create_sessions` defaults to `False`** — previously `True`,
  so any call missing a `session_id` silently created a new session with
  `default_max_cost=10000` / `default_max_action_count=100`. Callers must now supply a
  `session_id` explicitly, or set `auto_create_sessions=True` to restore the old behaviour.

- **`increment_budget` (sync backend) is now a single atomic UPDATE** — the prior
  SELECT + UPDATE pattern left a TOCTOU window where two concurrent calls could both read
  the same `used_cost`, both pass the budget check, and both write, exceeding `max_cost`.
  A single conditional `UPDATE … WHERE used_cost + cost ≤ max_cost …` eliminates the race;
  `rowcount == 0` is the budget-exhausted signal.

**High — fixed:**

- **`EventConfig.unknown_event_policy` defaults to `RAISE`** — `ControlPlaneSetup`
  previously passed `IGNORE` to the facade, silently dropping unmapped app events and
  leaving unmapped tools audit-free. The default is now `RAISE`; hosts that want silent
  drops must pass `EventConfig(unknown_event_policy=UnknownAppEventPolicy.IGNORE)`.

- **`UnknownAppEventError` is never swallowed by resilient wrappers** — both
  `ResilientSessionGateway.emit_app` (sync) and `AsyncResilientSessionGateway.emit_app`
  now re-raise `UnknownAppEventError` before the generic TELEMETRY fail-open handler runs.
  Policy misconfiguration errors must surface regardless of the resilience mode.

- **`TokenUsage.estimated_cost_usd` rejects negative values** — a `@model_validator` now
  raises `ValidationError` for any negative cost. Prevents a compromised caller from
  reporting negative costs to manipulate budget state.

**Medium — fixed:**

- **Agent-abort kill switch events are now state-bearing** — `KillSwitch._abort_agent`
  previously emitted `KILL_SWITCH_TRIGGERED` with `state_bearing=False`, so records of an
  agent-scope emergency stop could be silently dropped during a DB outage. The event is now
  `state_bearing=True` (fail-closed on write).

- **Evaluator entry-point plugins cannot override built-in names** — `EvaluatorRegistry._discover`
  now logs a warning and skips any plugin whose name collides with an already-registered
  evaluator. Prevents a malicious or misconfigured package from replacing a built-in
  evaluator (e.g. the `regex` evaluator) with one that always returns `allow=True`.

### Breaking (pre-1.0)

- `McpGatewayConfig.auto_create_sessions` changed from `True` → `False`. Any call to
  `McpGateway.handle_tool_call` without a `session_id` now raises `PolicyDeniedError`.
  **Migration:** always supply `session_id` (preferred), or pass
  `McpGatewayConfig(auto_create_sessions=True)` to restore the old behaviour.

- `ControlPlaneSetup`'s default `EventConfig.unknown_event_policy` changed from
  `IGNORE` → `RAISE`. Unmapped `emit_app` calls now raise `UnknownAppEventError`.
  **Migration:** add all event names to `event_map`, or pass
  `EventConfig(unknown_event_policy=UnknownAppEventPolicy.IGNORE)` to restore old behaviour.

- `ResilientControlPlane` / `AsyncResilientControlPlane` MIXED mode: `BUDGET` operations
  changed from `FAIL_OPEN` → `FAIL_CLOSED`. A DB error on `check_budget` now raises
  instead of returning `True`.
  **Migration:** pass
  `category_overrides={OperationCategory.BUDGET: ResilienceMode.FAIL_OPEN}` to restore.

## [0.20.1] - 2026-06-01

### Documented

- **Compatibility & Upgrading guide** — `docs/compatibility.md` now consolidates the
  compatibility policy with a task-oriented cross-version upgrade guide: the breaking
  migrations (facade gateway split, `EventMetadata`/`EmitMetadata`, `ControlPlaneSetup`
  sub-configs, `EventFrame.event_kind` → `kind`, telemetry span rename), the resume/activate
  integrity behavior change, and the opt-in security capabilities. Linked from `README.md`
  and `CLAUDE.md`.

## [0.20.0] - 2026-06-01

### Added

- **Per-session agent revocation is now enforced and facade-exposed** — completes the revocation feature whose primitive shipped in 0.19.0 (the 0.19.0 note called built-in enforcement a follow-up; this is it).
  - **Enforcement (fail-closed):** `McpGateway.handle_tool_call` blocks a revoked agent before tool resolution (emits `TOOL_CALL_BLOCKED` with `reason=agent_revoked`, raises `PolicyDeniedError`), and `ProposalRouter.route()` short-circuits to a `BLOCKED` decision for a revoked agent regardless of its capabilities.
  - **Facade exposure:** `revoke` / `reinstate` / `is_revoked` are surfaced on a new `agents` gateway on both `ControlPlaneFacade` (sync) and `AsyncControlPlaneFacade` (async), plus `revoke_agent` / `reinstate_agent` / `is_agent_revoked` directly on `SyncControlPlane`. Consumers no longer need to reach into the engine to revoke. `AgentRegistry.is_revoked` was added as the async read-side gate.

### Fixed

- **Example API correctness** — 14 examples had three categories of stale calls: missing `await` on `ProposalRouter.route()` (async method called without await); phantom sub-object accesses on raw engine/repo classes (`gate.approvals.create_ticket`, `budget.budget.check_budget`, `guard.lifecycle.acquire_cycle`, `uow.session_repo.sessions.get_session`, etc. — these methods are direct, not nested); and flat attribution kwargs (`agent_id`, `correlation_id`, `routing_decision`, `routing_reason`) passed directly to `EventStore.append()` instead of wrapped in `EventMetadata`. The `quickstart.py` example now runs end-to-end without error.

## [0.19.1] - 2026-06-01

### Changed

- **Internal: `finalize_scorecard` extracted to `_scorecard.py`** — the derived-field computation block (latency percentiles, `avg_cost_per_successful_action`, `handoff_accept_rate`, `approval_grant_rate`) was duplicated verbatim in both the sync and async observer gateways. It is now a single `finalize_scorecard(sc, acc)` helper in `_scorecard.py`, called by both facades. No behaviour change.
- **`is_agent_revoked` uses `EXISTS`** — the storage query now uses a SQL `EXISTS` subquery instead of fetching a row. No behaviour change.

## [0.19.0] - 2026-06-01

### Added

- **Approval grant-rate telemetry (approval-fatigue signal)** — the operational scorecard now tracks `approvals_granted`, `approvals_denied`, and a derived `approval_grant_rate`. A grant rate near 1.0 across many approvals is the classic rubber-stamp / approval-fatigue signal (operators approving without scrutiny), so surfacing it lets hosts alert on it. `export_scorecard()` emits `cp.approvals_granted`, `cp.approvals_denied`, and `cp.approval_grant_rate` metrics. Computed from existing `APPROVAL_GRANTED`/`APPROVAL_DENIED` events — no new event kinds or storage.
- **`AgentMetadata.is_capable(action)`** — single source of truth for an agent's *effective* authority: its own registered capabilities only. `ProposalRouter` now resolves capability through it. Establishes and documents the "delegation does not elevate trust" invariant — delegation (`DelegationGuard`) and handoff (`request_handoff`) are advisory/audit records that never widen a target agent's capabilities, so a sub-agent can't inherit a source's authority. Documented in `integration_identity.md` (new "Delegation and handoff trust" section).
- **Per-session agent revocation primitive** — new `AgentSessionGuard` (`revoke` / `reinstate` / `is_revoked`) revokes one agent's authority within a single session, independent of its global registration and without aborting the whole session — the fine-grained alternative to deregister and the kill switch. Backed by a new `agent_session_revocations` table (sync + async repositories + in-memory fake) and emits state-bearing `EventKind.AGENT_REVOKED` / `AGENT_REINSTATED` audit events. `AgentSessionGuard` and the `AgentSessionRevocation` DTO are exported. Hosts can gate authorization on `is_revoked` today; built-in MCP-gateway and router enforcement is a planned follow-up.

### Fixed

- Gateway classes (the sub-objects exposed on the facades since 0.18.0) are now exported from `agent_control_plane`, and the bundled examples were updated to the gateway API (including a quickstart `ActionProposal` → `ActionProposalRow` fix).

## [0.18.0] - 2026-06-01

### Changed

- **Focused facade gateways** — `ControlPlaneFacade` and `AsyncControlPlaneFacade` no longer expose every operation as a flat method. They are split into focused gateway sub-objects: `.sessions` (open/close/emit/replay/get), `.lifecycle` (activate/pause/resume + cycle locks), `.approvals` (tickets/proposals), `.budget`, `.agentic` (goals/plans/evaluations/guardrails/handoff/checkpoints), `.observer` (list/health/scorecard), and `.maintenance`. Calls move accordingly — e.g. `facade.open_session(...)` → `facade.sessions.open_session(...)`, `facade.activate_session(...)` → `facade.lifecycle.activate_session(...)`.
- **`EventMetadata` for event append** — `EventStore.append` and the event-repository `append` now take a single `EventMetadata` frozen dataclass (`agent_id`, `correlation_id`, `routing_decision`, `routing_reason`, `idempotency_key`) instead of individual keyword arguments.

### Breaking (pre-1.0)

- Facade operations reorganized onto gateway sub-objects (see Changed). Flat `facade.<op>()` calls must move to `facade.<gateway>.<op>()`.
- `EventStore.append` / event-repository `append` signature: individual attribution kwargs → a single `EventMetadata` dataclass.

## [0.17.1] - 2026-06-01

### Fixed

- **Session-state integrity validation now covers every resume/startup path.** `validate_session_integrity()` previously guarded only `resume_session` and stuck-session crash recovery, leaving two holes:
  - `activate_session` (CREATED → ACTIVE) in both `SessionManager` and `AsyncControlPlaneFacade` trusted persisted state without validating it — a persisted-then-tampered CREATED session could activate with corrupt counters. It now validates first.
  - The crash-recovery startup sweep validated only *stuck* sessions (those holding a cycle lock); a non-stuck ACTIVE session with corrupt persisted state (e.g. a negative `used_cost` from rollback/tampering) was silently left runnable. The sweep now validates non-stuck ACTIVE sessions too.
  All of these fail closed (raise `SessionStateIntegrityError`) and emit a state-bearing `SESSION_STATE_INVALID` audit event; clean sessions are left untouched.

### Documented

- `security_model.md` (threat scenario 13) records that the structural invariants catch corruption but not an attacker *lowering* `used_cost`/`used_action_count` to regain budget — those stay non-negative and pass. Sound detection requires reconciling the persisted counter against a complete cost-increment ledger, which does not exist today, so it is a documented follow-up rather than a speculative runtime check.

## [0.17.0] - 2026-06-01

### Added

- **Richer governance event telemetry** — `export_event()` now emits a `cp.`-namespaced attribute set that covers session identity (`cp.session_id`, `cp.agent_id`, `cp.correlation_id`), action identity (`cp.action_id`, `cp.policy_snapshot_id`), runtime context (`cp.runtime_kind`, `cp.live_target_id`, `cp.cwd`, `cp.worktree`, `cp.project_id`), and a new `cp.outcome` attribute derived from the event kind. This closes the observability gap where a trace could show "policy approved" with no signal that the action was ever executed on the intended runtime.
  - New `GovernanceOutcome` enum (`accepted`, `applied`, `denied`, `timeout`, `stale-target`, `wrong-session`, `no-live-target`) is exported from `agent_control_plane`.
  - `HANDOFF_REJECTED` disambiguates into `stale-target`, `wrong-session`, or `no-live-target` based on payload flags set by the host app.
  - Host apps can override the computed outcome by setting `payload["outcome"]` to any `GovernanceOutcome` value.
  - `TracerLike` protocol and `export_scorecard()` are unchanged. The event name changed from `"agent_control_plane.event"` to `"agent_control_plane.governance"` (see Breaking below).
- **Egress capability-grant evaluator** — built-in `EgressEvaluator` (+ `EgressEvaluatorConfig`, `EgressGrant`) models egress as a *capability grant* rather than a destination filter. Reaching an allowlisted destination is necessary but not sufficient: the specific capability exercised at that destination must also be granted, so allowing a host for one operation does not implicitly permit every other operation reachable there. Each `EgressGrant` maps a destination (host or URL; subdomain matching configurable) to the capabilities permitted there; the evaluator fails closed on an unknown destination and on a granted destination invoked with an ungranted capability. `destination_field`/`capability_field` select which proposal attributes carry the destination and capability (defaults `resource_id`/`decision`). Plugs into the existing async `Evaluator` framework (registry, condition trees, parallel evaluation).
- Documented (security_model.md) that `DefaultAssetClassifier` is a coarse destination filter (substring match on the resource id), not a capability grant; use `EgressEvaluator` where reaching a destination must not implicitly permit every operation there.
- **Session state integrity engine** — new `engine/state_integrity.py` validates internal session consistency on resume and crash recovery, closing a class of silent corruption bugs.
  - `validate_session_integrity(state)` checks for negative counters, negative limits, and aborted sessions missing an abort reason.
  - `SessionStateIntegrityError` is raised by `SessionManager.resume_session()` and `CrashRecovery._recover_session()` on violation (fail-closed); the recovery path also emits an audit event before raising.
  - New `EventKind.SESSION_STATE_INVALID` added to the `EventKind` enum for structured audit records.

### Changed

- **`EmitMetadata` dataclass** — `emit()` on `ControlPlaneFacade`, `AsyncControlPlaneFacade`, `ResilientControlPlane`, and `AsyncResilientControlPlane` now takes a single `EmitMetadata` frozen dataclass instead of 7 optional keyword arguments (`agent_id`, `correlation_id`, `idempotency_key`, `state_bearing`, `policy_snapshot_id`, `action_id`, `extra`). Callers must wrap attribution kwargs in `EmitMetadata(...)`. `EmitMetadata` is exported from `agent_control_plane`.
- **`ControlPlaneSetup` sub-configs** — `ControlPlaneSetup.__init__()` now takes three typed sub-config objects instead of 13 flat keyword arguments: `GovernanceConfig` (action names, policy, token budgets), `EventConfig` (event map, unknown-event policy), and `ResilienceConfig` (mode and per-category overrides). All three are exported from `agent_control_plane`.
- **`EventFrame.kind`** — the `event_kind` field on `EventFrame` has been renamed to `kind`. The `event_` prefix was redundant on a class already named `EventFrame`. Any code that accessed `frame.event_kind` must update to `frame.kind`. The OTEL attribute key `cp.event_kind` and the ORM column name are unchanged.

### Breaking (pre-1.0)

- `emit()` signature changed: 7 optional kwargs → `EmitMetadata` dataclass (see Changed above).
- `ControlPlaneSetup.__init__()` signature changed: 13 flat kwargs → 3 sub-config objects (`GovernanceConfig`, `EventConfig`, `ResilienceConfig`).
- `EventFrame.event_kind` renamed to `EventFrame.kind`.
- Telemetry span name changed from `"agent_control_plane.event"` to `"agent_control_plane.governance"`. Any OTel span name filters or dashboards targeting the old name must update.

## [0.16.0] - 2026-06-01

### Added

- **Tool-output inspection (response evaluators)** — `McpGateway` can now screen tool *return values* after execution and before they re-enter the agent's context, closing the gap where governance covered only the request. Tool output is an attack surface even when the tool is trusted (a poisoned README, an injected instruction, an exfiltration URL); pre-execution policy cannot catch it because the request looks benign.
  - `ResponseEvaluator` protocol — synchronous (matching the sync gateway) and decoupled from `mcp/`: it receives a generic output mapping, never the `ToolCallResult`, so `evaluators/` keeps no dependency on the MCP layer.
  - Built-in `RegexResponseEvaluator` (+ `RegexResponseEvaluatorConfig`) screens the string leaves of tool output — both mapping keys and values, since keys also re-enter the agent context — for injection/exfil markers and flags non-allowlisted outbound URLs. Screening is always deny-on-match. The `url_allowlist` host check is the seam where first-class egress capability-grant modeling can later plug in.
  - `McpGateway(..., response_evaluators=[...])` runs evaluators fail-closed after the budget increment: any deny raises `ToolResultRejectedError`, withholds the payload from the caller, and records a state-bearing `McpEventName.TOOL_RESULT_REJECTED` event. Tool cost is still charged — the external call genuinely ran. The evaluator's free-text reason may echo screened output, so it is kept out of the persisted event (which records only the evaluator name and a sanitized category) and out of the caller-facing error; it is written to the local operator log only. With no evaluators configured, gateway behavior is unchanged.
  - New public exports: `ResponseEvaluator`, `RegexResponseEvaluator`, `RegexResponseEvaluatorConfig`, `ToolResultRejectedError`, and `McpEventName.TOOL_RESULT_REJECTED`.

## [0.15.0] - 2026-05-11

### Changed

- **Behavior change:** `TokenBudgetTracker.record_usage()` now writes the ledger row, increments per-config state, and emits the `TOKEN_USAGE_RECORDED` event *before* raising `TokenBudgetExhaustedError` on over-budget calls. Previously the exception fired before any write, leaving the ledger silently underreporting blocked attempts — a real problem for post-call enforcement (the practical pattern for SDKs without an in-process tokenizer, which the README recommends). Callers that catch the exception can no longer assume "raised ⇒ nothing written"; the row and event have already landed. Exception name and message are unchanged.
- `AsyncResilientControlPlane.token_budget_tracker()` context manager now commits the session on `TokenBudgetExhaustedError` (instead of rolling back) so the ledger row that `record_usage` writes pre-raise actually persists for consumers using the documented async-session-per-call pattern. Other exceptions still roll back as before.

## [0.14.3] - 2026-05-11

Addresses three friction points reported via GitHub issues #2, #3, #4 from the v0.14.2 dogfooding integration.

### Added

- `TokenBudgetTracker.from_session(session, event_store=None)` — classmethod factory for consumers in async-session-per-request architectures who want to record budget usage in the *same* transaction as other ORM work. Caller owns the session lifecycle. Closes #3.
- `TokenUsage.estimated_cost_usd` and `TokenBudgetConfig.max_cost_usd` now accept `float` input and coerce via `Decimal(str(v))` to preserve precision. Removes the `Decimal(0.0030) == Decimal("0.00299999…")` footgun for consumers with float-based pricing tables. Closes #4.

### Changed

- `AsyncSqlAlchemyTokenBudgetRepo.__init__` and `SyncSqlAlchemyTokenBudgetRepo.__init__` now lazy-call `register_models()` if the `ModelRegistry` is empty. Eliminates the silent `RuntimeError: Model 'TokenBudgetConfig' not registered` trap for consumers using the repos directly (CLI tools, admin scripts, migration helpers) without first building the facade. No-op when consumers have registered their own custom models. Closes #2.

## [0.14.2] - 2026-05-11

### Added

- `AsyncResilientControlPlane.token_budget_tracker()` — async context manager that yields a `TokenBudgetTracker` bound to a fresh DB session, commits on clean exit, rolls back on exception. Removes per-call `AsyncSqlAlchemyTokenBudgetRepo(session)` ceremony for consumers integrating budget tracking from request handlers.

### Changed

- `TokenBudgetTracker.record_usage()` and the `TokenBudgetRepository` / `AsyncTokenBudgetRepository` protocols now accept `session_id: UUID | None`. When `None`, the ledger row is recorded without a session FK and the `TOKEN_USAGE_RECORDED` event emission is skipped (event emission requires a session). Enables tracker use for tenant-scoped LLM cost ceilings that exist outside a control-plane session.
- Reference `TokenUsageLedgerRow.session_id` is now nullable to match. Consumers using the reference model will need a column-alter migration; custom models built on `TokenUsageLedgerMixin` are unaffected.

## [0.14.1] - 2026-03-24

### Changed

- `PolicyEngine.classify_action_tier()` now accepts an optional `can_auto_approve` keyword argument. When provided, skips the internal sync `_can_auto_approve()` check. This allows async callers (like `ProposalRouter`) to pass the result of `can_auto_approve_with_tree()` so condition trees are evaluated during routing.
- `ProposalRouter.route()` now calls `can_auto_approve_with_tree()` before `classify_action_tier()`, making condition trees on `AutoApproveConditions.condition_tree` effective end-to-end through the routing path. Previously, condition trees were only accessible via direct `can_auto_approve_with_tree()` calls.

## [0.14.0] - 2026-03-24

### Added

- **Steering action tier** — new `ActionTier.STEER` classification that returns corrective guidance instead of blocking or requiring approval:
  - `SteeringContext` DTO with `guidance`, `suggested_actions`, `max_retries`, and `metadata` fields
  - `SteeringActionHandler` polymorphic handler builds context from policy's auto_approve/unrestricted alternatives
  - `RoutingDecision.steering` field populated automatically by `ProposalRouter` for steered proposals
  - `SteeringRequiredError` raised by `McpGateway` with full `SteeringContext` for MCP tool calls
  - `McpEventName.TOOL_CALL_STEERED` event for audit trail
  - `ActionTiers.steer` list in `PolicySnapshot` for configuring which actions get steered
- **Pluggable evaluator framework** — new `evaluators/` subpackage for extensible policy evaluation:
  - `Evaluator` protocol with `name`, `config_schema`, and async `evaluate()` method
  - `EvaluatorResult` DTO (`allow`, `reason`, `metadata`)
  - `EvaluatorRegistry` with manual registration and automatic entry-point discovery (`agent_control_plane.evaluators` group)
  - Built-in `RegexEvaluator` (pattern matching on proposal fields with deny/allow-on-match modes)
  - Built-in `ListEvaluator` (allowlist/blocklist evaluation with blocklist priority)
- **Composite condition trees** — recursive boolean condition trees for policy rule composition:
  - Leaf conditions: `RiskLevelCondition`, `WeightCondition`, `ScoreCondition`, `ActionCondition`, `AssetCondition`, `EvaluatorCondition`
  - Composite conditions: `AndCondition`, `OrCondition`, `NotCondition` with short-circuit evaluation
  - `ConditionNode` discriminated union type with max depth 6 enforcement
  - `ConditionEvaluator` engine for evaluating condition trees against proposals
  - `AutoApproveConditions.condition_tree` optional field for tree-based auto-approve rules
  - `PolicyEngine.can_auto_approve_with_tree()` async method for condition-tree evaluation
- **Cancel-on-deny parallel evaluation** — concurrent evaluator execution with early cancellation:
  - `ParallelPolicyEvaluator` with configurable `max_concurrent` semaphore (default 3)
  - `ParallelEvaluationResult` with `overall_allow`, per-evaluator `results`, `cancelled_count`, and `elapsed_ms`
  - Fail-closed semantics: evaluator exceptions treated as deny, remaining tasks cancelled on first deny
- New test suites: `tests/test_steering.py`, `tests/test_evaluator_plugins.py`, `tests/test_condition_trees.py`, `tests/test_parallel_evaluator.py`

### Integration pattern

The four features compose into the existing proposal lifecycle as optional steps:

```
1. PolicyEngine.classify()              — existing (now supports STEER tier)
2. ConditionEvaluator.evaluate()        — NEW (optional tree-based auto-approve)
3. ProposalRouter.route()               — existing (now populates SteeringContext)
4. ParallelPolicyEvaluator.evaluate_all — NEW (optional concurrent evaluators)
5. ApprovalGate / BudgetTracker         — existing
6. Execution                            — existing
7. EventStore.append()                  — existing
```

Inspired by patterns from [agentcontrol/agent-control](https://github.com/agentcontrol/agent-control).

## [0.13.0] - 2026-03-20

### Added

- **`AsyncResilientControlPlane`** (`async_resilient.py`): async mirror of `ResilientControlPlane`, wrapping `AsyncControlPlaneFacade` with the same `ResilienceMode` / `OperationCategory` semantics. Covers all async facade methods including `activate_session`, `pause_session`, `resume_session`, `acquire_cycle`, `release_cycle`, `recover_stuck_sessions`, and `check_stuck_cycles`.
- **`ControlPlaneSetup.build_async()`**: async builder variant that returns `AsyncResilientControlPlane`. Table creation is handled automatically by the async facade on first use.
- New test suite: `tests/test_async_resilient.py`

## [0.12.0] - 2026-03-19

### Added

- **`ResilientControlPlane`** (`resilient.py`): wrapper around `ControlPlaneFacade` with built-in fail-open/fail-closed error handling. Three resilience modes:
  - `FAIL_OPEN` — all operations return safe defaults on error
  - `FAIL_CLOSED` — all operations raise on error
  - `MIXED` (default) — state-bearing operations fail-closed, telemetry/query/budget-checks fail-open
  - Per-category overrides via `category_overrides` parameter
- **`ControlPlaneSetup`** (`setup.py`): one-stop configuration builder that replaces multi-step bootstrap ceremony. Handles alias profile registration, action name registration, event mapper configuration, table creation, and resilient facade wrapping in a single `.build()` call
- **New enums**: `ResilienceMode` (fail_open/fail_closed/mixed), `OperationCategory` (state_bearing/telemetry/query/budget)
- **Onboarding tiers**: `__init__.py` exports annotated with tier comments (start here → core facades → composable engines)
- **ADR-0009**: documents the wrapper facade anti-pattern observed in two independent consumers, and why `ResilientControlPlane` and `ControlPlaneSetup` belong in the library
- New test suites: `tests/test_resilient.py` (18 tests), `tests/test_setup.py` (15 tests)
- New example: `examples/resilient_facade_demo.py`

### Integration pattern

Replaces ~200–400 lines of wrapper code in each consumer with ~10 lines:

```python
cp = ControlPlaneSetup(
    database_url="sqlite:///./cp.db",
    governance=GovernanceConfig(action_names=["place_order", "cancel_order"]),
    events=EventConfig(event_map={"job_started": EventKind.CYCLE_STARTED}),
    resilience=ResilienceConfig(mode=ResilienceMode.MIXED),
).build()
# cp is a ResilientControlPlane — no try/except needed
```

## [0.11.0] - 2026-03-19

### Added

- **Token governance engines** for identity-scoped, time-windowed token budget enforcement and model access policy:
  - `TokenBudgetTracker` engine (`engine/token_budget_tracker.py`): async engine that enforces per-identity (user/org/team) token and cost budgets across daily, weekly, and monthly windows. Checks budget limits, records usage with automatic window computation, and emits `TOKEN_USAGE_RECORDED` events.
  - `ModelGovernor` engine (`engine/model_governor.py`): sync engine for model tier classification (`STANDARD`, `PREMIUM`, `RESTRICTED`) and access policy enforcement. Supports tier-based restrictions per action tier and per-user identity overrides.
- **New DTOs** (`types/token_governance.py`):
  - `IdentityContext` — user/org/team identity for token attribution
  - `TokenUsage` — per-interaction token counts and cost
  - `TokenBudgetConfig` — budget limits per identity and time period
  - `TokenBudgetState` — current accumulated usage against a budget
  - `TokenBudgetCheckResult` / `ModelAccessResult` — governance check results
  - `TokenUsageSummary` — aggregated usage for reporting
  - `ModelGovernancePolicy` — model tier assignments and access rules
- **New enums**: `BudgetPeriod` (daily/weekly/monthly/unlimited), `ModelTier` (standard/premium/restricted)
- **New `EventKind` members**: `TOKEN_BUDGET_EXHAUSTED`, `MODEL_ACCESS_DENIED`, `TOKEN_USAGE_RECORDED`
- **New ID types**: `UserId`, `OrgId`, `TeamId`, `ModelId` NewType aliases
- **Storage protocols**: `TokenBudgetRepository` / `AsyncTokenBudgetRepository` protocol pair for token budget persistence
- **Model mixins**: `TokenBudgetConfigMixin`, `TokenUsageLedgerMixin`, `TokenBudgetStateMixin` for host-app ORM composition
- **Reference models**: `TokenBudgetConfigRow`, `TokenUsageLedgerRow`, `TokenBudgetStateRow` registered in `register_models()`
- **MCP gateway fields**: optional `model_id` and identity fields on `ToolCallContext`, token tracking fields on `ToolCallResult` (backwards-compatible)
- **Test infrastructure**: `InMemoryTokenBudgetRepository` fake for testing
- New test suites: `tests/test_model_governor.py` (15 tests), `tests/test_token_budget_tracker.py` (19 tests)

### Integration pattern

The new engines are **optional composable steps** in the proposal lifecycle, not wired into `ProposalRouter` internals — matching the `SessionRiskAccumulator` pattern:

```
1. PolicyEngine.classify()              — existing
2. ModelGovernor.check_access()          — NEW (sync, before route)
3. ProposalRouter.route()                — existing
4. ApprovalGate                          — existing
5. TokenBudgetTracker.check_budget()     — NEW (async, before execution)
6. BudgetTracker                         — existing (session-level)
7. Execution                             — existing
8. TokenBudgetTracker.record_usage()     — NEW (after execution)
9. EventStore.append()                   — existing
```

## [0.10.0] - 2026-03-18

### Added

- **`SessionRiskAccumulator` engine** (`engine/session_risk_accumulator.py`): watches action chains across a session and escalates risk when accumulated score thresholds or named action-sequence patterns are detected.
  - Score-based escalation: LOW=1.0, MEDIUM=3.0, HIGH=5.0 per action; configurable thresholds for MEDIUM (default 5.0) and HIGH (default 10.0) escalation.
  - Pattern-based escalation: contiguous sliding-window matching of ordered action sequences (e.g. `read_crm → query_database → send_email` = data-exfiltration chain).
  - Slots between `classify_risk_level()` and `classify_action_tier()` as an optional host-app step; not wired into `ProposalRouter` or `SyncControlPlane`.
  - Emits `SESSION_RISK_ESCALATED` telemetry event (non-state-bearing) when escalation occurs and an `EventStore` is configured.
- **`RiskPattern` / `SessionRiskState` / `SessionRiskEscalation` DTOs** (`types/risk.py`): typed contracts for pattern definitions, per-session accumulation state, and escalation results.
- **`EventKind.SESSION_RISK_ESCALATED`** added to the `EventKind` enum for structured telemetry.
- New example: `examples/session_risk_accumulator_demo.py` — demonstrates score accumulation, pattern detection, session isolation, and event emission.

## [0.9.5] - 2026-03-08

### Changed

- Published release for guarded release-tag workflow and tag/version parity checks.

## [0.9.4] - 2026-03-08

### Fixed

- Package version metadata now matches release tag (`0.9.4`) for package managers and runtime version checks.
- Added a guarded local release-tag workflow (`make release-tag VERSION=x.y.z`) to enforce tag/version parity and prevent future metadata drift.

## [0.9.2] - 2026-03-08

### Fixed

- Package version metadata now matches release tag (`0.9.2`) for package managers and runtime version checks (`importlib.metadata`, `agent_control_plane.__version__`, `agent_control_plane.get_version()`).

## [0.9.1] - 2026-03-08

### Changed

- Added root package version helpers (`__version__`, `get_version()`) and documented naming conventions.
- Superseded by `v0.9.2` for package metadata correctness (`v0.9.1` tag still reported version `0.9.0`).

### Breaking (pre-1.0)

- Removed `*DTO` suffixes from public type names in `agent_control_plane.types` and facade signatures.
- Public model exports were renamed to `*Row` to avoid collisions with suffix-free domain type names:
  - `ActionProposalRow`
  - `ApprovalTicketRow`
  - `PolicySnapshotRow`
- Query and scorecard types were renamed to suffix-free forms (for example: `Page`, `SessionHealth`, `StateChangePage`, `ControlPlaneScorecard`).

### Added

- New first-class proposal creation APIs:
  - `ControlPlaneFacade.create_proposal(proposal, command_id=...)`
  - `AsyncControlPlaneFacade.create_proposal(proposal, command_id=...)`
- Proposal repository protocol/storage support for `create_proposal(...)` in sync and async SQLAlchemy backends.
- New deterministic helper for proposal command IDs:
  - `proposal_command_id(session_id, resource_id, resource_type, decision, ...)`
- Experimental capability contracts in `agent_control_plane.experimental.capabilities`:
  - `CapabilityProvider`, `CapabilitySet`, `CapabilityDescriptor`
  - `ControlPlaneCapability`, `StaticCapabilityProvider`, mapping helpers
- Builder composition helpers now accept optional `capability_provider` and expose `get_capabilities()` on service bundles.
- New compatibility reference: `docs/compatibility.md`.
- Package version helpers at root export surface:
  - `__version__`
  - `get_version()`

### Changed

- Documentation now includes an explicit dev/prod DB guide (SQLite vs Postgres), reliability checklist, and expanded operations runbook for deployment and incident response.
- Architecture/README now describe capability detection as a composition-time extension point (informational only, non-authoritative for governance enforcement).
- Naming docs now standardize role-based conventions (domain/contract types, `*Row` persistence classes, no `DTO` suffixes).
- ADR guidance is now documented in `docs/adr/README.md` for decision context and change rationale.
- Release notes for behavior/public-contract changes should include relevant ADR links.

## [0.7.0] - 2026-03-08

### Added

- Deterministic benchmark primitives for agentic experimentation:
  - `BenchmarkScenarioSpec`, `BenchmarkRunSpec`, `BenchmarkRunResultDTO`, `FitnessWeights`
  - `run_benchmark(...)`, `run_batch(...)`, `hash_config(...)`, `WeightedFitnessEvaluator`
- Pluggable policy interfaces for evaluator and guardrail decisions:
  - `EvaluatorPolicy`, `GuardrailPolicy`
  - `ThresholdEvaluatorPolicy`, `PassThroughGuardrailPolicy`
- Telemetry export helpers for events and scorecards:
  - `export_event(...)`, `export_scorecard(...)`
  - `TracerLike`, `MeterLike` protocol contracts
- Richer operational scorecards (sync + async) including:
  - guardrail allow counts and policy-code histograms
  - evaluation block-reason histograms
  - budget denied/exhausted counters
  - approval and checkpoint->rollback latency percentiles
  - average cost per successful action and handoff acceptance rate

### Changed

- Public exports now include benchmark DTOs/utilities, policy interfaces, and telemetry helpers.

## [0.6.0] - 2026-03-08

### Added

- New agentic-governance DTOs and exports:
  - checkpoints/rollback (`SessionCheckpointDTO`, `RollbackResultDTO`)
  - goal/planning (`GoalDTO`, `PlanDTO`, `PlanStepDTO`, `PlanProgressDTO`)
  - evaluation/guardrails (`EvaluationResultDTO`, `GuardrailDecisionDTO`)
  - handoff/scorecard (`HandoffResultDTO`, `ControlPlaneScorecardDTO`)
- New enums for agentic workflows:
  - `GoalStatus`, `PlanStepStatus`, `EvaluationDecision`, `GuardrailPhase`
- New sync/async facade primitives:
  - `create_checkpoint`, `list_checkpoints`, `rollback_to_checkpoint`
  - `create_goal`, `create_plan`, `start_plan_step`, `complete_plan_step`, `get_plan_progress`
  - `record_evaluation`, `apply_guardrail`, `request_handoff`, `get_operational_scorecard`
- New tests validating core agentic primitive flows:
  - `tests/test_agentic_primitives.py`

## [0.5.3] - 2026-03-08

### Added

- Companion gateway runnable entrypoint at `examples/companion_gateway/main.py`.
- Companion gateway auth policy hooks:
  - `DenyAllAuthPolicy` (default)
  - `AllowAllAuthPolicy`
  - `BearerTokenAuthPolicy`
- Contract tests now validate OpenAPI request bodies and common error responses (`404`, `409`, `422`).

### Changed

- Companion gateway now returns standardized error envelopes (`ErrorResponse`) for HTTP and validation errors.
- OpenAPI contract now declares `401` and `422` responses for gateway endpoints.

### Fixed

- Package version metadata now matches the latest release tag (`0.5.3`) for package managers and `importlib.metadata`.

## [0.5.0] - 2026-03-08

### Added

- `ControlPlaneFacade` now supports sync approval write operations:
  - `create_ticket`
  - `approve_ticket`
  - `deny_ticket`
- README now includes a canonical state-feed projection consumer loop using `get_state_change_feed(...)`.
- Sync facade tests now cover:
  - approval write flow behavior and command-id idempotency
  - end-to-end state-feed projection convergence against canonical reads
  - alias helper usage in a boundary payload workflow
- Added canonical HTTP API contract at `docs/openapi/control-plane-v1.yml` for companion gateway services and dashboards.
- Added companion gateway starter at `examples/companion_gateway` with:
  - REST endpoints mapped to facade/query operations
  - minimal embedded dashboard endpoint (`/dashboard`)
- Added OpenAPI contract response tests for the companion gateway against `docs/openapi/control-plane-v1.yml`.

### Changed

- README now points to the OpenAPI contract and clarifies the companion-service pattern for API/UI deployment.
- CI now validates OpenAPI specs via `make openapi-check`.

## [0.3.2] - 2026-03-08

### Added

- Public alias utility helpers in `agent_control_plane.types`:
  - `apply_inbound_aliases(data, profile)`
  - `apply_outbound_aliases(data, profile)`
- Package root exports now include alias utility helpers for non-DTO mapping workflows.

### Changed

- `RiskLimits.validate_extension()` now fails fast when no extension schema is registered, matching `extension_as()` semantics.

## [0.3.1] - 2026-03-08

### Fixed

- Resolved mypy failures in alias key normalization and profiled dump typing.
- Resolved MCP gateway action typing mismatch for `ActionValue` vs enum `.value` access.

## [0.2.0] - 2026-03-07

### Added

- New query/feed types in `agent_control_plane.types.query`:
  - `PageDTO`
  - `StateChangeDTO`
  - `StateChangePageDTO`
  - `SessionHealthDTO`
  - `CommandResultDTO`
- New control-plane command ledger model:
  - `CommandLedgerMixin`
  - `CommandLedger` reference model (`command_ledger` table)
- New storage protocol surfaces:
  - Proposal reads: `get_proposal`, `list_proposals`
  - Ticket reads: `get_ticket` (sync), `list_tickets`
  - Event feed reads: `list_state_bearing_events`
  - Command idempotency repository: `get_command`, `record_command`
- New SQLAlchemy repository implementations:
  - `AsyncSqlAlchemyCommandRepo`
  - `SyncSqlAlchemyCommandRepo`
- New facade read APIs (async and sync):
  - `get_proposal`, `list_proposals`
  - `get_ticket`, `list_tickets`
  - `get_state_change_feed`
  - `get_health_snapshot`
- Async command-id idempotency support for key mutations:
  - `open_session`
  - `create_ticket`
  - `approve_ticket`
  - `deny_ticket`

### Changed

- `AsyncSqlAlchemyUnitOfWork` and `SyncSqlAlchemyUnitOfWork` now expose `command_repo`.
- Public exports updated in package root, `storage`, `models`, and `types` modules for new query/feed/idempotency symbols.
- Async facade test suite expanded to cover:
  - proposal/ticket read APIs
  - state-change feed behavior
  - health snapshot
  - command-id idempotency on repeated calls

## [0.1.9] - 2026-03-07

### Added

- Added `AsyncControlPlaneFacade.get_ticket(ticket_id)` to fetch a single approval ticket by ID regardless of status.
- Added async approval repository `get_ticket(ticket_id)` support in protocols and SQLAlchemy async storage.
- Added async facade tests covering:
  - existing ticket lookup by ID
  - missing ticket lookup returning `None`
  - lookups across `PENDING`, `APPROVED`, `DENIED`, and `EXPIRED` statuses

## [0.1.8] - 2026-03-06

### Added

- Expanded `AsyncControlPlaneFacade` operations so async hosts can avoid direct repository/UoW usage for common flows:
  - Session lifecycle: `list_sessions`, `activate_session`, `pause_session`, `resume_session`, `set_active_cycle`
  - Concurrency helpers: `acquire_cycle`, `release_cycle`
  - Approvals: `create_ticket`, `approve_ticket`, `deny_ticket`, `get_pending_tickets`, `expire_timed_out_tickets`
  - Policy creation: `create_policy`
  - Recovery helpers: `recover_stuck_sessions`, `check_stuck_cycles`
- Typed ID aliases in `agent_control_plane.types.ids`:
  - `AgentId`
  - `ResourceId`
  - `IdempotencyKey`

### Changed

- Key public/storage signatures now accept typed ID aliases for stronger compile-time contracts.
- MCP and engine call sites were updated to convert boundary strings into typed ID aliases.

## [0.1.7] - 2026-03-06

### Changed

- `KillSwitch` now returns typed `KillSwitchResult` objects (replacing untyped dictionaries).
- `KillResultDTO.session_id` is now `UUID | None` instead of string.
- `RequestFrame.action` now uses typed `ActionName` values with fail-closed parsing.
- `SessionState.abort_reason` now uses `AbortReason | None`.
- `asset_scope` in session/policy DTOs now uses `AssetScope | None`.

### Added

- New enum: `AssetScope`.
- New typed DTO: `KillSwitchResult`.

## [0.1.6] - 2026-03-06

### Changed

- `ControlPlaneFacade.close_session()` now defaults to `final_event_kind=None` to avoid accidental double-emits.
- `ControlPlaneFacade.emit(...)` now accepts the same attribution/state-bearing options as low-level sync emit paths.
- `EventFrame` now includes `state_bearing`.
- SQLAlchemy async/sync event repositories now persist and hydrate `state_bearing` as a first-class field.

### Added

- `AsyncControlPlaneFacade` for async-native integration paths.
- `ScopedModelRegistry` and `registry_scope(...)` for instance-scoped registry isolation.
- Facade constructor injection for engine/session factory/UoW factory/registry in sync and async entrypoints.
- Lightweight builders:
  - `build_session_event_budget(...)`
  - `build_kill_switch_stack(...)`

## [0.1.5] - 2026-03-06

### Added

- New security and operations documentation:
  - `docs/security_model.md`
  - `docs/operations_runbook.md`
  - `docs/integration_identity.md`

### Changed

- README positioning now explicitly differentiates embedded/self-hosted usage from hosted control-plane platforms.
- README now includes an identity/zero-trust integration section and links to operator/security docs.
- Architecture docs now include:
  - embedded deployment posture
  - identity boundary guidance
  - control objectives
  - explicit non-goals

## [0.1.4] - 2026-03-06

### Added

- `SessionLifecycleResult` DTO for sync lifecycle operations.
- `SyncControlPlane.complete_session()` and `SyncControlPlane.abort_session()` now return `SessionLifecycleResult`.
- `ControlPlaneFacade.close_session()` and `ControlPlaneFacade.abort_session()` now return `SessionLifecycleResult`.

### Changed

- `emit_app_event(...)` and `ControlPlaneFacade.emit_app(...)` now accept optional overrides for:
  - `state_bearing`
  - `agent_id`
  - `correlation_id`
  - `idempotency_key`
- README now highlights importing `UnknownAppEventPolicy` from `agent_control_plane.types`.

### Additional scope included in 0.1.4


### Added

- New embedded MCP gateway module: `agent_control_plane.mcp`.
- `McpGateway` for governed MCP tool-call execution.
- Typed MCP gateway interfaces:
  - `ToolCallContext`
  - `ToolCallResult`
  - `ToolExecutor`
  - `ToolPolicyMap`
  - `McpGatewayConfig`
  - `McpEventMapper`
- Typed MCP event enum: `McpEventName`.
- Typed MCP governance errors:
  - `McpGovernanceError`
  - `PolicyDeniedError`
  - `ApprovalRequiredError`
  - `BudgetDeniedError`
  - `KillSwitchActiveError`
  - `ToolExecutionError`
- MCP gateway example: `examples/mcp_tool_gateway.py`.
- MCP gateway tests: `tests/test_mcp_gateway.py`.

### Changed

- `SyncControlPlane` now exposes:
  - `session_scope()` for extension flows that need a raw session context.
  - `get_session(session_id)` for typed session-state reads.
- `ControlPlaneFacade` now exposes `get_session(session_id)`.
- README expanded with MCP tool-call gateway integration guidance.

## [0.1.3] - 2026-03-06

### Changed

- **Comparable RiskLevel**: Refactored `RiskLevel` to be a comparable enum with numeric ranking. This enables safer, more readable threshold checks (e.g., `risk_level <= max_risk_tier`).
- **Simplified Policy Engine**: Removed fragile list-index based risk comparisons in favor of direct enum comparison operators.

### Added

- New unit tests for risk level comparison logic in `tests/test_enums.py`.

## [0.1.2] - 2026-03-06

### Added

- First-class sync event APIs on `SyncControlPlane`:
  - `emit_event(...)`
  - `replay_events(...)`
  - `emit_app_event(...)`
- Typed app-event mapping surface:
  - `AppEventMapper` protocol
  - `DictEventMapper` registry mapper
  - `MappedEventDTO`
  - `UnknownAppEventError`
  - `UnknownAppEventPolicy`
- New `ControlPlaneFacade` high-level sync API for host application integration.
- New tests for sync event APIs, mapper behavior, and facade lifecycle flow.

### Changed

- Sync APIs now support direct app-event-to-control-event mapping without thread-loop adapters.
- Public API exports updated for sync facade and app-event mapping primitives.
- README sync integration docs expanded with event/facade guidance.

## [0.1.1] - 2026-03-06

### Added

- New finite-domain enums for stronger API typing:
  - `RoutingResolutionStep`
  - `AssetMatch`
  - `AgentScope`
- `KillResultDTO` for typed sync kill-switch responses.

### Changed

- Router decisions now use typed `RoutingResolutionStep` instead of raw string step names.
- Asset classifier contract now returns `AssetMatch` instead of string values.
- Event paths now use typed `EventKind` through:
  - `EventStore`
  - storage protocols
  - async/sync SQLAlchemy repositories
  - `EventFrame`
- Session/proposal repository interfaces now use enum types for status/mode fields:
  - `SessionStatus` for session filtering
  - `ProposalStatus` for proposal status updates
  - `ExecutionMode` in session creation paths (`SessionManager`, `SyncControlPlane`)
- Sync API `kill()` / `kill_all()` now return `KillResultDTO` (typed scope and counters).

### Fixed

- Removed remaining string comparisons in examples and policy/router tests where enum comparisons are now authoritative.

### Additional scope included in 0.1.1


### Added

- **Agent Registry**: Central engine for managing registered agent identities, versions, and tags.
- **Capability Governance**: Formalized agent capabilities (e.g., "I can isolate pods") mapped to allowed actions.
- **Governed Delegation**: New `DelegationGuard` for secure task hand-off between agents with full audit trail.
- **Polymorphic Routing**: Refactored `PolicyEngine` to use `ActionPolicyHandler` pattern for cleaner, extensible routing logic.
- **Audit Viewer**: New `examples/audit_viewer.py` utility for replaying and formatting session event timelines.
- **Identity-Validated Routing**: `ProposalRouter` now optionally validates that proposing agents are registered and authorized for specific actions.
- **Advanced Stress-Test Examples**:
  - `examples/zombie_agent.py`: Validates crash recovery.
  - `examples/ghosted_agent.py`: Validates timeout escalation.
  - `examples/panic_agent.py`: Validates global kill switch behavior.
  - `examples/compliance_agent.py`: Validates regex-based asset scoping.
  - `examples/rate_limited_agent.py`: Validates concurrency and budget limits.
  - `examples/multi_agent_delegation.py`: Validates identity-linked delegation flows.

### Changed

- **Enum Migration**: Comprehensive refactor to use typed enums (`ActionName`, `RiskLevel`, `EventKind`, `ExecutionMode`) across all engines, DTOs, and repositories.
- **Improved Type Safety**: Resolved all `mypy` strict type-checking issues across the entire `src/` directory.
- **Kill Switch Metadata**: `KillSwitch` now returns `KillSwitchScope` enum values in metadata dictionaries for better consistency.
- **Timeout Refactor**: `TimeoutEscalation` logic consolidated into `ApprovalGate.expire_timed_out_tickets()`.

### Fixed

- **SQL Timeout Reliability**: Replaced Python-side UTC comparisons with SQL `func.now()` for robust multi-timezone ticket expiration.
- **Crash Recovery Constructor**: Added missing `event_repo` argument to `CrashRecovery` initialization.
- **Session Policy Consistency**: Fixed `SessionManager.create_policy()` to return `UUID` directly, resolving SQLAlchemy persistence crashes.
- **Policy Prioritization**: Improved `PolicyEngine` to correctly prioritize explicit `always_approve`/`auto_approve` lists over generic risk levels.
- **Case-Insensitivity**: Policy list matching is now case-insensitive for better usability.

## [0.1.0] - 2026-03-06

### Added

- Initial public release of a production-oriented agent governance control plane.
- Core engines:
  - `PolicyEngine`
  - `ProposalRouter`
  - `ApprovalGate`
  - `BudgetTracker`
  - `ConcurrencyGuard`
  - `KillSwitch`
  - `SessionManager`
  - `EventStore`
- Recovery handlers:
  - `CrashRecovery`
  - `TimeoutEscalation`
- Repository-driven storage architecture:
  - `SessionRepository`, `EventRepository`, `ApprovalRepository`, `ProposalRepository`
  - `AsyncUnitOfWork`, `SyncUnitOfWork`
- SQLAlchemy backends:
  - `AsyncSqlAlchemyUnitOfWork` + async repos
  - `SyncSqlAlchemyUnitOfWork` + sync repos
- First-class sync API:
  - `SyncControlPlane`
- Model and typing surface:
  - Reference ORM exports in `agent_control_plane.models`
  - Typed DTOs/enums for proposals, sessions, approvals, policies, and frames
  - `ModelRegistry` + SQLAlchemy mixins for host model composition
- Examples:
  - `examples/quickstart.py`
  - `examples/quickstart_sync.py`
  - `examples/security_agent.py`

### Changed

- `SessionManager.create_policy()` returns a `UUID`.
- `PolicyEngine.classify_action_tier()` respects explicit `always_approve` and `auto_approve` lists.
- Policy/action flow now uses typed enums (`ActionName`) internally with exact matching.
- Unknown actions are fail-closed (`ActionName.UNKNOWN`) and classified as blocked.
- Public package exports include storage protocols/backends, reference models, and sync API.
- Documentation updated to reflect async/sync UnitOfWork integration patterns.

### Fixed

- SQLite JSON serialization behavior in quickstart policy persistence (`model_dump(mode="json")`).
- Approval scope persistence consistency (`scope_resource_ids` support in model mixins).
- Event buffering preserves routing metadata (`routing_decision`, `routing_reason`).
- Event sequence allocation error reporting improved for missing counters.
- Crash recovery exception handling narrowed to expected runtime/value failures.

### Removed

- Removed `examples/sync_adapter.py` thread-loop bridge from the release surface.
