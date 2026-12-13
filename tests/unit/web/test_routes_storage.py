import asyncio
import dataclasses

import pytest

from tests.unit.web.fake_repo import seed_purge_scenario
from tests.unit.web.helpers import csrf_from


async def token(client) -> str:
    return csrf_from((await client.get("/storage")).text)


async def post(client, path, **data):
    return await client.post(path, data={"csrf_token": await token(client), **data})


PURGE = {"hours": "24", "keep_deleted": "1", "confirm": "1"}


async def test_storage_requires_login(client):
    r = await client.get("/storage")
    assert r.status_code == 303 and r.headers["location"] == "/login"


async def test_storage_page_shows_size_form_defaults_and_nav_link(authed_client, fake_repo):
    seed_purge_scenario(fake_repo)
    r = await authed_client.get("/storage")
    assert r.status_code == 200
    assert 'href="/storage"' in r.text
    assert 'name="hours"' in r.text and 'value="24"' in r.text
    assert 'name="keep_deleted" value="1" checked' in r.text
    assert "6 files" in r.text


async def test_estimate_renders_result_and_keeps_form_values(authed_client, fake_repo):
    seed_purge_scenario(fake_repo)
    r = await post(authed_client, "/storage/estimate", hours="24", keep_deleted="1")
    assert r.status_code == 200 and "Would remove 2 files" in r.text
    assert sorted(fake_repo.blobs) == [1, 2, 3, 4, 5, 6]  # nothing deleted
    r = await post(authed_client, "/storage/estimate", hours="48")
    assert 'value="48"' in r.text and 'name="keep_deleted" value="1" checked' not in r.text


async def test_estimate_timeout_is_reported(authed_client, fake_repo):
    fake_repo.estimate_timeout = True
    r = await post(authed_client, "/storage/estimate", hours="24")
    assert "Estimate took too long" in r.text


async def test_purge_runs_and_reports(authed_client, fake_repo, app):
    seed_purge_scenario(fake_repo)
    r = await post(authed_client, "/storage/purge", **PURGE)
    assert r.status_code == 303 and r.headers["location"] == "/storage"
    await app.state.maintenance.wait()
    assert sorted(fake_repo.blobs) == [2, 3, 4, 5]
    page = await authed_client.get("/storage")
    assert "done" in page.text and "2 files" in page.text


async def test_purge_without_keep_deleted_removes_deleted_media(authed_client, fake_repo, app):
    seed_purge_scenario(fake_repo)
    r = await post(authed_client, "/storage/purge", hours="24", confirm="1")
    assert r.status_code == 303
    await app.state.maintenance.wait()
    assert sorted(fake_repo.blobs) == [3, 4, 5]


async def test_purge_needs_confirmation(authed_client, fake_repo, app):
    seed_purge_scenario(fake_repo)
    r = await post(authed_client, "/storage/purge", hours="24", keep_deleted="1")
    assert r.status_code == 422 and "Tick the confirmation box first." in r.text
    assert app.state.maintenance.job is None and len(fake_repo.blobs) == 6


async def test_purge_needs_csrf(authed_client, app):
    r = await authed_client.post("/storage/purge", data=PURGE)
    assert r.status_code == 403 and app.state.maintenance.job is None


@pytest.mark.parametrize("hours", ["", "0", "-5", "abc", "999999999"])
async def test_purge_rejects_bad_hours(authed_client, fake_repo, app, hours):
    seed_purge_scenario(fake_repo)
    r = await post(authed_client, "/storage/purge", **{**PURGE, "hours": hours})
    assert r.status_code == 422
    assert app.state.maintenance.job is None and len(fake_repo.blobs) == 6


async def test_read_only_role_disables_and_refuses(authed_client, fake_repo, app):
    fake_repo.rights = {"can_purge": False, "can_delete_messages": False, "can_vacuum": False}
    page = await authed_client.get("/storage")
    assert "is read-only" in page.text and "owner of the media table" in page.text
    assert page.text.count("disabled") >= 3
    assert (await post(authed_client, "/storage/purge", **PURGE)).status_code == 403
    assert (await post(authed_client, "/storage/vacuum", confirm="1")).status_code == 403
    assert app.state.maintenance.job is None


async def test_second_job_while_running_is_refused(authed_client, fake_repo, app):
    seed_purge_scenario(fake_repo)
    gate = asyncio.Event()
    real = fake_repo.purge_media_batch

    async def slow(*args, **kwargs):
        await gate.wait()
        return await real(*args, **kwargs)

    fake_repo.purge_media_batch = slow
    assert (await post(authed_client, "/storage/purge", **PURGE)).status_code == 303
    r = await post(authed_client, "/storage/purge", **PURGE)
    assert r.status_code == 409 and "Another maintenance job is running." in r.text
    assert "Running" in (await authed_client.get("/storage")).text
    gate.set()
    await app.state.maintenance.wait()


async def test_vacuum_runs(authed_client, fake_repo, app):
    r = await post(authed_client, "/storage/vacuum", confirm="1")
    assert r.status_code == 303
    await app.state.maintenance.wait()
    assert fake_repo.vacuumed == 1


async def test_vacuum_needs_confirmation(authed_client, fake_repo, app):
    r = await post(authed_client, "/storage/vacuum")
    assert r.status_code == 422 and fake_repo.vacuumed == 0


@pytest.mark.parametrize(
    "path,data",
    [
        ("/storage/purge", {"hours": "1", "confirm": "1"}),
        ("/storage/estimate", {"hours": "1"}),
        ("/storage/vacuum", {"confirm": "1"}),
    ],
)
async def test_anonymous_session_with_a_valid_csrf_token_is_refused(
    client, fake_repo, app, path, data
):
    seed_purge_scenario(fake_repo)
    token_ = csrf_from((await client.get("/login")).text)  # anonymous session + its token
    r = await client.post(path, data={"csrf_token": token_, **data})
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert app.state.maintenance.job is None and len(fake_repo.blobs) == 6


async def test_page_says_when_the_automatic_purge_runs(authed_client, app):
    assert "Runs automatically every night at 04:00" in (await authed_client.get("/storage")).text
    app.state.settings = dataclasses.replace(app.state.settings, auto_purge_at=None)
    assert "Automatic nightly purge is off" in (await authed_client.get("/storage")).text


async def test_storage_page_shows_whole_database_size_and_message_count(authed_client, fake_repo):
    seed_purge_scenario(fake_repo)  # 21 bytes of blobs (+1000 in the fake), 4 messages
    body = (await authed_client.get("/storage")).text
    assert "Whole database: 1021 B on disk, about 4 messages." in body
    assert "private chat messages older than 24 hours" in body
