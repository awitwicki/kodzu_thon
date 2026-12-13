"""The /graph page's data, computed in the background and kept in memory.

Finding who wrote in which chat walks an index over all of `messages`; on a large archive
with a cold cache that takes longer than a page request may (the pool's statement timeout).
So the query runs without a timeout in its own task, the page shows the last result, and a
result older than TTL is refreshed behind the reader's back. Lost on restart, which is fine:
the web lifespan warms it up again."""

import asyncio
import sys
import traceback
from datetime import datetime, timedelta

from kodzu_thon.web import auth

TTL = timedelta(hours=6)


class SharedMembersCache:
    def __init__(self) -> None:
        self.rows: list[dict] | None = None  # None until the first computation finishes
        self.loaded_at: datetime | None = None
        self.error: str | None = None  # why the latest computation failed, if it did
        self._task: asyncio.Task | None = None

    @property
    def refreshing(self) -> bool:
        return self._task is not None and not self._task.done()

    def refresh(self, repo) -> None:
        """Start a computation unless one is already running."""
        if not self.refreshing:
            self._task = asyncio.create_task(self._load(repo), name="shared-members")

    async def get(self, repo, *, wait: float = 0.0) -> list[dict] | None:
        """The latest rows, or None while the first computation is still running (after
        giving it `wait` seconds). Stale rows are returned at once and refreshed behind."""
        stale = self.loaded_at is None or auth.utcnow() - self.loaded_at >= TTL
        if stale:
            self.refresh(repo)
        if self.rows is None and self.refreshing and wait > 0:
            await asyncio.wait({self._task}, timeout=wait)
        return self.rows

    async def stop(self) -> None:
        if self.refreshing:
            self._task.cancel()
        if self._task is not None:
            await asyncio.gather(self._task, return_exceptions=True)

    async def _load(self, repo) -> None:
        started = auth.utcnow()
        try:
            rows = await repo.shared_members()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            traceback.print_exception(e, file=sys.stderr)
            self.error = str(e) or type(e).__name__
            return
        self.rows, self.loaded_at, self.error = rows, auth.utcnow(), None
        seconds = (self.loaded_at - started).total_seconds()
        print(f"web graph: shared members computed in {seconds:.0f}s", file=sys.stderr, flush=True)
