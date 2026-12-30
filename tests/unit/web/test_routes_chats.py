from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from kodzu_thon.web.repository import MessageFilters
from tests.unit.web.fake_repo import NOW
from tests.unit.web.helpers import csrf_from

WARSAW = ZoneInfo("Europe/Warsaw")


def seed(fake_repo):
    fake_repo.add_chat(
        id=-100, title="Group <One>", type="supergroup", username="grp", photo_blob_id=42
    )
    fake_repo.add_chat(
        id=-200, title="Old chat", type="group", last_message_at=NOW - timedelta(days=1)
    )
    fake_repo.add_chat(id=-300, title="Empty", type="channel", last_message_at=None)
    fake_repo.add_user(id=7, first_name="Ann", last_name="Lee", username="ann", photo_blob_id=43)
    return fake_repo


async def test_requires_login(client):
    for path in ("/", "/chats/-100"):
        r = await client.get(path)
        assert r.status_code == 303 and r.headers["location"] == "/login"


async def test_chat_list(authed_client, fake_repo):
    seed(fake_repo)
    r = await authed_client.get("/")
    assert r.status_code == 200
    body = r.text
    assert "Group &lt;One&gt;" in body and "<script" not in body
    assert body.index("Group &lt;One&gt;") < body.index("Old chat") < body.index("Empty")
    assert 'href="/chats/-100"' in body and "/media/42" in body and "@grp" in body
    assert "no messages yet" in body
    assert 'name="csrf_token"' in body  # logout form in the layout


async def test_unknown_chat_is_404(authed_client, fake_repo):
    seed(fake_repo)
    assert (await authed_client.get("/chats/-999")).status_code == 404


async def test_timeline_renders_messages(authed_client, fake_repo):
    seed(fake_repo)
    fake_repo.add_message(
        chat_id=-100, id=1, text="hello <script>alert(1)</script> https://example.com/x"
    )
    fake_repo.add_message(
        chat_id=-100,
        id=2,
        text="gone",
        deleted_at=NOW,
        edit_count=2,
        is_outgoing=True,
        sender_user_id=None,
        sender_first_name=None,
        sender_last_name=None,
        sender_username=None,
    )
    fake_repo.add_message(
        chat_id=-100,
        id=3,
        text="re",
        reply_to_msg_id=1,
        reply_text="hello " * 40,
        reply_first_name="Ann",
        fwd_from_user_id=9,
        fwd_first_name="Bob",
        fwd_date=NOW,
    )
    r = await authed_client.get("/chats/-100")
    assert r.status_code == 200
    body = r.text
    assert body.index('id="m3"') < body.index('id="m2"') < body.index('id="m1"')  # newest first
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body and "<script>" not in body
    assert '<a href="https://example.com/x" rel="noopener noreferrer">' in body
    assert 'href="/users/7">Ann Lee</a>' in body and "/media/43" in body
    assert 'class="msg deleted"' in body and "deleted at 2026-09-13 14:00" in body
    assert 'href="/chats/-100/messages/2"' in body and "edited (2)" in body
    assert 'class="badge">me</span>' in body
    assert "reply to Ann" in body and ("hello " * 40)[:120] in body and ("hello " * 40) not in body
    assert "forwarded from" in body and 'href="/users/9">Bob</a>' in body
    assert 'name="chat"' not in body  # already scoped to this chat by the URL


async def test_timeline_media_rendering(authed_client, fake_repo):
    seed(fake_repo)
    fake_repo.add_message(
        chat_id=-100, id=1, media_type="photo", media_blob_id=5, media_meta={"media_id": 1}
    )
    fake_repo.add_message(
        chat_id=-100, id=2, media_type="video", media_blob_id=6, media_meta={"media_id": 2}
    )
    fake_repo.add_message(
        chat_id=-100, id=3, media_type="voice", media_blob_id=7, media_meta={"media_id": 3}
    )
    fake_repo.add_message(
        chat_id=-100,
        id=4,
        media_type="document",
        media_blob_id=8,
        media_size=2048,
        media_meta={"media_id": 4, "filename": "report final.pdf"},
    )
    fake_repo.add_message(
        chat_id=-100,
        id=5,
        media_type="video",
        media_size=9_000_000,
        media_meta={"media_id": 5, "skipped": "too_large"},
    )
    fake_repo.add_message(chat_id=-100, id=6, media_type="webpage", media_meta={"media_id": None})
    fake_repo.add_message(
        chat_id=-100, id=7, media_type="photo", media_size=115_000, media_meta={"media_id": 7}
    )
    body = (await authed_client.get("/chats/-100")).text
    assert '<img src="/media/5"' in body
    assert '<video controls preload="metadata" src="/media/6">' in body
    assert '<audio controls preload="none" src="/media/7">' in body
    assert (
        'href="/media/8?filename=report%20final.pdf"' in body
        and "report final.pdf" in body
        and "2.0 KB" in body
    )
    assert "video: too_large (8.6 MB)" in body
    assert "photo: not downloaded (112.3 KB)" in body
    # photo renders two links (anchor + img), video/voice/document one each = 5,
    # plus every message links sender 7's avatar (blob 43) = 14 more, and the chat's own photo = 2
    assert body.count("/media/") == 21


