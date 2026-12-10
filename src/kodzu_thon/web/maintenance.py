"""One background maintenance job at a time (media purge or VACUUM FULL), with its
progress held in memory: reload /storage to see it. Lost on restart, which is fine."""

import asyncio
import sys
import traceback
from dataclasses import dataclass
from datetime import datetime

from kodzu_thon.web import auth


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


class Maintenance:
    def __init__(self) -> None:
        self.job: Job | None = None  # the running job, else the last finished one
        self._task: asyncio.Task | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start_purge(self, repo, cutoff: datetime, keep_deleted: bool) -> bool:
        return self._start("purge", self._purge(repo, cutoff, keep_deleted))

    def start_vacuum(self, repo) -> bool:
        return self._start("vacuum", self._vacuum(repo))

    async def wait(self) -> None:
        if self._task is not None:
            await asyncio.gather(self._task, return_exceptions=True)

    async def stop(self) -> None:
        if self.running:
            self._task.cancel()
        await self.wait()

    def _start(self, kind: str, coro) -> bool:
        if self.running:
            coro.close()
            return False
        self.job = Job(kind=kind, status="running", started_at=auth.utcnow())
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
