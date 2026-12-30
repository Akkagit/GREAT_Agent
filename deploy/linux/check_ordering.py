"""Local lab regression for cursor order, rolled back gaps, leases and transaction timeouts."""

import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from uuid import uuid4

from great_agent.cli import build_app
from great_agent.config import AppSettings
from great_agent.db.monitor_repository import (
    CursorResetRequired,
    MonitorRepository,
    append_monitor_event,
)
from great_agent.pg.runtime import failure, lock
from great_agent.research.errors import ResearchError
from great_agent.research.repository import ResearchRepository
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError


def main(settings):
    if (
        not __debug__
        or settings.profile != "cloud"
        or settings.database.site != "lab"
        or not settings.database.database.startswith("great_lab_")
    ):
        raise RuntimeError("disposable lab clone required")
    build_app(settings)
    ctx = settings.store
    repo = MonitorRepository(ctx.sessions)
    with ctx.engine.connect() as conn:
        task, experiment = conn.execute(
            text("SELECT id,experiment_id FROM daily_tasks ORDER BY id LIMIT 1")
        ).one()
    before = repo.snapshot(experiment)["cursor"]
    held, release, waiting = Event(), Event(), Event()

    def writer(first):
        with ctx.sessions.begin() as session:
            if not first:
                waiting.set()
            lock(session)
            row = append_monitor_event(
                session, task, "lab_check", {"position": 1 if first else 2}
            )
            if first:
                held.set()
                assert release.wait(1.7)
            return row.id

    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(writer, True)
        assert held.wait(5)
        second = pool.submit(writer, False)
        try:
            assert waiting.wait(1)
            assert repo.events(experiment, before) == []
            assert not second.done()
        finally:
            release.set()
        assert first.result() < second.result()
    events = repo.events(experiment, before)
    assert [e["data"]["position"] for e in events] == [1, 2]
    assert repo.events(experiment, events[0]["event_id"]) == [events[1]]
    cursor = events[-1]["event_id"]
    with ctx.sessions() as session:
        lock(session)
        gap = append_monitor_event(session, task, "lab_gap", {}).id
        session.rollback()
    with ctx.sessions.begin() as session:
        lock(session)
        assert append_monitor_event(session, task, "lab_after_gap", {}).id > gap
    rows = repo.events(experiment, cursor)
    assert [e["type"] for e in rows] == ["lab.after.gap"]
    repo.rotate_epoch()
    try:
        repo.events(experiment, cursor)
    except CursorResetRequired:
        pass
    else:
        raise AssertionError("stale monitor epoch accepted")
    print(
        "independent writers, committed order, rollback gap, cursor resume and reset passed"
    )
    with ctx.sessions.begin() as writer:
        lock(writer)
        try:
            with ctx.sessions.begin() as contender:
                contender.execute(text("SET LOCAL lock_timeout='70ms'"))
                lock(contender)
        except DBAPIError as exc:
            assert failure(exc) == "busy"
        else:
            raise AssertionError("writer failed to contend")
    try:
        with ctx.sessions.begin() as session:
            session.execute(text("SET LOCAL statement_timeout='80ms'"))
            session.execute(text("SELECT pg_sleep(0.5)"))
    except DBAPIError as exc:
        assert failure(exc) == "timeout"
    else:
        raise AssertionError("timeout missing")
    try:
        ResearchRepository(ctx.sessions).claim_next(uuid4())
    except ResearchError as exc:
        assert exc.code == "research_paused"
    else:
        raise AssertionError("research owner admitted")
    print("lock wait, statement timeout and paused research claim passed")
    ctx.engine.dispose()


if __name__ == "__main__":
    main(AppSettings.load(Path(sys.argv[1]), {}))
