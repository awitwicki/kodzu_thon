import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from kodzu_thon.web.repository import MessageFilters
from tests.unit.web.fake_repo import NOW

WARSAW = ZoneInfo("Europe/Warsaw")


def seed(fake_repo):
    fake_repo.add_chat(id=-100, title="Grp", type="supergroup")
    fake_repo.add_chat(id=-200, title="Other", type="group")
    fake_repo.add_user(
        id=7, first_name="Ann", last_name="Lee", username="ann", is_bot=False, photo_blob_id=43
    )
    fake_repo.add_name_history(
        7, first_name="Anna", username="anna_old", seen_at=NOW - timedelta(days=3)
    )
    fake_repo.add_name_history(7, first_name="Ann", username="ann", seen_at=NOW - timedelta(days=1))
    fake_repo.add_message(
        chat_id=-100,
        id=1,
        text="first <b>",
        sent_at=NOW - timedelta(hours=3),
        edit_count=1,
        edited_at=NOW,
    )
    fake_repo.add_message(
        chat_id=-100,
        id=2,
        text="second",
        sent_at=NOW - timedelta(hours=2),
        deleted_at=NOW - timedelta(hours=1),
    )
    fake_repo.add_message(
        chat_id=-200, id=5, text="third", sent_at=NOW - timedelta(hours=1), deleted_at=NOW
    )
    fake_repo.add_edit(-100, 1, old_text="draft <i>", edited_at=NOW - timedelta(minutes=30))
    return fake_repo


async def test_requires_login(client):
    for path in ("/chats/-100/messages/1", "/users/7", "/changes", "/search?q=x"):
        r = await client.get(path)
        assert r.status_code == 303 and r.headers["location"] == "/login"


async def test_permalink_shows_history_and_raw(authed_client, fake_repo):
    seed(fake_repo)
    assert (await authed_client.get("/chats/-100/messages/99")).status_code == 404
    r = await authed_client.get("/chats/-100/messages/1")
    assert r.status_code == 200
    body = r.text
    assert 'id="m1"' in body and "first &lt;b&gt;" in body
    assert "Edit history (1 previous version)" in body and "draft &lt;i&gt;" in body
    assert "until 2026-09-13 13:30" in body
    assert "Raw message JSON" in body and "<pre>{}</pre>" in body
    assert 'href="/chats/-100">Grp</a>' in body
    assert 'href="/chats/-100/messages/1?view=diff">as changes</a>' in body
    assert 'class="gitdiff"' not in body


async def test_permalink_diff_view_shows_changes_against_next_version(authed_client, fake_repo):
    seed(fake_repo)
    r = await authed_client.get("/chats/-100/messages/1?view=diff")
    assert r.status_code == 200
    body = r.text
    assert "<span>&lt;del&gt;" not in body  # message text stays escaped
    assert "<span><del>draft</del> &lt;<del>i</del>&gt;</span>" in body
    assert "<span><ins>first</ins> &lt;<ins>b</ins>&gt;</span>" in body
    assert 'href="/chats/-100/messages/1">as text</a>' in body
    assert (await authed_client.get("/chats/-100/messages/1?view=bogus")).status_code == 422


async def test_user_profile(authed_client, fake_repo):
    seed(fake_repo)
    assert (await authed_client.get("/users/404")).status_code == 404
    r = await authed_client.get("/users/7")
    assert r.status_code == 200
    body = r.text
    assert "<h1>Ann Lee" in body and "@ann" in body and "/media/43" in body
    assert "Name history" in body and "Anna" in body and "@anna_old" in body
    assert body.index("2026-09-12 14:00") < body.index("2026-09-10 14:00")  # history newest first
    assert 'href="/chats/-100">Grp</a>' in body and "2 messages" in body
    assert 'href="/chats/-200">Other</a>' in body and "1 messages" in body
    # messages newest first, each labelled with its chat
    assert body.index('id="m5"') < body.index('id="m2"') < body.index('id="m1"')
    assert 'in <a href="/chats/-200">Other</a>' in body
    assert '<option value="-100">Grp</option>' in body and '<option value="-200">Other</option>' in body
    name, kwargs = fake_repo.calls[-1]
    assert name == "user_messages" and kwargs["user_id"] == 7 and kwargs["before"] is None