async def test_avatars_open_full_size(authed_client, fake_repo):
    seed(fake_repo)
    fake_repo.add_message(chat_id=-100, id=1, text="hi")
    listing = (await authed_client.get("/")).text
    assert 'href="/media/42"' in listing
    assert listing.count('class="avatar-link"') == 1  # chats without a photo are not links
    assert listing.count('src="/static/avatar.svg"') == 2
    chat = (await authed_client.get("/chats/-100")).text
    assert 'href="/media/42"' in chat and 'class="avatar large"' in chat
    assert 'href="/media/43"' in chat and 'class="avatar small"' in chat
    no_photo = (await authed_client.get("/chats/-200")).text
    assert 'class="avatar" alt="" src="/static/avatar.svg"' in no_photo
    assert "avatar large" not in no_photo
    user = (await authed_client.get("/users/7")).text
    assert 'href="/media/43"' in user and 'class="avatar large"' in user


async def test_albums_are_grouped(authed_client, fake_repo):
    seed(fake_repo)
    for i in (1, 2, 3):
        fake_repo.add_message(
            chat_id=-100,
            id=i,
            grouped_id=77,
            media_type="photo",
            media_blob_id=10 + i,
            media_meta={"media_id": i},
            text="caption" if i == 1 else None,
        )
    fake_repo.add_message(chat_id=-100, id=4, text="separate")
    body = (await authed_client.get("/chats/-100")).text
    assert body.count("<article") == 2
    assert body.count('class="album"') == 1
    assert "caption" in body


async def test_pagination_and_limits(authed_client, fake_repo):
    seed(fake_repo)
    for i in range(1, 102):
        fake_repo.add_message(chat_id=-100, id=i, text=f"m{i}")
    r = await authed_client.get("/chats/-100")
    assert r.text.count("<article") == 100
    assert 'href="/chats/-100?before=2"' in r.text
    r = await authed_client.get("/chats/-100?before=2")
    assert r.text.count("<article") == 1 and "Older messages" not in r.text
    assert (await authed_client.get("/chats/-100?limit=200")).text.count("<article") == 101
    assert (await authed_client.get("/chats/-100?limit=201")).status_code == 422
    assert (await authed_client.get("/chats/-100?limit=0")).status_code == 422
    assert (await authed_client.get("/chats/-100?before=abc")).status_code == 422


async def test_filters_are_passed_to_repository_and_kept_in_links(authed_client, fake_repo):
    seed(fake_repo)
    for i in range(1, 103):  # every row satisfies every filter below, so paging kicks in
        fake_repo.add_message(
            chat_id=-100,
            id=i,
            text="hi",
            sender_user_id=7,
            deleted_at=NOW,
            edit_count=1,
            sent_at=datetime(2026, 9, 5, 12, tzinfo=UTC),
        )
    r = await authed_client.get(
        "/chats/-100?q=hi&from=7&deleted=1&edited=1&since=2026-09-01&until=2026-09-13&before=200"
    )
    assert r.status_code == 200
    name, kwargs = fake_repo.calls[-1]
    assert name == "chat_messages" and kwargs["before_id"] == 200 and kwargs["limit"] == 100
    assert kwargs["filters"] == MessageFilters(
        q="hi",
        sender_id=7,
        deleted_only=True,
        edited_only=True,
        since=datetime(2026, 9, 1, tzinfo=WARSAW),
        until=datetime(2026, 9, 13, tzinfo=WARSAW),
        hide_bots=True,
    )
    # the form shows the current values and the next link carries them, minus the old keyset
    assert 'name="q" maxlength="200" value="hi"' in r.text
    assert 'name="since" value="2026-09-01"' in r.text and "checked" in r.text
    assert (
        "q=hi&amp;from=7&amp;deleted=1&amp;edited=1&amp;since=2026-09-01&amp;until=2026-09-13&amp;before="
        in r.text
    )
    assert "before=200" not in r.text.split("Older messages")[0].rsplit("href=", 1)[-1]


