import asyncio

from kodzu_thon.web.maintenance import Maintenance
from tests.unit.web.fake_repo import NOW, FakeRepository, seed_purge_scenario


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
    from tests.unit.web.helpers import set_now

    set_now(mocker, NOW)
    repo, cutoff = seeded()
    m = Maintenance()
    m.start_purge(repo, cutoff, True)
    await m.wait()
    assert m.job.started_at == NOW and m.job.finished_at == NOW
