"""How run() records failures, and how reused session names are reported (sync and async)."""

from __future__ import annotations

import asyncio
import pickle
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from sqlalchemy.exc import IntegrityError

from agent_control_plane import DuplicateSessionNameError
from agent_control_plane.async_facade import AsyncControlPlaneFacade
from agent_control_plane.storage.sqlalchemy_async import AsyncSqlAlchemyEventRepo
from agent_control_plane.storage.sqlalchemy_sync import SyncSqlAlchemyEventRepo
from agent_control_plane.sync import ControlPlaneFacade
from agent_control_plane.types.enums import AbortReason, EventKind, SessionStatus
from agent_control_plane.types.frames import EventFrame
from agent_control_plane.types.preconditions import Precondition
from agent_control_plane.types.sessions import SessionState


@pytest.fixture
def cp(tmp_path: Path) -> Iterator[ControlPlaneFacade]:
    facade = ControlPlaneFacade.from_database_url(f"sqlite:///{tmp_path}/sync.db")
    facade.setup()
    yield facade
    facade.close()


@pytest.fixture
async def acp(tmp_path: Path) -> AsyncIterator[AsyncControlPlaneFacade]:
    facade = AsyncControlPlaneFacade.from_database_url(f"sqlite+aiosqlite:///{tmp_path}/async.db")
    yield facade
    await facade.close()


def _assert_failed_run(session: SessionState | None, events: list[EventFrame], error: BaseException) -> None:
    assert session is not None
    assert session.status == SessionStatus.ABORTED
    assert session.abort_reason == AbortReason.SYSTEM_ERROR
    assert session.abort_details == repr(error)
    assert [e.kind for e in events] == [EventKind.SESSION_ABORTED]
    assert events[0].payload == {"abort_reason": repr(error), "tenant": "acme"}
    assert events[0].state_bearing is True


def _assert_killed_run(session: SessionState | None, events: list[EventFrame]) -> None:
    assert session is not None
    assert session.status == SessionStatus.ABORTED
    assert session.abort_reason == AbortReason.KILL_SWITCH
    assert session.abort_details == "operator stop"
    assert events[-1].kind == EventKind.SESSION_ABORTED
    assert events[-1].payload == {"abort_reason": "RuntimeError('stopped')", "tenant": "acme"}


def test_sync_failed_run_is_aborted(cp: ControlPlaneFacade) -> None:
    error = RuntimeError("boom")
    with pytest.raises(RuntimeError) as caught, cp.run("fails") as run:
        run.tag(tenant="acme")
        raise error
    assert caught.value is error
    _assert_failed_run(cp.sessions.get_session(run.session_id), cp.sessions.replay(run.session_id), error)


async def test_async_failed_run_is_aborted(acp: AsyncControlPlaneFacade) -> None:
    error = RuntimeError("boom")
    with pytest.raises(RuntimeError) as caught:
        async with acp.run("fails") as run:
            run.tag(tenant="acme")
            raise error
    assert caught.value is error
    _assert_failed_run(await acp.sessions.get_session(run.session_id), await acp.sessions.replay(run.session_id), error)


def test_sync_precondition_failure_is_aborted(cp: ControlPlaneFacade, tmp_path: Path) -> None:
    missing = Precondition(resource_id=str(tmp_path / "missing"), provider_id="file_sha256", expected_state="x")
    with pytest.raises(RuntimeError, match="precondition_failed"), cp.run("precondition", preconditions=[missing]):
        pytest.fail("body must not run")
    (session,) = cp.observer.list_sessions()
    assert session.status == SessionStatus.ABORTED
    assert session.abort_reason == AbortReason.SYSTEM_ERROR
    assert session.abort_details == "RuntimeError('precondition_failed')"
    kinds = [e.kind for e in cp.sessions.replay(session.id)]
    assert kinds == [EventKind.PRECONDITION_FAILED, EventKind.SESSION_ABORTED]


def test_sync_killed_run_keeps_kill_reason(cp: ControlPlaneFacade) -> None:
    with pytest.raises(RuntimeError, match="stopped"), cp.run("killed") as run:
        run.tag(tenant="acme")
        cp.sessions.kill_session(run.session_id, reason="operator stop")
        raise RuntimeError("stopped")
    _assert_killed_run(cp.sessions.get_session(run.session_id), cp.sessions.replay(run.session_id))


async def test_async_killed_run_keeps_kill_reason(acp: AsyncControlPlaneFacade) -> None:
    with pytest.raises(RuntimeError, match="stopped"):
        async with acp.run("killed") as run:
            run.tag(tenant="acme")
            await acp.sessions.kill_session(run.session_id, reason="operator stop")
            raise RuntimeError("stopped")
    _assert_killed_run(await acp.sessions.get_session(run.session_id), await acp.sessions.replay(run.session_id))


def test_sync_abort_status_rolls_back_with_event(cp: ControlPlaneFacade) -> None:
    """If the event cannot be written, the status change must not be committed either."""
    with (
        patch.object(SyncSqlAlchemyEventRepo, "append", side_effect=OSError("disk full")),
        pytest.raises(OSError, match="disk full"),
        cp.run("atomic") as run,
    ):
        raise RuntimeError("boom")
    session = cp.sessions.get_session(run.session_id)
    assert session is not None
    assert session.status == SessionStatus.ACTIVE