async def test_user_profile_filters_by_chat_id(authed_client, fake_repo):
    seed(fake_repo)
    r = await authed_client.get("/users/7?chat=-200")
    assert r.status_code == 200
    body = r.text
    assert body.count("<article") == 1 and 'id="m5"' in body
    assert '<option value="-200" selected>Other</option>' in body
    kwargs = fake_repo.calls[-1][1]
    assert kwargs["filters"] == MessageFilters(
        chat_id=-200, since=datetime(2026, 8, 14, tzinfo=WARSAW)
    )


async def test_user_messages_keyset_links(authed_client, fake_repo):
    seed(fake_repo)
    for i in range(10, 112):
        fake_repo.add_message(chat_id=-100, id=i, text="x", sent_at=NOW + timedelta(seconds=i))
    r = await authed_client.get("/users/7?limit=100")
    assert r.text.count("<article") == 100
    last_ts = (NOW + timedelta(seconds=12)).isoformat()
    assert f"before_ts={last_ts.replace('+', '%2B').replace(':', '%3A')}&amp;before_id=12" in r.text
    r2 = await authed_client.get(
        "/users/7", params={"limit": 100, "before_ts": last_ts, "before_id": 12}
    )
    assert r2.status_code == 200
    assert fake_repo.calls[-1][1]["before"] == (NOW + timedelta(seconds=12), 12)


async def test_deleted_feed(authed_client, fake_repo):
    seed(fake_repo)
    r = await authed_client.get("/changes")
    assert r.status_code == 200
    body = r.text
    assert body.count("<article") == 2
    assert body.index('id="m5"') < body.index('id="m2"')  # by deleted_at desc
    assert (
        'in <a href="/chats/-100">Grp</a>' in body and 'in <a href="/chats/-200">Other</a>' in body
    )
    assert 'name="since"' not in body  # compact hides since/until/checkboxes
    assert '<option value="-100">Grp</option>' in body and '<option value="-200">Other</option>' in body
    assert fake_repo.calls[-1] == (
        "deleted_messages",
        {"before": None, "limit": 100, "filters": MessageFilters(hide_bots=True)},
    )


async def test_deleted_feed_keyset_and_filters(authed_client, fake_repo):
    seed(fake_repo)
    for i in range(10, 112):
        fake_repo.add_message(
            chat_id=-100, id=i, text="gone", deleted_at=NOW + timedelta(seconds=i)
        )
    r = await authed_client.get("/changes?q=gone&from=7")
    assert r.text.count("<article") == 100
    assert "before_ts=" in r.text and "before_id=12" in r.text
    kwargs = fake_repo.calls[-1][1]
    assert kwargs["filters"] == MessageFilters(q="gone", sender_id=7, hide_bots=True)
    assert (
        await authed_client.get("/changes?before_ts=2026-09-13T12:00:00%2B00:00")
    ).status_code == 422
    assert (await authed_client.get("/changes?before_id=5")).status_code == 422
    assert (
        await authed_client.get("/changes?before_ts=2026-09-13T12:00:00&before_id=5")
    ).status_code == 422
    assert (await authed_client.get("/changes?chat=abc")).status_code == 422


async def test_deleted_feed_blank_filter_values_are_treated_as_absent(authed_client, fake_repo):
    """The filter form (chat select on "All chats", "From user id" left blank) submits
    q=&from=&chat= rather than omitting them; that must behave like no filter at all."""
    seed(fake_repo)
    r = await authed_client.get("/changes?q=&from=&chat=")
    assert r.status_code == 200
    kwargs = fake_repo.calls[-1][1]
    assert kwargs["filters"] == MessageFilters(hide_bots=True)


async def test_deleted_feed_blank_from_with_chat_selected(authed_client, fake_repo):
    seed(fake_repo)
    r = await authed_client.get("/changes?q=&from=&chat=-1002190657950")
    assert r.status_code == 200
    kwargs = fake_repo.calls[-1][1]
    assert kwargs["filters"] == MessageFilters(chat_id=-1002190657950, hide_bots=True)


async def test_deleted_feed_filters_by_chat_id(authed_client, fake_repo):
    seed(fake_repo)
    r = await authed_client.get("/changes?chat=-200")
    assert r.status_code == 200
    body = r.text
    assert body.count("<article") == 1 and 'id="m5"' in body
    assert '<option value="-200" selected>Other</option>' in body
    kwargs = fake_repo.calls[-1][1]
    assert kwargs["filters"] == MessageFilters(chat_id=-200, hide_bots=True)