async def test_nul_byte_in_query_is_stripped_before_reaching_repository(authed_client, fake_repo):
    """str.strip() does not remove NUL bytes, and PostgreSQL text columns reject them outright
    (asyncpg raises ValueError). parse_filters must strip \\x00 explicitly before the query
    ever reaches the repository/database."""
    seed(fake_repo)
    r = await authed_client.get("/chats/-100?q=%00hello")
    assert r.status_code == 200
    name, kwargs = fake_repo.calls[-1]
    assert name == "chat_messages"
    assert kwargs["filters"].q == "hello"
    assert "\x00" not in kwargs["filters"].q


async def test_invalid_filters_are_422(authed_client, fake_repo):
    seed(fake_repo)
    assert (await authed_client.get("/chats/-100?since=yesterday")).status_code == 422
    assert (await authed_client.get("/chats/-100?q=" + "x" * 201)).status_code == 422
    assert (await authed_client.get("/chats/-100?from=0")).status_code == 422
    assert (await authed_client.get("/chats/-100?deleted=2")).status_code == 422


async def test_blank_filter_values_are_treated_as_absent(authed_client, fake_repo):
    """The filter form submits every field it has, even ones the user left blank (e.g.
    an unfilled "From user id" or a date picker with nothing chosen) - blank must mean
    "not provided", not a validation error, or clearing one field 422s the whole page."""
    seed(fake_repo)
    r = await authed_client.get("/chats/-100?q=&from=&since=&until=&nobots=0")
    assert r.status_code == 200
    _, kwargs = fake_repo.calls[-1]
    assert kwargs["filters"] == MessageFilters()


async def test_timeline_hides_bots_by_default(authed_client, fake_repo):
    seed(fake_repo)
    fake_repo.add_user(id=9, first_name="Robo", last_name=None, username="robo_bot", is_bot=True)
    fake_repo.add_message(chat_id=-100, id=1, text="human")
    fake_repo.add_message(chat_id=-100, id=2, sender_user_id=9, text="beep")
    r = await authed_client.get("/chats/-100")
    assert 'id="m1"' in r.text and 'id="m2"' not in r.text
    assert (
        '<input type="hidden" name="nobots" value="0">\n'
        '  <label class="check"><input type="checkbox" name="nobots" value="1" checked>'
        " hide messages from bots</label>"
    ) in r.text
    assert 'name="kind"' not in r.text
    assert fake_repo.calls[-1][1]["filters"].hide_bots is True
    # Unchecked: the form submits only the hidden 0.
    off = await authed_client.get("/chats/-100?nobots=0")
    assert 'id="m1"' in off.text and 'id="m2"' in off.text
    assert 'name="nobots" value="1"> hide messages from bots' in off.text
    assert fake_repo.calls[-1][1]["filters"].hide_bots is False
    # Checked: hidden 0 followed by the checkbox's 1; the last value wins.
    on = await authed_client.get("/chats/-100?nobots=0&nobots=1")
    assert 'id="m2"' not in on.text
    assert fake_repo.calls[-1][1]["filters"].hide_bots is True


async def test_timeline_shows_last_30_days_by_default(authed_client, fake_repo):
    seed(fake_repo)
    fake_repo.add_message(chat_id=-100, id=1, text="recent", sent_at=NOW - timedelta(days=29))
    fake_repo.add_message(chat_id=-100, id=2, text="old", sent_at=NOW - timedelta(days=31))
    r = await authed_client.get("/chats/-100")
    assert 'id="m1"' in r.text and 'id="m2"' not in r.text
    assert 'name="since" value="2026-08-14"' in r.text
    assert fake_repo.calls[-1][1]["filters"].since == datetime(2026, 8, 14, tzinfo=WARSAW)
    # Clearing the date in the form submits a blank value: all time.
    everything = await authed_client.get("/chats/-100?since=")
    assert 'id="m2"' in everything.text and 'name="since" value=""' in everything.text
    assert fake_repo.calls[-1][1]["filters"].since is None


