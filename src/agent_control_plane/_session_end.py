"""Pure rules for ending a session, shared by the sync and async facades."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from agent_control_plane.types.enums import AbortReason, EventKind, SessionStatus


def session_end_fields(
    current: SessionStatus, final_event_kind: EventKind | None, abort_details: str | None
) -> dict[str, Any]:
    """Column updates that end a session, so its status agrees with its final event.

    A session that is already aborted (e.g. by the kill switch) stays aborted and keeps
    its original reason, whatever the final event is.
    """
    fields: dict[str, Any] = {"active_cycle_id": None, "updated_at": datetime.now(UTC)}
    if current == SessionStatus.ABORTED:
        return fields
    if final_event_kind == EventKind.SESSION_ABORTED:
        return fields | {
            "status": SessionStatus.ABORTED,
            "abort_reason": AbortReason.SYSTEM_ERROR,
            "abort_details": abort_details,
        }
    return fields | {"status": SessionStatus.COMPLETED}


def abort_details_from_payload(payload: Mapping[str, Any] | None) -> str | None:
    """Abort details for a caller-supplied SESSION_ABORTED payload: ``abort_reason``, else ``reason``."""
    values = payload or {}
    details = values.get("abort_reason", values.get("reason"))
    return None if details is None else str(details)


def replace_unserializable(tags: Mapping[str, Any]) -> dict[str, Any] | None:
    """Copy of ``tags`` with values JSON cannot store replaced by their repr; None if all can be stored."""
    replaced: dict[str, Any] = {}
    for key, value in tags.items():
        try:
            json.dumps(value)
        except (TypeError, ValueError):
            replaced[key] = repr(value)
    return {**tags, **replaced} if replaced else None