async def test_search(authed_client, fake_repo):
    seed(fake_repo)
    assert (await authed_client.get("/search")).status_code == 422
    assert (await authed_client.get("/search?q=")).status_code == 422
    r = await authed_client.get("/search?q=ir&deleted=1&since=2026-09-01")
    assert r.status_code == 200
    body = r.text
    assert body.count("<article") == 1 and 'id="m5"' in body  # "third" is the only deleted match
    assert 'placeholder="Search all messages" value="ir"' in body
    kwargs = fake_repo.calls[-1][1]
    assert kwargs["filters"] == MessageFilters(
        q="ir", deleted_only=True, since=datetime(2026, 9, 1, tzinfo=WARSAW)
    )
    assert kwargs["before"] is None and kwargs["limit"] == 100
    assert '<option value="-100">Grp</option>' in body and '<option value="-200">Other</option>' in body


async def test_search_filters_by_chat_id(authed_client, fake_repo):
    seed(fake_repo)
    r = await authed_client.get("/search?q=ir&chat=-100")
    assert r.status_code == 200
    body = r.text
    assert body.count("<article") == 1 and 'id="m1"' in body
    assert '<option value="-100" selected>Grp</option>' in body
    kwargs = fake_repo.calls[-1][1]
    assert kwargs["filters"] == MessageFilters(
        q="ir", chat_id=-100, since=datetime(2026, 8, 14, tzinfo=WARSAW)
    )


async def test_search_pagination(authed_client, fake_repo):
    seed(fake_repo)
    for i in range(10, 112):
        fake_repo.add_message(chat_id=-100, id=i, text="needle", sent_at=NOW + timedelta(seconds=i))
    r = await authed_client.get("/search?q=needle&chat=-100")
    assert (
        r.text.count("<article") == 100 and "before_id=12" in r.text and "q=needle&amp;" in r.text
    )
    assert "chat=-100" in r.text


def seed_kinds_and_bots(fake_repo):
    seed(fake_repo)
    fake_repo.add_chat(id=-300, title="Chan", type="channel")
    fake_repo.add_user(id=9, first_name="Robo", last_name=None, username="robo_bot", is_bot=True)
    fake_repo.add_message(chat_id=-300, id=6, text="chan post", deleted_at=NOW)
    fake_repo.add_message(chat_id=-100, id=7, sender_user_id=9, text="beep", deleted_at=NOW)
    return fake_repo


async def test_deleted_feed_kind_checkboxes_default_to_both(authed_client, fake_repo):
    seed_kinds_and_bots(fake_repo)
    r = await authed_client.get("/changes")
    body = r.text
    assert body.count("<article") == 3 and 'id="m7"' not in body  # the bot's message is hidden
    assert '<input type="checkbox" name="kind" value="groups" checked> chats' in body
    assert '<input type="checkbox" name="kind" value="channels" checked> channels' in body
    assert '<input type="checkbox" name="kind" value="private" checked> private' in body
    assert '<input type="checkbox" name="nobots" value="1" checked> hide messages from bots' in body
    assert fake_repo.calls[-1][1]["filters"] == MessageFilters(hide_bots=True)


async def test_deleted_feed_only_chats(authed_client, fake_repo):
    seed_kinds_and_bots(fake_repo)
    r = await authed_client.get("/changes?kind=groups")
    body = r.text
    assert 'id="m6"' not in body and 'id="m5"' in body and 'id="m2"' in body
    assert 'value="groups" checked' in body and 'value="channels">' in body
    assert fake_repo.calls[-1][1]["filters"] == MessageFilters(chat_kinds=("groups",), hide_bots=True)


async def test_deleted_feed_only_channels(authed_client, fake_repo):
    seed_kinds_and_bots(fake_repo)
    r = await authed_client.get("/changes?kind=channels")
    assert r.text.count("<article") == 1 and 'id="m6"' in r.text
    assert 'value="groups">' in r.text and 'value="channels" checked' in r.text
    assert fake_repo.calls[-1][1]["filters"] == MessageFilters(chat_kinds=("channels",), hide_bots=True)


async def test_deleted_feed_both_kinds_is_no_filter(authed_client, fake_repo):
    seed_kinds_and_bots(fake_repo)
    r = await authed_client.get("/changes?kind=groups&kind=channels&kind=private")
    assert r.text.count("<article") == 3
    assert fake_repo.calls[-1][1]["filters"] == MessageFilters(hide_bots=True)
    assert (await authed_client.get("/changes?kind=users")).status_code == 422