async def test_async_abort_status_rolls_back_with_event(acp: AsyncControlPlaneFacade) -> None:
    with (
        patch.object(AsyncSqlAlchemyEventRepo, "append", side_effect=OSError("disk full")),
        pytest.raises(OSError, match="disk full"),
    ):
        async with acp.run("atomic") as run:
            raise RuntimeError("boom")
    session = await acp.sessions.get_session(run.session_id)
    assert session is not None
    assert session.status == SessionStatus.ACTIVE


def _assert_duplicate(error: DuplicateSessionNameError) -> None:
    assert error.session_name == "nightly-job"
    assert "'nightly-job' already exists" in str(error)
    assert isinstance(error, IntegrityError)
    assert isinstance(error.__cause__, IntegrityError)
    assert str(pickle.loads(pickle.dumps(error))) == str(error)


def test_sync_reused_run_name_raises_clear_error(cp: ControlPlaneFacade) -> None:
    with cp.run("nightly-job"):
        pass
    with pytest.raises(DuplicateSessionNameError) as caught, cp.run("nightly-job"):
        pytest.fail("body must not run")
    _assert_duplicate(caught.value)
    assert len(cp.observer.list_sessions()) == 1


async def test_async_reused_run_name_raises_clear_error(acp: AsyncControlPlaneFacade) -> None:
    async with acp.run("nightly-job"):
        pass
    with pytest.raises(DuplicateSessionNameError) as caught:
        async with acp.run("nightly-job"):
            pytest.fail("body must not run")
    _assert_duplicate(caught.value)
    assert len(await acp.observer.list_sessions()) == 1


def test_other_integrity_errors_are_not_relabelled(cp: ControlPlaneFacade) -> None:
    with cp._cp.session_scope() as db, pytest.raises(IntegrityError) as caught:
        cp._cp.uow_factory(db).session_repo.create_session(session_name=None)
    assert not isinstance(caught.value, DuplicateSessionNameError)


INTERRUPTS = [KeyboardInterrupt(), SystemExit(1), GeneratorExit()]


@pytest.mark.parametrize("error", INTERRUPTS, ids=repr)
def test_sync_interrupted_run_is_aborted(cp: ControlPlaneFacade, error: BaseException) -> None:
    with pytest.raises(type(error)) as caught, cp.run("interrupted") as run:
        run.tag(tenant="acme")
        raise error
    assert caught.value is error
    _assert_failed_run(cp.sessions.get_session(run.session_id), cp.sessions.replay(run.session_id), error)


async def test_async_timed_out_run_is_aborted(acp: AsyncControlPlaneFacade) -> None:
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.05), acp.run("timeout") as run:
            await asyncio.sleep(10)
    session = await acp.sessions.get_session(run.session_id)
    assert session is not None
    assert session.status == SessionStatus.ABORTED
    assert "CancelledError" in (session.abort_details or "")


async def test_async_repeated_cancellation_still_aborts(acp: AsyncControlPlaneFacade) -> None:
    session_ids = []
    entered = asyncio.Event()

    async def work() -> None:
        async with acp.run("cancelled-twice") as run:
            session_ids.append(run.session_id)
            entered.set()
            await asyncio.sleep(10)

    task = asyncio.create_task(work())
    await entered.wait()
    task.cancel()
    await asyncio.sleep(0)  # let the abort write start before cancelling again
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    async with asyncio.timeout(5):
        while True:
            session = await acp.sessions.get_session(session_ids[0])
            assert session is not None
            if session.status == SessionStatus.ABORTED:
                break
            await asyncio.sleep(0.01)


async def test_async_closed_generator_run_is_aborted(acp: AsyncControlPlaneFacade) -> None:
    session_ids = []

    async def stream() -> AsyncIterator[int]:
        async with acp.run("stream") as run:
            session_ids.append(run.session_id)
            yield 1

    generator: Any = stream()
    await anext(generator)
    await generator.aclose()
    session = await acp.sessions.get_session(session_ids[0])
    assert session is not None
    assert session.status == SessionStatus.ABORTED


def test_sync_interrupt_survives_failed_abort_write(cp: ControlPlaneFacade) -> None:
    with (
        patch.object(SyncSqlAlchemyEventRepo, "append", side_effect=OSError("disk full")),
        pytest.raises(KeyboardInterrupt),
        cp.run("interrupted"),
    ):
        raise KeyboardInterrupt


async def test_async_cancel_after_commit_keeps_completed(acp: AsyncControlPlaneFacade) -> None:
    """A cancellation that lands after the successful close committed must not rewrite it."""
    close = acp.sessions.close_session

    async def close_then_cancel(*args: Any, **kwargs: Any) -> None:
        await close(*args, **kwargs)
        raise asyncio.CancelledError

    with patch.object(acp.sessions, "close_session", close_then_cancel), pytest.raises(asyncio.CancelledError):
        async with acp.run("late-cancel") as run:
            pass
    session = await acp.sessions.get_session(run.session_id)
    assert session is not None
    assert session.status == SessionStatus.COMPLETED
    assert [e.kind for e in await acp.sessions.replay(run.session_id)] == [EventKind.EXECUTION_COMPLETED]


