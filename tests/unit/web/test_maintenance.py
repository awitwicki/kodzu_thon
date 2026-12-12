import asyncio
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from kodzu_thon.web.maintenance import (
    AUTO_PURGE_HOURS,
    Maintenance,
    next_run,
    nightly_purge_loop,
    run_scheduled_purge,
)
from tests.unit.web.fake_repo import NOW, FakeRepository, seed_purge_scenario
from tests.unit.web.helpers import set_now


def seeded():
    repo = FakeRepository()
    return repo, seed_purge_scenario(repo)


async def test_purge_job_runs_batches_to_completion():
    repo, cutoff = seeded()
    m = Maintenance()
    assert m.job is None and not m.running
    assert m.start_purge(repo, cutoff, True) is True
    await m.wait()
    job = m.job
    assert job.kind == "purge" and job.status == "done"
    assert (job.blobs, job.bytes, job.messages) == (2, 7, 1)
    assert job.finished_at is not None and not m.running


async def test_second_job_is_refused_while_one_runs():
    repo, cutoff = seeded()
    gate = asyncio.Event()
    real = repo.purge_media_batch

    async def slow(*args, **kwargs):
        await gate.wait()
        return await real(*args, **kwargs)

    repo.purge_media_batch = slow
    m = Maintenance()
    assert m.start_purge(repo, cutoff, True) is True
    assert m.running and m.job.status == "running"
    assert m.start_purge(repo, cutoff, True) is False
    assert m.start_vacuum(repo) is False
    gate.set()
    await m.wait()
    assert m.start_vacuum(repo) is True
    await m.wait()


async def test_failed_batch_marks_the_job_failed_and_frees_the_slot():
    repo, cutoff = seeded()

    async def boom(*args, **kwargs):
        raise RuntimeError("boom")

    repo.purge_media_batch = boom
    m = Maintenance()
    m.start_purge(repo, cutoff, True)
    await m.wait()
    assert m.job.status == "failed" and m.job.error == "boom"
    assert not m.running


async def test_vacuum_job_calls_vacuum_blobs():
    repo = FakeRepository()
    m = Maintenance()
    assert m.start_vacuum(repo) is True
    await m.wait()
    assert repo.vacuumed == 1 and m.job.kind == "vacuum" and m.job.status == "done"


async def test_stop_cancels_a_running_job():
    repo, cutoff = seeded()
    gate = asyncio.Event()

    async def hang(*args, **kwargs):
        await gate.wait()

    repo.purge_media_batch = hang
    m = Maintenance()
    m.start_purge(repo, cutoff, True)
    await asyncio.sleep(0)
    await m.stop()
    assert m.job.status == "failed" and m.job.error == "cancelled" and not m.running


async def test_job_records_start_time_from_the_web_clock(mocker):
    set_now(mocker, NOW)
    repo, cutoff = seeded()
    m = Maintenance()
    m.start_purge(repo, cutoff, True)
    await m.wait()
    assert m.job.started_at == NOW and m.job.finished_at == NOW


# ---- nightly schedule -------------------------------------------------------

WARSAW = ZoneInfo("Europe/Warsaw")


def test_next_run_is_today_if_still_ahead_else_tomorrow():
    at = time(4, 0)
    before = datetime(2026, 12, 12, 1, 0, tzinfo=UTC)  # 02:00 in Warsaw
    assert next_run(before, at, WARSAW) == datetime(2026, 12, 12, 3, 0, tzinfo=UTC)
    after = datetime(2026, 12, 12, 3, 0, tzinfo=UTC)  # exactly 04:00: already due, so tomorrow
    assert next_run(after, at, WARSAW) == datetime(2026, 12, 13, 3, 0, tzinfo=UTC)


def test_next_run_follows_local_time_across_dst():
    summer = datetime(2026, 7, 1, 12, 0, tzinfo=UTC)
    assert next_run(summer, time(4, 0), WARSAW) == datetime(2026, 7, 2, 2, 0, tzinfo=UTC)


async def test_scheduled_purge_uses_defaults_and_keeps_deleted_media(mocker):
    set_now(mocker, NOW)
    repo, _ = seeded()
    m = Maintenance()
    assert AUTO_PURGE_HOURS == 24
    assert await run_scheduled_purge(m, repo) is True
    await m.wait()
    assert sorted(repo.blobs) == [2, 3, 4, 5]  # deleted message's media (2) survives
    assert m.job.status == "done" and m.job.scheduled is True
    call = next(kw for name, kw in repo.calls if name == "purge_media_batch")
    assert call["cutoff"] == NOW - timedelta(hours=24) and call["keep_deleted"] is True


async def test_scheduled_purge_skips_without_rights_or_while_busy(mocker):
    set_now(mocker, NOW)
    repo, cutoff = seeded()
    repo.rights = {"can_purge": False, "can_vacuum": False}
    m = Maintenance()
    assert await run_scheduled_purge(m, repo) is False
    assert m.job is None and len(repo.blobs) == 6

    repo.rights = {"can_purge": True, "can_vacuum": True}
    gate = asyncio.Event()

    async def hang(*args, **kwargs):
        await gate.wait()
        return {"last_id": None, "blobs": 0, "bytes": 0, "messages": 0}

    repo.purge_media_batch = hang
    m.start_purge(repo, cutoff, True)  # a manual job is running
    assert await run_scheduled_purge(m, repo) is False
    assert m.job.scheduled is False
    gate.set()
    await m.wait()


async def test_nightly_loop_sleeps_until_the_hour_and_survives_errors(mocker):
    clock = {"now": datetime(2026, 12, 12, 1, 0, tzinfo=UTC)}  # 02:00 Warsaw, 2h to go
    mocker.patch("kodzu_thon.web.auth.utcnow", side_effect=lambda: clock["now"])
    repo, _ = seeded()
    m = Maintenance()
    slept: list[float] = []
    runs = {"n": 0}

    async def sleep(seconds):
        slept.append(seconds)
        clock["now"] += timedelta(seconds=seconds)

    real_rights = repo.maintenance_rights

    async def rights():
        runs["n"] += 1
        if runs["n"] == 1:
            raise RuntimeError("db down")  # first night fails; the loop must go on
        if runs["n"] == 3:
            raise asyncio.CancelledError  # stop the test
        return await real_rights()

    repo.maintenance_rights = rights
    with pytest.raises(asyncio.CancelledError):
        await nightly_purge_loop(m, repo, time(4, 0), WARSAW, sleep=sleep)
    await m.wait()
    assert slept[:2] == [3600, 3600]  # in chunks of at most an hour, up to 04:00
    assert sum(slept) == 2 * 3600 + 2 * 24 * 3600  # then two more whole days
    assert sorted(repo.blobs) == [2, 4, 5]  # second night purged (3 is old by then too)