async def test_deleted_feed_shows_bots_when_the_box_is_unchecked(authed_client, fake_repo):
    seed_kinds_and_bots(fake_repo)
    r = await authed_client.get("/changes?nobots=0")  # what the form sends with the box cleared
    assert r.text.count("<article") == 4 and 'id="m7"' in r.text
    assert '<input type="checkbox" name="nobots" value="1"> hide messages from bots' in r.text
    assert fake_repo.calls[-1][1]["filters"] == MessageFilters()


async def test_deleted_feed_private_kind_alone_and_with_another(authed_client, fake_repo):
    seed_kinds_and_bots(fake_repo)
    fake_repo.add_chat(id=55, title="Bob", type="private")
    fake_repo.add_message(chat_id=55, id=8, text="secret", deleted_at=NOW)
    r = await authed_client.get("/changes?kind=private")
    assert r.text.count("<article") == 1 and 'id="m8"' in r.text
    assert fake_repo.calls[-1][1]["filters"] == MessageFilters(
        chat_kinds=("private",), hide_bots=True
    )
    r = await authed_client.get("/changes?kind=private&kind=channels")
    assert 'id="m8"' in r.text and 'id="m6"' in r.text and 'id="m5"' not in r.text
    assert 'value="groups">' in r.text and 'value="private" checked' in r.text
    assert fake_repo.calls[-1][1]["filters"] == MessageFilters(
        chat_kinds=("channels", "private"), hide_bots=True
    )


async def test_deleted_feed_hide_bots(authed_client, fake_repo):
    seed_kinds_and_bots(fake_repo)
    r = await authed_client.get("/changes?nobots=1&kind=groups")
    body = r.text
    assert 'id="m7"' not in body and 'id="m6"' not in body and 'id="m5"' in body
    assert 'name="nobots" value="1" checked' in body
    assert fake_repo.calls[-1][1]["filters"] == MessageFilters(chat_kinds=("groups",), hide_bots=True)


async def test_deleted_feed_pagination_keeps_kind_and_nobots(authed_client, fake_repo):
    seed_kinds_and_bots(fake_repo)
    for i in range(10, 112):
        fake_repo.add_message(chat_id=-100, id=i, text="gone", deleted_at=NOW + timedelta(seconds=i))
    r = await authed_client.get("/changes?kind=groups&nobots=1")
    assert "kind=groups&amp;nobots=1&amp;before_ts=" in r.text


async def test_search_has_no_kind_or_bot_checkboxes(authed_client, fake_repo):
    seed(fake_repo)
    body = (await authed_client.get("/search?q=ir")).text
    assert 'name="kind"' not in body and 'name="nobots"' not in body


async def test_changes_feed_edited_tab(authed_client, fake_repo):
    seed(fake_repo)
    fake_repo.add_message(
        chat_id=-200, id=8, text="fixed typo", edit_count=2, edited_at=NOW + timedelta(minutes=1)
    )
    r = await authed_client.get("/changes?show=edited&kind=groups")
    assert r.status_code == 200
    body = r.text
    assert body.index('id="m8"') < body.index('id="m1"')  # newest edit first
    assert '<a href="/changes?kind=groups&amp;show=edited" class="current">Edited</a>' in body
    assert '<a href="/changes?kind=groups&amp;show=deleted">Deleted</a>' in body
    assert '<input type="hidden" name="show" value="edited">' in body
    assert fake_repo.calls[-1][0] == "edited_messages"
    assert (await authed_client.get("/changes?show=other")).status_code == 422


async def test_changes_feed_edited_pagination_uses_edited_at(authed_client, fake_repo):
    seed(fake_repo)
    for i in range(10, 112):
        fake_repo.add_message(
            chat_id=-100, id=i, text="e", edit_count=1, edited_at=NOW + timedelta(seconds=i)
        )
    r = await authed_client.get("/changes?show=edited")
    last_ts = (NOW + timedelta(seconds=12)).isoformat().replace("+", "%2B").replace(":", "%3A")
    assert f"show=edited&amp;before_ts={last_ts}&amp;before_id=12" in r.text


async def test_old_deleted_url_redirects_to_changes(authed_client, client):
    r = await authed_client.get("/deleted?kind=channels&nobots=1")
    assert r.status_code == 308
    assert r.headers["location"] == "/changes?kind=channels&nobots=1"
    assert (await authed_client.get("/deleted")).headers["location"] == "/changes"


async def test_nav_links_to_the_single_changes_page(authed_client, fake_repo):
    body = (await authed_client.get("/")).text
    assert '<a href="/changes">Deleted &amp; edited</a>' in body and 'href="/deleted"' not in body


