"""Storage-layer errors shared by the sync and async SQLAlchemy backends."""

from __future__ import annotations

from typing import Any

from sqlalchemy.exc import IntegrityError


class DuplicateSessionNameError(IntegrityError):
    """Raised when a session is created with a name that already exists.

    Session names are unique for the lifetime of the database, including names of
    completed and aborted sessions. Subclasses SQLAlchemy's ``IntegrityError`` so hosts
    that already catch that keep working.
    """

    def __init__(self, session_name: str, cause: IntegrityError) -> None:
        super().__init__(cause.statement, cause.params, cause.orig or cause, hide_parameters=cause.hide_parameters)
        self.session_name = session_name
        self._cause = cause

    def __str__(self) -> str:
        return (
            f"A session named {self.session_name!r} already exists. Session names are unique and are not "
            "released when a session ends; use a distinct name per run, e.g. append a timestamp or run ID."
        )

    def __reduce__(self) -> tuple[Any, ...]:
        return (self.__class__, (self.session_name, self._cause))


def is_duplicate_session_name(exc: IntegrityError) -> bool:
    """Whether ``exc`` is a unique violation on ``session_name``, not some other constraint.

    Drivers expose no common structured field for this. SQLite and MySQL name the column
    or key in the message; PostgreSQL names the constraint and adds ``Key (session_name)=...``.
    """
    message = str(exc.orig).lower()
    return "session_name" in message and ("unique" in message or "duplicate" in message)
