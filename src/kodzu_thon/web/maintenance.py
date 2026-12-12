"""One background maintenance job at a time (media purge or VACUUM FULL), with its
progress held in memory: reload /storage to see it. Lost on restart, which is fine."""

import asyncio
import sys
import traceback
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from kodzu_thon.web import auth

AUTO_PURGE_HOURS = 24  # the nightly purge uses the page's defaults: this age, deleted media kept
_MAX_SLEEP = 3600.0  # re-read the clock at least hourly, so a clock change cannot skew a night


@dataclass
class Job:
    kind: str  # "purge" | "vacuum"
    status: str  # "running" | "done" | "failed"
    started_at: datetime
    finished_at: datetime | None = None
    blobs: int = 0
    bytes: int = 0
    messages: int = 0
    error: str | None = None
    scheduled: bool = False  # started by the nightly schedule, not from the page


class Maintenance:
    def __init__(self) -> None:
        self.job: Job | None = None  # the running job, else the last finished one
        self._task: asyncio.Task | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start_purge(
        self, repo, cutoff: datetime, keep_deleted: bool, *, scheduled: bool = False
    ) -> bool:
        return self._start("purge", self._purge(repo, cutoff, keep_deleted), scheduled=scheduled)

    def start_vacuum(self, repo) -> bool:
        return self._start("vacuum", self._vacuum(repo))

    async def wait(self) -> None:
        if self._task is not None:
            await asyncio.gather(self._task, return_exceptions=True)

    async def stop(self) -> None:
        if self.running:
            self._task.cancel()
        await self.wait()

    def _start(self, kind: str, coro, *, scheduled: bool = False) -> bool:
        if self.running:
            coro.close()
            return False
        self.job = Job(
            kind=kind, status="running", started_at=auth.utcnow(), scheduled=scheduled
        )
        self._task = asyncio.create_task(self._run(self.job, coro), name=f"maintenance-{kind}")
        return True

    async def _run(self, job: Job, coro) -> None:
        try:
            await coro
            job.status = "done"
        except asyncio.CancelledError:
            job.status, job.error = "failed", "cancelled"
            raise
        except Exception as e:
            traceback.print_exception(e, file=sys.stderr)
            job.status, job.error = "failed", str(e)
        finally:
            job.finished_at = auth.utcnow()

    async def _purge(self, repo, cutoff: datetime, keep_deleted: bool) -> None:
        job = self.job
        last_id = 0
        while True:
            out = await repo.purge_media_batch(cutoff, keep_deleted, after_id=last_id)
            if out["last_id"] is None:
                return
            last_id = out["last_id"]
            job.blobs += out["blobs"]
            job.bytes += out["bytes"]
            job.messages += out["messages"]
            await asyncio.sleep(0)

    async def _vacuum(self, repo) -> None:
        await repo.vacuum_blobs()


def _log(message: str) -> None:
    print(f"web maintenance: {message}", file=sys.stderr, flush=True)


def next_run(now: datetime, at: time, tz: ZoneInfo) -> datetime:
    """The next moment after `now` when the local clock in `tz` reads `at`."""
    local = now.astimezone(tz)
    candidate = local.replace(hour=at.hour, minute=at.minute, second=0, microsecond=0)
    if candidate <= local:
        candidate = (candidate + timedelta(days=1)).replace(hour=at.hour, minute=at.minute)
    return candidate.astimezone(now.tzinfo)


async def run_scheduled_purge(maintenance: Maintenance, repo) -> bool:
    """Start the nightly purge with the page's defaults. False = skipped (and logged)."""
    if not (await repo.maintenance_rights())["can_purge"]:
        _log("nightly purge skipped: the web database role cannot delete media")
        return False
    cutoff = auth.utcnow() - timedelta(hours=AUTO_PURGE_HOURS)
    if not maintenance.start_purge(repo, cutoff, True, scheduled=True):
        _log("nightly purge skipped: another maintenance job is running")
        return False
    _log(f"nightly purge started (media older than {AUTO_PURGE_HOURS}h, deleted kept)")
    return True


async def nightly_purge_loop(
    maintenance: Maintenance, repo, at: time, tz: ZoneInfo, *, sleep=asyncio.sleep
) -> None:
    while True:
        target = next_run(auth.utcnow(), at, tz)
        while (remaining := (target - auth.utcnow()).total_seconds()) > 0:
            await sleep(min(remaining, _MAX_SLEEP))
        try:
            await run_scheduled_purge(maintenance, repo)
        except Exception as e:  # database down tonight: try again tomorrow
            _log(f"nightly purge failed to start: {e}")