async def test_search_and_user_pages_default_to_last_30_days(authed_client, fake_repo):
    seed(fake_repo)
    fake_repo.add_message(chat_id=-100, id=20, text="first ancient", sent_at=NOW - timedelta(days=45))
    r = await authed_client.get("/search?q=first")
    assert 'id="m1"' in r.text and 'id="m20"' not in r.text
    assert 'name="since" value="2026-08-14"' in r.text
    assert 'id="m20"' in (await authed_client.get("/search?q=first&since=")).text
    assert 'id="m20"' not in (await authed_client.get("/users/7")).text
    # the deleted/edited feed has no date inputs and is not limited
    await authed_client.get("/changes")
    assert fake_repo.calls[-1][1]["filters"].since is None


async def test_graph_page(authed_client, client, fake_repo):
    seed(fake_repo)
    fake_repo.add_user(id=8, first_name="Bob <i>", last_name=None, username=None)
    fake_repo.add_user(id=9, first_name="Robo", last_name=None, username="robo_bot", is_bot=True)
    fake_repo.add_user(id=10, first_name="Me", last_name=None, username=None, is_self=True)
    for i, user in enumerate((8, 9, 10), start=50):
        fake_repo.add_message(chat_id=-100, id=i, sender_user_id=user, text="x")
        fake_repo.add_message(chat_id=-200, id=i + 10, sender_user_id=user, text="x")
    r = await authed_client.get("/graph")
    assert r.status_code == 200
    body = r.text
    assert '<a href="/graph">Graph</a>' in body
    assert "2 people wrote in two or more of 2 chats" in body  # Ann and Bob; no bot, no self
    # A chat's circle focuses the graph on it; the chat itself is linked from the tables.
    assert '<a class="chat" href="/graph?chat=-100"' in body and '<a class="chat" href="/graph?chat=-200"' in body
    assert 'href="/chats/-100"><' not in body
    assert '<a class="dot" href="/users/8" transform="translate(' in body
    assert "<title>Bob &lt;i&gt;: Grp, Other</title>" in body
    # Two people: few enough to name each of them right on the picture.
    assert '<svg data-zoom class="names" data-names="always"' in body
    assert '<text class="name" x="7" y="4">Bob &lt;i&gt;</text>' in body
    assert 'vector-effect="non-scaling-stroke"' in body and '<g class="unzoom">' in body
    assert 'href="/users/9"' not in body and 'href="/users/10"' not in body
    assert '<td><a href="/chats/-200">Other</a></td><td><a href="/chats/-100">Grp</a></td><td><a href="/graph?chat=-200&amp;chat=-100#people" title="Show only these two chats and who they share">2</a></td>' in body


def seed_graph(fake_repo):
    """Ann (7) and Bob (8) share Grp and Other; Bob and Cy (11) share Other and Third."""
    seed(fake_repo)
    fake_repo.add_chat(id=-300, title="Third", type="group")
    fake_repo.add_user(id=8, first_name="Bob", last_name=None, username=None)
    fake_repo.add_user(id=11, first_name="Cy", last_name=None, username=None)
    for i, (user, chat) in enumerate(
        [(7, -100), (7, -200), (8, -100), (8, -200), (8, -300), (11, -200), (11, -300)], start=500
    ):
        fake_repo.add_message(chat_id=chat, id=i, sender_user_id=user, text="x")


async def test_graph_lists_people_and_offers_every_chat(authed_client, fake_repo):
    seed_graph(fake_repo)
    r = await authed_client.get("/graph")
    body = r.text
    assert "3 people wrote in two or more of 3 chats" in body
    for chat_id in (-100, -200, -300):
        assert f'<input type="checkbox" name="chat" value="{chat_id}">' in body
    assert '<details class="graph-focus">' in body and "Show everything" not in body
    people = body[body.index('<h2 id="people">') :]
    assert people.index('href="/users/8"') < people.index('href="/users/7"')  # Bob: 3 chats
    assert '<td><a href="/users/11">Cy</a></td><td>2</td>' in people
    assert '<a href="/chats/-200">Other</a>, <a href="/chats/-300">Third</a>' in people
    assert '<a href="/graph?chat=-200&amp;chat=-100#people"' in body
    nonce = re.search(r'<script nonce="([^"]+)" src="/static/graph.js" defer>', body)
    assert nonce and f"script-src 'nonce-{nonce[1]}';" in r.headers["content-security-policy"]
    assert "<svg data-zoom " in body


