import asyncio
from datetime import timedelta

from kodzu_thon.web import routes
from kodzu_thon.web.members_cache import TTL, SharedMembersCache
from tests.unit.web.fake_repo import NOW, FakeRepository
from tests.unit.web.helpers import set_now

ROW = {"user_id": 7, "chat_id": -1, "first_name": "A", "last_name": None, "username": None}


class SlowRepo(FakeRepository):
    """shared_members blocks until `gate` is set, like the real query on a cold disk."""

    def __init__(self) -> None:
        super().__init__()
        self.gate = asyncio.Event()
        self.runs = 0
        self.fail = False

    async def shared_members(self) -> list[dict]:
        self.runs += 1
        await self.gate.wait()
        if self.fail:
            raise RuntimeError("canceling statement due to statement timeout")
        return [dict(ROW)]


async def test_first_get_returns_none_while_computing_then_the_rows():
    repo, cache = SlowRepo(), SharedMembersCache()
    assert await cache.get(repo, wait=0.01) is None and cache.refreshing
    assert await cache.get(repo) is None and repo.runs == 1  # no second query meanwhile
    repo.gate.set()
    assert await cache.get(repo, wait=1) == [ROW]
    assert cache.loaded_at is not None and not cache.refreshing


async def test_fresh_rows_are_served_without_asking_the_database_again():
    repo, cache = SlowRepo(), SharedMembersCache()
    repo.gate.set()
    await cache.get(repo, wait=1)
    assert await cache.get(repo) == [ROW] and repo.runs == 1


async def test_stale_rows_are_served_at_once_and_refreshed_behind(mocker):
    set_now(mocker, NOW)
    repo, cache = SlowRepo(), SharedMembersCache()
    repo.gate.set()
    await cache.get(repo, wait=1)
    repo.gate.clear()
    set_now(mocker, NOW + TTL + timedelta(minutes=1))
    assert await cache.get(repo, wait=5) == [ROW]  # did not wait for the refresh
    await asyncio.sleep(0)
    assert cache.refreshing and repo.runs == 2
    repo.gate.set()
    await asyncio.wait_for(cache._task, 1)  # let the refresh finish (stop() would cancel it)
    assert cache.loaded_at == NOW + TTL + timedelta(minutes=1)


async def test_failure_is_remembered_and_the_next_get_retries(capsys):
    repo, cache = SlowRepo(), SharedMembersCache()
    repo.fail = True
    repo.gate.set()
    assert await cache.get(repo, wait=1) is None
    assert "statement timeout" in cache.error and "statement timeout" in capsys.readouterr().err
    repo.fail = False
    assert await cache.get(repo, wait=1) == [ROW] and cache.error is None


async def test_stop_cancels_a_running_computation():
    repo, cache = SlowRepo(), SharedMembersCache()
    cache.refresh(repo)
    await asyncio.sleep(0)
    await cache.stop()
    assert not cache.refreshing and cache.rows is None


async def test_graph_page_says_it_is_computing_instead_of_timing_out(
    authed_client, app, fake_repo, mocker
):
    repo = SlowRepo()
    fake_repo.shared_members = repo.shared_members  # the logged-in session lives in fake_repo
    mocker.patch.object(routes.graph, "FIRST_LOAD_WAIT", 0.01)
    r = await authed_client.get("/graph")
    assert r.status_code == 200 and "being computed in the background" in r.text
    repo.fail = True
    repo.gate.set()
    await app.state.shared_members.stop()
    r = await authed_client.get("/graph")  # reports the failure and starts another attempt
    assert "could not be computed" in r.text
    await app.state.shared_members.stop()