async def test_timeline_activity_chart(authed_client, fake_repo):
    seed(fake_repo)
    fake_repo.add_message(chat_id=-100, id=1, text="a")
    fake_repo.add_message(chat_id=-100, id=2, text="b", deleted_at=NOW)
    fake_repo.add_message(chat_id=-100, id=3, text="c", sent_at=NOW - timedelta(days=2))
    fake_repo.add_message(chat_id=-100, id=4, text="old", sent_at=NOW - timedelta(days=40))
    fake_repo.add_message(chat_id=-200, id=5, text="other chat")
    body = (await authed_client.get("/chats/-100")).text
    assert "<h2>Last 30 days</h2>" in body
    assert "<b>3</b> messages" in body and "<b>1</b> deleted" in body
    assert "<title>13 Sep: 2 messages, 1 deleted</title>" in body
    assert "<title>11 Sep: 1 messages, 0 deleted</title>" in body
    assert body.count('<g class="day">') == 31
    # the chart sits in the side column, after the messages in the document
    assert body.index("<article") < body.index('class="side-chart"')
    assert ("chat_activity", {
        "chat_id": -100,
        "since": datetime(2026, 8, 14, tzinfo=WARSAW),
        "timezone": "Europe/Warsaw",
    }) in fake_repo.calls
    fake_repo.add_chat(id=-500, title="Quiet", type="group")
    assert "No messages or deletions in this period." in (await authed_client.get("/chats/-500")).text


def seed_forum(fake_repo):
    seed(fake_repo)
    fake_repo.add_chat(id=-400, title="Forum", type="supergroup", is_forum=True)
    fake_repo.add_topic(-400, 5, title="News <b>")
    fake_repo.add_topic(-400, 6, title="Old", closed=True)
    fake_repo.add_message(chat_id=-400, id=10, topic_id=1, text="general talk")
    fake_repo.add_message(chat_id=-400, id=11, topic_id=5, reply_to_msg_id=5, text="in news")
    fake_repo.add_message(
        chat_id=-400, id=12, topic_id=5, reply_to_msg_id=11, reply_text="in news", text="re"
    )
    fake_repo.add_message(
        chat_id=-400, id=9, topic_id=6, text="old", sent_at=NOW - timedelta(days=1)
    )
    return fake_repo


async def test_chat_list_marks_forums(authed_client, fake_repo):
    seed_forum(fake_repo)
    body = (await authed_client.get("/")).text
    assert body.count('<span class="badge">topics</span>') == 1


async def test_forum_timeline_lists_topics_and_labels_messages(authed_client, fake_repo):
    seed_forum(fake_repo)
    r = await authed_client.get("/chats/-400")
    body = r.text
    assert '<a href="/chats/-400" class="current">All topics</a>' in body
    assert 'href="/chats/-400?topic=1">General <span class="muted">1</span>' in body
    assert 'href="/chats/-400?topic=5">News &lt;b&gt; <span class="muted">2</span>' in body
    assert 'href="/chats/-400?topic=6">Old (closed) <span class="muted">1</span>' in body
    assert body.index("?topic=5") < body.index("?topic=6")  # most recently active first
    assert '<a class="badge topic" href="/chats/-400?topic=5">News &lt;b&gt;</a>' in body
    # the topic root is not a reply; a real reply inside the topic still is
    assert body.count('class="reply"') == 1 and "/chats/-400/messages/11" in body
    assert body.count("reply to") == 1


async def test_forum_timeline_filters_by_topic(authed_client, fake_repo):
    seed_forum(fake_repo)
    r = await authed_client.get("/chats/-400?topic=5&nobots=1")
    body = r.text
    assert 'id="m11"' in body and 'id="m12"' in body and 'id="m10"' not in body
    assert "<h2>News &lt;b&gt;</h2>" in body
    assert 'class="current">News &lt;b&gt;' in body
    assert '<input type="hidden" name="topic" value="5">' in body
    assert 'class="badge topic"' not in body
    assert fake_repo.calls[-1][1]["filters"] == MessageFilters(
        topic_id=5, hide_bots=True, since=datetime(2026, 8, 14, tzinfo=WARSAW)
    )
    assert (await authed_client.get("/chats/-400?topic=x")).status_code == 422
    assert (await authed_client.get("/chats/-400?topic=")).status_code == 200