async def test_graph_focus_on_chosen_chats(authed_client, fake_repo):
    seed_graph(fake_repo)
    body = (await authed_client.get("/graph?chat=-200&chat=-300")).text
    assert "2 people wrote in two or more of 2 chats" in body  # Bob and Cy
    assert '<details class="graph-focus" open>' in body and "2 of 3 chats chosen" in body
    assert '<input type="checkbox" name="chat" value="-300" checked>' in body
    assert '<input type="checkbox" name="chat" value="-100">' in body  # still offered
    assert '<a class="chat" href="/graph?chat=-100"' not in body
    assert '<a class="chat" href="/graph?chat=-200"' in body
    assert 'Open chat: <a href="/chats/-200">Other</a>, <a href="/chats/-300">Third</a>' in body
    assert 'href="/users/7"' not in body and '<a href="/graph">Show everything</a>' in body


async def test_graph_one_chat_is_a_star_with_its_members_other_chats(authed_client, fake_repo):
    seed_graph(fake_repo)
    body = (await authed_client.get("/graph?chat=-300")).text
    # Bob and Cy wrote in Third; Bob also in Grp, both in Other.
    assert "2 people from Third also wrote in 2 other chats" in body
    assert 'name="chat" value="-300" checked' in body and 'href="/users/7"' not in body
    assert 'Open chat: <a href="/chats/-300">Third</a>' in body
    assert '<a class="chat centre" href="/graph?chat=-300" transform="translate(500.0 340.0)">' in body
    assert "<title>Other: 2 members shared with Third. Click to focus on it.</title>" in body
    assert "<title>Grp: 1 members shared with Third. Click to focus on it.</title>" in body
    assert "<title>Third: 2 members also in other chats. Click to focus on it.</title>" in body
    # Ticking the box changes nothing for one chat: it is implied.
    assert "2 people from Third also wrote in 2 other chats" in (
        await authed_client.get("/graph?chat=-300&near=1")
    ).text
    # A chat nobody shares: nothing to draw.
    body = (await authed_client.get("/graph?chat=-999")).text
    assert "Nobody matches this choice." in body and "<svg" not in body


async def test_graph_min_chats_and_hidden_people(authed_client, fake_repo):
    seed_graph(fake_repo)
    body = (await authed_client.get("/graph?min=3")).text
    assert "1 people wrote" in body and 'href="/users/8"' in body and 'href="/users/7"' not in body
    body = (await authed_client.get("/graph?nodots=1")).text
    assert 'class="person"' not in body and 'class="link"' in body
    assert '<td><a href="/users/8">Bob</a></td>' in body  # the table still names them
    assert 'name="nodots" value="1" checked' in body
    assert (await authed_client.get("/graph?min=1")).status_code == 422
    assert (await authed_client.get("/graph?chat=abc")).status_code == 422


async def test_graph_page_empty_and_requires_login(authed_client, fake_repo):
    body = (await authed_client.get("/graph")).text
    assert "Nobody has written in more than one recorded chat yet." in body and "<svg" not in body
    authed_client.cookies.clear()
    assert (await authed_client.get("/graph", follow_redirects=False)).status_code == 303


async def test_chat_picker_lists_chats_alphabetically_untitled_last(authed_client, fake_repo):
    seed(fake_repo)
    fake_repo.add_chat(id=-400, title="alpha", type="group")
    fake_repo.add_chat(id=-500, title=None, type="group")
    fake_repo.add_chat(id=-600, title="Żuk", type="group")
    body = (await authed_client.get("/changes")).text
    assert '<select name="chat" data-picker>' in body
    values = re.findall(r'<option value="([^"]*)"', body)
    assert values == ["", "-400", "-100", "-200", "-600", "-500"]


async def test_chat_picker_script_is_allowed_by_a_per_response_nonce(authed_client, fake_repo):
    seed(fake_repo)
    nonces = []
    for _ in range(2):
        r = await authed_client.get("/changes")
        nonce = re.search(r'<script nonce="([^"]+)" src="/static/chat-picker.js" defer>', r.text)
        assert nonce and len(nonce[1]) >= 16
        assert f"script-src 'nonce-{nonce[1]}';" in r.headers["content-security-policy"]
        nonces.append(nonce[1])
    assert nonces[0] != nonces[1]


async def test_pages_without_a_script_still_forbid_all_scripts(authed_client, fake_repo):
    seed(fake_repo)
    r = await authed_client.get("/")
    assert "<script" not in r.text
    assert "script-src 'none';" in r.headers["content-security-policy"]
