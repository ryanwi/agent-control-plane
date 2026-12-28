"""Shared read-side projections over replayed events — pure, no I/O.

Used by both ControlPlaneFacade (sync) and AsyncControlPlaneFacade (async) so each
facade keeps only its own replay call.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from uuid import UUID

from agent_control_plane.types.agentic import Goal, Plan, PlanProgress, SessionCheckpoint
from agent_control_plane.types.enums import EventKind
from agent_control_plane.types.frames import EventFrame

_BUDGET_DENIAL_REASONS = ("budget_denied", "budget_exhausted")


def plan_progress_from_events(events: Sequence[EventFrame], goal_id: UUID) -> PlanProgress:
    goal = next(
        (
            Goal.model_validate(e.payload)
            for e in events
            if e.kind == EventKind.GOAL_CREATED and isinstance(e.payload, dict) and e.payload.get("id") == str(goal_id)
        ),
        None,
    )
    if goal is None:
        raise ValueError(f"Goal not found: {goal_id}")
    plan = next(
        (
            Plan.model_validate(e.payload)
            for e in events
            if e.kind == EventKind.PLAN_CREATED
            and isinstance(e.payload, dict)
            and e.payload.get("goal_id") == str(goal_id)
        ),
        None,
    )
    total_steps = completed_steps = failed_steps = running_steps = 0
    if plan is not None:
        total_steps = len(plan.steps)
        for e in events:
            if not isinstance(e.payload, dict) or e.payload.get("plan_id") != str(plan.id):
                continue
            if e.kind == EventKind.PLAN_STEP_COMPLETED:
                completed_steps += 1
            elif e.kind == EventKind.PLAN_STEP_FAILED:
                failed_steps += 1
            elif e.kind == EventKind.PLAN_STEP_STARTED:
                running_steps += 1
    return PlanProgress(
        goal=goal,
        plan=plan,
        total_steps=total_steps,
        completed_steps=completed_steps,
        failed_steps=failed_steps,
        running_steps=running_steps,
    )


def checkpoints_from_events(events: Iterable[EventFrame]) -> list[SessionCheckpoint]:
    return [
        SessionCheckpoint.model_validate(e.payload)
        for e in events
        if e.kind == EventKind.CHECKPOINT_CREATED and isinstance(e.payload, dict)
    ]


def find_checkpoint(events: Iterable[EventFrame], checkpoint_id: UUID) -> SessionCheckpoint | None:
    """Return the checkpoint with *checkpoint_id*, validating only the matching payload."""
    wanted = str(checkpoint_id)
    for e in events:
        if e.kind == EventKind.CHECKPOINT_CREATED and isinstance(e.payload, dict) and e.payload.get("id") == wanted:
            return SessionCheckpoint.model_validate(e.payload)
    return None


def count_budget_denials(events: Iterable[EventFrame]) -> int:
    return sum(
        1
        for e in events
        if e.kind == EventKind.KILL_SWITCH_TRIGGERED
        and isinstance(e.payload, dict)
        and e.payload.get("reason") in _BUDGET_DENIAL_REASONS
    )