async def test_non_forum_timeline_has_no_topic_nav(authed_client, fake_repo):
    seed_forum(fake_repo)
    fake_repo.add_message(chat_id=-100, id=1, text="plain", reply_to_msg_id=None)
    body = (await authed_client.get("/chats/-100")).text
    assert "All topics" not in body
    assert "chat_topics" not in [c[0] for c in fake_repo.calls]


async def test_permalink_and_feeds_show_topic(authed_client, fake_repo):
    seed_forum(fake_repo)
    fake_repo.add_message(chat_id=-400, id=14, topic_id=9, text="x", deleted_at=NOW)
    body = (await authed_client.get("/chats/-400/messages/11")).text
    assert '<a href="/chats/-400?topic=5">News &lt;b&gt;</a> - message 11' in body
    body = (await authed_client.get("/changes")).text
    assert '<a href="/chats/-400">Forum</a> &rsaquo; <a href="/chats/-400?topic=9">topic #9</a>' in body


def seed_private(fake_repo):
    fake_repo.add_chat(id=55, title="Bob", type="private")
    fake_repo.add_blob(id=70, data=b"xx")
    fake_repo.add_message(chat_id=55, id=1, text="one", media_type="photo", media_blob_id=70)
    fake_repo.add_message(chat_id=55, id=2, text="two", deleted_at=NOW)
    fake_repo.add_edit(55, 1, old_text="0ne")
    return fake_repo


async def clear(client, chat_id, **data):
    token = csrf_from((await client.get(f"/chats/{chat_id}")).text)
    return await client.post(f"/chats/{chat_id}/clear", data={"csrf_token": token, **data})


async def test_private_chat_page_has_a_clear_history_button(authed_client, fake_repo):
    seed(fake_repo)
    seed_private(fake_repo)
    body = (await authed_client.get("/chats/55")).text
    assert 'action="/chats/55/clear"' in body and "Clear history</button>" in body
    assert "/clear" not in (await authed_client.get("/chats/-100")).text


async def test_clear_history_removes_everything_of_that_chat_only(authed_client, fake_repo):
    seed(fake_repo)
    seed_private(fake_repo)
    fake_repo.add_message(chat_id=-100, id=9, text="stays")
    r = await clear(authed_client, 55, confirm="1")
    assert r.status_code == 303 and r.headers["location"] == "/chats/55?cleared=2"
    assert [(m["chat_id"], m["id"]) for m in fake_repo.messages] == [(-100, 9)]
    assert (55, 1) not in fake_repo.edits and 70 not in fake_repo.blobs
    assert 55 in fake_repo.chats
    page = await authed_client.get(r.headers["location"])
    assert "History cleared: 2 messages removed" in page.text


async def test_clear_history_needs_confirmation_csrf_and_login(authed_client, client, fake_repo):
    seed_private(fake_repo)
    assert (await clear(authed_client, 55)).status_code == 422
    r = await authed_client.post("/chats/55/clear", data={"confirm": "1"})
    assert r.status_code == 403
    assert len(fake_repo.messages) == 2


async def test_clear_history_is_refused_for_an_anonymous_session(client, fake_repo):
    seed_private(fake_repo)
    token = csrf_from((await client.get("/login")).text)  # anonymous session + its token
    r = await client.post("/chats/55/clear", data={"csrf_token": token, "confirm": "1"})
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert len(fake_repo.messages) == 2


async def test_clear_history_only_exists_for_private_chats(authed_client, fake_repo):
    seed(fake_repo)
    seed_private(fake_repo)
    fake_repo.add_message(chat_id=-100, id=9, text="stays")
    token = csrf_from((await authed_client.get("/chats/55")).text)
    for chat_id in (-100, 12345):
        r = await authed_client.post(
            f"/chats/{chat_id}/clear", data={"csrf_token": token, "confirm": "1"}
        )
        assert r.status_code == 404
    assert len(fake_repo.messages) == 3


async def test_clear_history_without_delete_rights(authed_client, fake_repo):
    seed_private(fake_repo)
    fake_repo.rights = {"can_purge": True, "can_delete_messages": False, "can_vacuum": True}
    body = (await authed_client.get("/chats/55")).text
    assert "cannot delete messages" in body and "disabled>Clear history" in body
    assert (await clear(authed_client, 55, confirm="1")).status_code == 403
    assert len(fake_repo.messages) == 2