def _assert_still_killed(session: SessionState | None) -> None:
    assert session is not None
    assert session.status == SessionStatus.ABORTED
    assert session.abort_reason == AbortReason.KILL_SWITCH
    assert session.abort_details == "operator stop"


def test_sync_killed_run_that_exits_normally_stays_aborted(cp: ControlPlaneFacade) -> None:
    with cp.run("killed") as run:
        cp.sessions.kill_session(run.session_id, reason="operator stop")
    _assert_still_killed(cp.sessions.get_session(run.session_id))
    _assert_still_killed(cp._cp.complete_session(run.session_id).session)


async def test_async_killed_run_that_exits_normally_stays_aborted(acp: AsyncControlPlaneFacade) -> None:
    async with acp.run("killed") as run:
        await acp.sessions.kill_session(run.session_id, reason="operator stop")
    _assert_still_killed(await acp.sessions.get_session(run.session_id))


CLOSE_PAYLOADS = [
    ({"abort_reason": "bad input"}, "bad input"),
    ({"reason": "bad input"}, "bad input"),
    (None, None),
]


@pytest.mark.parametrize(("payload", "details"), CLOSE_PAYLOADS)
def test_sync_close_with_aborted_event_is_aborted(
    cp: ControlPlaneFacade, payload: dict[str, Any] | None, details: str | None
) -> None:
    sid = cp.sessions.open_session("direct")
    result = cp.sessions.close_session(sid, final_event_kind=EventKind.SESSION_ABORTED, payload=payload)
    assert result.events_appended == 1
    assert result.session.status == SessionStatus.ABORTED
    assert result.session.abort_reason == AbortReason.SYSTEM_ERROR
    assert result.session.abort_details == details
    assert cp.sessions.get_session(sid) == result.session


@pytest.mark.parametrize(("payload", "details"), CLOSE_PAYLOADS)
async def test_async_close_with_aborted_event_is_aborted(
    acp: AsyncControlPlaneFacade, payload: dict[str, Any] | None, details: str | None
) -> None:
    sid = await acp.sessions.open_session("direct")
    result = await acp.sessions.close_session(sid, final_event_kind=EventKind.SESSION_ABORTED, payload=payload)
    assert result.events_appended == 1
    assert result.session.status == SessionStatus.ABORTED
    assert result.session.abort_reason == AbortReason.SYSTEM_ERROR
    assert result.session.abort_details == details


def _assert_unstorable_tag(session: SessionState | None, events: list[EventFrame], error: Exception) -> None:
    assert session is not None
    assert session.status == SessionStatus.ABORTED
    assert session.abort_details == repr(error)
    assert events[-1].payload == {"abort_reason": repr(error), "good": 1, "bad": "{1}"}


def test_sync_unstorable_tag_does_not_hide_the_error(cp: ControlPlaneFacade) -> None:
    error = ValueError("real error")
    with pytest.raises(ValueError) as caught, cp.run("bad-tag") as run:
        run.tag(good=1, bad={1})
        raise error
    assert caught.value is error
    _assert_unstorable_tag(cp.sessions.get_session(run.session_id), cp.sessions.replay(run.session_id), error)


async def test_async_unstorable_tag_does_not_hide_the_error(acp: AsyncControlPlaneFacade) -> None:
    error = ValueError("real error")
    with pytest.raises(ValueError) as caught:
        async with acp.run("bad-tag") as run:
            run.tag(good=1, bad={1})
            raise error
    assert caught.value is error
    _assert_unstorable_tag(
        await acp.sessions.get_session(run.session_id), await acp.sessions.replay(run.session_id), error
    )


def test_sync_close_retry_with_same_command_id_is_idempotent(cp: ControlPlaneFacade) -> None:
    sid = cp.sessions.open_session("retry")
    for _ in range(2):
        cp.sessions.close_session(sid, final_event_kind=EventKind.EXECUTION_COMPLETED, command_id="close-1")
    assert len(cp.sessions.replay(sid)) == 1


async def test_async_close_retry_with_same_command_id_is_idempotent(acp: AsyncControlPlaneFacade) -> None:
    sid = await acp.sessions.open_session("retry")
    for _ in range(2):
        await acp.sessions.close_session(sid, final_event_kind=EventKind.EXECUTION_COMPLETED, command_id="close-1")
    assert len(await acp.sessions.replay(sid)) == 1


async def test_async_abort_retry_with_same_command_id_is_idempotent(acp: AsyncControlPlaneFacade) -> None:
    sid = await acp.sessions.open_session("retry")
    await acp.sessions.abort_session(sid, reason="first", command_id="abort-1")
    retried = await acp.sessions.abort_session(sid, reason="second", command_id="abort-1")
    assert retried.session.abort_details == "first"
