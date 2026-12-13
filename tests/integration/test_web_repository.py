import hashlib
import json
from datetime import timedelta

import asyncpg
import pytest
from telethon.tl import types

from kodzu_thon.db import SCHEMA_VERSION
from kodzu_thon.db.migrate import apply_migrations
from kodzu_thon.services.message_extract import (
    BlobRecord,
    DeletionRecord,
    EditRecord,
    MessageTarget,
    TopicRecord,
    extract_message,
)
from kodzu_thon.services.message_store import MessageStore
from kodzu_thon.web.app import STATEMENT_TIMEOUT_MS, check_schema
from kodzu_thon.web.repository import MessageFilters, Repository
from tests.factories import NOW, make_message, make_photo_media, make_supergroup, make_user

pytestmark = pytest.mark.integration
MAX = 5 * 1024 * 1024
GROUP = make_supergroup()
GROUP_ID = -1000000000124


def rec(msg_id, text="hi", sender=None, **kw):
    msg = make_message(id=msg_id, text=text, peer=types.PeerChannel(124), **kw)
    return extract_message(msg, GROUP, sender or make_user(), max_media_bytes=MAX)


async def write(dsn, *records):
    store = MessageStore(dsn, batch_size=2)
    await store.start()
    for r in records:
        store.enqueue(r)
    await store.stop()
    assert store.queued == 0


@pytest.fixture
async def repo(db, dsn):
    await apply_migrations(db)
    pool = await asyncpg.create_pool(
        dsn,
        min_size=1,
        max_size=2,
        server_settings={"statement_timeout": str(STATEMENT_TIMEOUT_MS)},
    )
    repository = Repository(pool)
    try:
        yield repository
    finally:
        await repository.close()


async def seed(dsn):
    data = b"jpegbytes"
    await write(
        dsn,
        rec(1, text="50% off"),
        rec(2, text="500 off"),
        rec(3, text="photo", media=make_photo_media(photo_id=1000)),
        rec(4, text="to be deleted"),
        rec(5, text="original", sender=make_user(id=8, first_name="Bob", username="bob")),
        EditRecord(
            message=rec(
                5, text="edited once", sender=make_user(id=8, first_name="Bob", username="bob")
            ),
            edited_at=NOW,
        ),
        DeletionRecord(chat_id=GROUP_ID, message_ids=(4,), observed_at=NOW + timedelta(minutes=1)),
        BlobRecord(
            MessageTarget(GROUP_ID, 3, 1000), hashlib.sha256(data).digest(), "image/jpeg", data
        ),
    )


async def test_meta_and_timeout(repo):
    assert await repo.ping() is True
    assert await repo.schema_version() == SCHEMA_VERSION
    assert await check_schema(repo) == SCHEMA_VERSION
    assert await repo._fetchval("SHOW statement_timeout") == "10s"


async def test_chats_and_timeline(repo, dsn):
    await seed(dsn)
    chats = await repo.list_chats()
    assert [c["id"] for c in chats] == [GROUP_ID]
    assert (await repo.get_chat(GROUP_ID))["type"] == "supergroup"
    assert await repo.get_chat(1) is None

    rows = await repo.chat_messages(GROUP_ID, limit=2)
    assert [r["id"] for r in rows] == [5, 4, 3]  # limit + 1, newest first
    assert rows[0]["sender_first_name"] == "Bob" and rows[0]["edit_count"] == 1
    assert rows[1]["deleted_at"] is not None
    assert [r["id"] for r in await repo.chat_messages(GROUP_ID, before_id=3)] == [2, 1]

    photo = (await repo.chat_messages(GROUP_ID, filters=MessageFilters(q="photo")))[0]
    assert photo["media_meta"]["media_id"] == 1000 and photo["media_blob_id"] is not None

    assert [
        r["id"] for r in await repo.chat_messages(GROUP_ID, filters=MessageFilters(q="50%"))
    ] == [1]
    assert [
        r["id"]
        for r in await repo.chat_messages(GROUP_ID, filters=MessageFilters(deleted_only=True))
    ] == [4]
    assert [
        r["id"]
        for r in await repo.chat_messages(GROUP_ID, filters=MessageFilters(edited_only=True))
    ] == [5]
    assert [
        r["id"] for r in await repo.chat_messages(GROUP_ID, filters=MessageFilters(sender_id=8))
    ] == [5]
    assert (
        await repo.chat_messages(GROUP_ID, filters=MessageFilters(since=NOW + timedelta(days=1)))
        == []
    )
    assert (
        len(
            await repo.chat_messages(
                GROUP_ID, filters=MessageFilters(until=NOW + timedelta(days=1))
            )
        )
        == 5
    )


async def test_permalink_edits_and_feeds(repo, dsn):
    await seed(dsn)
    msg = await repo.get_message(GROUP_ID, 5)
    assert msg["text"] == "edited once" and msg["raw"]["_"] == "Message"
    assert await repo.get_message(GROUP_ID, 999) is None
    edits = await repo.message_edits(GROUP_ID, 5)
    assert len(edits) == 1 and edits[0]["old_text"] == "original" and edits[0]["old_raw"]["id"] == 5

    deleted = await repo.deleted_messages()
    assert [r["id"] for r in deleted] == [4]
    assert await repo.deleted_messages(before=(deleted[0]["deleted_at"], 4)) == []

    found = await repo.search_messages(filters=MessageFilters(q="off"))
    assert [r["id"] for r in found] == [2, 1]
    page = await repo.search_messages(
        before=(found[0]["sent_at"], 2), filters=MessageFilters(q="off")
    )
    assert [r["id"] for r in page] == [1]


async def test_users_and_blobs(repo, dsn):
    await seed(dsn)
    user = await repo.get_user(8)
    assert user["username"] == "bob" and user["is_bot"] is False
    assert await repo.get_user(404) is None
    history = await repo.user_name_history(8)
    assert history and history[0]["first_name"] == "Bob"
    assert await repo.user_chats(8) == [
        {"id": GROUP_ID, "title": "Grp", "type": "supergroup", "message_count": 1}
    ]
    assert [r["id"] for r in await repo.user_messages(7)] == [4, 3, 2, 1]
    blob_id = (await repo.get_message(GROUP_ID, 3))["media_blob_id"]
    blob = await repo.get_blob(blob_id)
    assert blob["mime_type"] == "image/jpeg" and blob["data"] == b"jpegbytes" and blob["size"] == 9


async def test_session_and_attempt_tables(repo):
    now = NOW
    await repo.create_session(
        b"h" * 32, "anon", None, "csrf", now, now + timedelta(hours=1), "10.0.0.1", "ua"
    )
    session = await repo.get_session(b"h" * 32)
    assert (
        session["state"] == "anon"
        and session["last_seen_at"] == now
        and session["csrf_token"] == "csrf"
    )
    await repo.touch_session(b"h" * 32, now + timedelta(minutes=5), now + timedelta(hours=13))
    await repo.set_session_state(b"h" * 32, "authed")
    session = await repo.get_session(b"h" * 32)
    assert session["state"] == "authed" and session["expires_at"] == now + timedelta(hours=13)
    assert await repo.delete_expired_sessions(now + timedelta(days=1)) == 1
    assert await repo.get_session(b"h" * 32) is None

    await repo.record_login_attempt("10.0.0.1", "admin", False)
    await repo.record_login_attempt("10.0.0.1", "admin", True)
    await repo.record_login_attempt("10.0.0.2", "root", False)
    since = now - timedelta(days=1)
    assert await repo.failed_attempts_by_ip("10.0.0.1", since) == 1
    assert await repo.failed_attempts_by_username("admin", since) == 1
    assert await repo.failed_attempts_by_ip("10.0.0.9", since) == 0

    assert await repo.get_totp_counter() is None
    await repo.set_totp_counter(7)
    await repo.set_totp_counter(9)
    assert await repo.get_totp_counter() == 9


async def test_statement_timeout_setting_is_honoured(dsn):
    # Same mechanism app.py uses (server_settings on the pool), with a 100 ms limit so the
    # test proves the server actually cancels long statements without waiting 10 s.
    pool = await asyncpg.create_pool(
        dsn, min_size=1, max_size=1, server_settings={"statement_timeout": "100"}
    )
    try:
        repo = Repository(pool)
        with pytest.raises(asyncpg.QueryCanceledError):
            await repo._fetchval("SELECT pg_sleep(1)")
        assert await repo.ping() is True  # the connection survives a cancelled statement
    finally:
        await pool.close()


async def test_chat_kind_and_hide_bots_filters(repo, dsn):
    bot = make_user(id=9, first_name="Robo", username="robo_bot", bot=True)
    await write(
        dsn,
        rec(1, text="human"),
        rec(2, text="beep", sender=bot),
        DeletionRecord(chat_id=GROUP_ID, message_ids=(1, 2), observed_at=NOW),
    )
    all_rows = await repo.deleted_messages()
    assert {r["id"]: r["sender_is_bot"] for r in all_rows} == {1: False, 2: True}
    no_bots = await repo.deleted_messages(filters=MessageFilters(hide_bots=True))
    assert [r["id"] for r in no_bots] == [1]
    groups = await repo.deleted_messages(filters=MessageFilters(chat_kinds=("groups",)))
    assert {r["id"] for r in groups} == {1, 2}
    assert await repo.deleted_messages(filters=MessageFilters(chat_kinds=("channels",))) == []
    timeline = await repo.chat_messages(GROUP_ID, filters=MessageFilters(hide_bots=True))
    assert [r["id"] for r in timeline] == [1]


async def test_forum_topics(repo, dsn):
    forum = make_supergroup(forum=True)

    def frec(msg_id, **kw):
        msg = make_message(id=msg_id, peer=types.PeerChannel(124), **kw)
        return extract_message(msg, forum, make_user(), max_media_bytes=MAX)

    await write(
        dsn,
        frec(1, text="general"),
        frec(2, text="news", topic=5),
        frec(3, text="reply", topic=5, reply_to=2),
        TopicRecord(GROUP_ID, 5, "News", None, False),
        TopicRecord(GROUP_ID, 5, "News renamed", 7, True),
    )
    assert (await repo.get_chat(GROUP_ID))["is_forum"] is True
    topics = await repo.chat_topics(GROUP_ID)
    assert {t["id"]: (t["title"], t["closed"], t["message_count"]) for t in topics} == {
        1: (None, False, 1),
        5: ("News renamed", True, 2),
    }
    rows = await repo.chat_messages(GROUP_ID, filters=MessageFilters(topic_id=5))
    assert [(r["id"], r["topic_id"], r["topic_title"]) for r in rows] == [
        (3, 5, "News renamed"),
        (2, 5, "News renamed"),
    ]


async def test_deleted_feed_by_chat_kind_merges_chats_newest_first(repo, dsn):
    later = NOW + timedelta(minutes=5)
    await write(
        dsn,
        rec(1, text="a"),
        rec(2, text="b"),
        rec(3, text="c"),
        DeletionRecord(chat_id=GROUP_ID, message_ids=(1, 3), observed_at=NOW),
        DeletionRecord(chat_id=GROUP_ID, message_ids=(2,), observed_at=later),
    )
    kind = MessageFilters(chat_kinds=("groups",))
    assert [r["id"] for r in await repo.deleted_messages(filters=kind)] == [2, 3, 1]
    assert [r["id"] for r in await repo.deleted_messages(filters=kind, limit=1)] == [2, 3]
    page2 = await repo.deleted_messages(filters=kind, before=(NOW, 3))
    assert [r["id"] for r in page2] == [1]


async def test_edited_feed_and_chat_activity(repo, dsn):
    later = NOW + timedelta(minutes=5)
    await write(
        dsn,
        rec(1, text="a"),
        rec(2, text="b"),
        rec(3, text="c"),
        EditRecord(message=rec(1, text="a2"), edited_at=NOW),
        EditRecord(message=rec(3, text="c2"), edited_at=later),
        DeletionRecord(chat_id=GROUP_ID, message_ids=(2,), observed_at=later),
    )
    assert [r["id"] for r in await repo.edited_messages()] == [3, 1]
    by_kind = await repo.edited_messages(filters=MessageFilters(chat_kinds=("groups",)))
    assert [r["id"] for r in by_kind] == [3, 1]
    assert [r["id"] for r in await repo.edited_messages(before=(later, 3))] == [1]
    assert await repo.edited_messages(filters=MessageFilters(chat_kinds=("channels",))) == []

    sent_day = (await repo.get_message(GROUP_ID, 1))["sent_at"]
    rows = await repo.chat_activity(GROUP_ID, sent_day - timedelta(days=1), "UTC")
    assert {(r["kind"], r["day"]): r["n"] for r in rows} == {
        ("sent", sent_day.date()): 3,
        ("deleted", later.date()): 1,
    }
    assert await repo.chat_activity(GROUP_ID, later + timedelta(days=1), "UTC") == []


async def test_chat_timeline_since_window(repo, dsn):
    await write(dsn, rec(1, text="a"), rec(2, text="b"))
    sent = (await repo.get_message(GROUP_ID, 1))["sent_at"]
    inside = MessageFilters(since=sent - timedelta(days=1))
    assert [r["id"] for r in await repo.chat_messages(GROUP_ID, filters=inside)] == [2, 1]
    after = MessageFilters(since=sent + timedelta(days=1))
    assert await repo.chat_messages(GROUP_ID, filters=after) == []


async def test_shared_members(repo, dsn):
    bob = make_user(id=8, first_name="Bob", username="bob")
    bot = make_user(id=9, first_name="Robo", username="robo_bot", bot=True)
    other = make_supergroup(id=555, title="Other")

    def in_other(msg_id, sender):
        msg = make_message(id=msg_id, peer=types.PeerChannel(555))
        return extract_message(msg, other, sender, max_media_bytes=MAX)

    await write(
        dsn,
        rec(1),
        rec(2),
        rec(3, sender=bob),
        rec(4, sender=bot),
        in_other(1, make_user()),
        in_other(2, make_user()),
        in_other(3, bot),
    )
    rows = await repo.shared_members()
    default = make_user()
    assert len(rows) == 2 and {r["user_id"] for r in rows} == {default.id}
    assert {r["chat_id"] for r in rows} == {GROUP_ID, -1000000000555}
    assert rows[0]["first_name"] == default.first_name


async def test_schema_version_is_none_before_any_migration(db, dsn):
    """`db` is a freshly reset database: no schema_migrations table yet."""
    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=1)
    try:
        assert await Repository(pool).schema_version() is None
    finally:
        await pool.close()


async def seed_purge(db):
    """Six blobs (sizes 1..6), same scenario as tests/unit/web/fake_repo.seed_purge_scenario."""
    old = NOW - timedelta(days=3)
    for i in range(1, 7):
        await db.execute(
            "INSERT INTO blobs (id, sha256, mime_type, size, data, created_at) "
            "VALUES ($1, $2, 'image/jpeg', $3, $4, $5)",
            i, hashlib.sha256(bytes([i])).digest(), i, b"x" * i, old,
        )
    await db.execute(
        "INSERT INTO chats (id, type, title, photo_blob_id) VALUES (-1, 'supergroup', 'C', 5)"
    )
    rows = [  # id, sent_at, deleted_at, blob
        (1, old, None, 1),
        (2, old, NOW, 2),
        (3, NOW, None, 3),
        (4, old, None, 2),
    ]
    for mid, sent, deleted, blob in rows:
        await db.execute(
            "INSERT INTO messages (chat_id, id, sent_at, deleted_at, media_type, media_blob_id, "
            "media_meta, raw) VALUES (-1, $1, $2, $3, 'photo', $4, '{\"media_id\": 1}', '{}')",
            mid, sent, deleted, blob,
        )
    await db.execute(
        "INSERT INTO message_edits (chat_id, message_id, edited_at, old_media_blob_id, old_raw) "
        "VALUES (-1, 1, $1, 4, '{}')",
        NOW,
    )
    return NOW - timedelta(hours=24)


async def test_purge_media_keeps_what_must_be_kept(repo, db):
    cutoff = await seed_purge(db)
    assert await repo.maintenance_rights() == {
        "can_purge": True,
        "can_delete_messages": True,
        "can_vacuum": True,
    }
    assert (await repo.storage_stats())["table_bytes"] > 0
    assert await repo.estimate_purge(cutoff, True) == {"blobs": 2, "bytes": 7}

    totals = {"blobs": 0, "bytes": 0, "messages": 0}
    after = 0
    while True:  # limit=1 walks the table batch by batch
        out = await repo.purge_media_batch(cutoff, True, after_id=after, limit=1)
        if out["last_id"] is None:
            break
        after = out["last_id"]
        for k in totals:
            totals[k] += out[k]
    assert totals == {"blobs": 2, "bytes": 7, "messages": 1}

    assert [r["id"] for r in await db.fetch("SELECT id FROM blobs ORDER BY id")] == [2, 3, 4, 5]
    m1 = await db.fetchrow("SELECT media_blob_id, media_meta FROM messages WHERE id = 1")
    assert m1["media_blob_id"] is None and json.loads(m1["media_meta"])["skipped"] == "purged"
    assert await db.fetchval("SELECT media_blob_id FROM messages WHERE id = 4") == 2  # shared blob
    assert await db.fetchval("SELECT media_blob_id FROM messages WHERE id = 2") == 2  # deleted msg


async def test_purge_without_keep_deleted_takes_deleted_media(repo, db):
    cutoff = await seed_purge(db)
    out = await repo.purge_media_batch(cutoff, False)
    assert out["blobs"] == 3 and out["messages"] == 3
    assert [r["id"] for r in await db.fetch("SELECT id FROM blobs ORDER BY id")] == [3, 4, 5]


async def test_vacuum_keeps_remaining_blobs(repo, db):
    await seed_purge(db)
    await repo.vacuum_blobs()
    assert (await repo.get_blob(2))["data"] == b"xx"
    assert await repo._fetchval("SHOW statement_timeout") == "10s"


async def test_purge_sql_rechecks_keep_rules_after_candidates_were_read(repo, db):
    """The recorder can attach a fresh message to a blob, or a message can be deleted, after
    the candidate SELECT. The clear/delete statements must not trust the candidate list."""
    from kodzu_thon.web import repository as r

    cutoff = await seed_purge(db)
    await db.execute("INSERT INTO blobs (id, sha256, mime_type, size, data, created_at) "
                     "VALUES (7, $1, 'image/jpeg', 1, 'x', $2)", hashlib.sha256(b"7").digest(), NOW - timedelta(days=3))
    await db.execute(
        "INSERT INTO messages (chat_id, id, sent_at, media_type, media_blob_id, media_meta, raw) "
        "VALUES (-1, 10, $1, 'photo', 7, '{\"media_id\": 1}', '{}')", NOW)  # fresh message
    ids = [1, 2, 3, 7]  # 2 = deleted message's blob, 3 = recent message's blob, 7 = just attached
    await db.execute(r.PURGE_CLEAR_MESSAGES, ids, "purged", cutoff, True)
    deleted = await db.fetch(r.PURGE_DELETE_BLOBS, ids)
    assert sorted(x["id"] for x in deleted) == [1]
    for mid, blob in ((2, 2), (3, 3), (10, 7)):
        assert await db.fetchval("SELECT media_blob_id FROM messages WHERE id = $1", mid) == blob


# ---- private chats ----------------------------------------------------------

PEER = make_user(id=4242, first_name="Bob", last_name=None, username="bob")
ME = make_user(id=1, first_name="Me", last_name=None, username="me")


def private_rec(msg_id, text="psst", out=False, **kw):
    msg = make_message(id=msg_id, text=text, peer=types.PeerUser(PEER.id), out=out, **kw)
    return extract_message(msg, PEER, ME if out else PEER, max_media_bytes=MAX)


async def test_private_chat_is_stored_and_deleted_without_a_chat_id(repo, dsn):
    await write(
        dsn,
        private_rec(900),
        private_rec(901, out=True),
        DeletionRecord(chat_id=None, message_ids=(900,), observed_at=NOW),
    )
    chat = await repo.get_chat(PEER.id)
    assert chat["type"] == "private" and chat["title"] == "Bob"
    deleted = await repo.deleted_messages(filters=MessageFilters(chat_kinds=("private",)))
    assert [(m["chat_id"], m["id"]) for m in deleted] == [(PEER.id, 900)]
    assert await repo.deleted_messages(filters=MessageFilters(chat_kinds=("groups",))) == []
    both = MessageFilters(chat_kinds=("groups", "private"))
    assert len(await repo.deleted_messages(filters=both)) == 1


async def test_purge_private_history_keeps_recent_deleted_and_edited(repo, db, dsn):
    await write(
        dsn,
        private_rec(1),  # old, untouched: goes
        private_rec(2),  # old, deleted in Telegram: stays
        private_rec(3),  # old, edited: stays
        private_rec(4),  # recent: stays
        rec(5),  # old, but in a group: stays
        EditRecord(message=private_rec(3, text="changed"), edited_at=NOW),
        DeletionRecord(chat_id=None, message_ids=(2,), observed_at=NOW),
    )
    old = NOW - timedelta(days=3)
    await db.execute("UPDATE messages SET sent_at = $1 WHERE id <> 4", old)
    assert await repo.purge_private_history(NOW - timedelta(hours=24)) == 1
    rows = await db.fetch("SELECT chat_id, id FROM messages ORDER BY id")
    assert [(r["chat_id"], r["id"]) for r in rows] == [
        (PEER.id, 2),
        (PEER.id, 3),
        (PEER.id, 4),
        (GROUP_ID, 5),
    ]
    assert await repo.purge_private_history(NOW - timedelta(hours=24)) == 0


async def test_clear_chat_history_takes_messages_edits_and_unshared_media(repo, db, dsn):
    def blob(msg_id, chat_id, data):
        return BlobRecord(
            target=MessageTarget(chat_id, msg_id, 1000 + msg_id),
            sha256=hashlib.sha256(data).digest(),
            mime_type="image/jpeg",
            data=data,
        )

    await write(
        dsn,
        private_rec(1, media=make_photo_media(photo_id=1001)),
        private_rec(2, media=make_photo_media(photo_id=1002)),
        rec(3, media=make_photo_media(photo_id=1003)),
        blob(1, PEER.id, b"only-private"),
        blob(2, PEER.id, b"shared"),
        blob(3, GROUP_ID, b"shared"),  # same bytes: one blob used by both chats
        EditRecord(message=private_rec(1, text="changed"), edited_at=NOW),
        DeletionRecord(chat_id=None, message_ids=(2,), observed_at=NOW),
    )
    assert await db.fetchval("SELECT count(*) FROM blobs") == 2
    assert (await repo.maintenance_rights())["can_delete_messages"] is True
    assert await repo.clear_chat_history(GROUP_ID) is None  # not a private chat
    assert await repo.clear_chat_history(PEER.id) == {"messages": 2, "blobs": 1}
    assert await db.fetchval("SELECT count(*) FROM messages") == 1
    assert await db.fetchval("SELECT count(*) FROM message_edits") == 0
    assert await db.fetchval("SELECT count(*) FROM blobs") == 1
    assert (await repo.get_chat(PEER.id))["type"] == "private"  # the chat row stays
    assert await repo.clear_chat_history(PEER.id) == {"messages": 0, "blobs": 0}


async def test_storage_stats_and_graph_with_private_chats(repo, db, dsn):
    other = make_supergroup(id=555, title="Other")
    in_other = extract_message(
        make_message(id=1, peer=types.PeerChannel(555)), other, PEER, max_media_bytes=MAX
    )
    await write(dsn, rec(1, sender=PEER), private_rec(2), private_rec(3))
    # Bob wrote in one group and in his private chat: not shared between two places.
    assert await repo.shared_members() == []
    await write(dsn, in_other)
    assert {r["chat_id"] for r in await repo.shared_members()} == {GROUP_ID, -1000000000555}
    await db.execute("ANALYZE messages")
    stats = await repo.storage_stats()
    assert stats["message_count"] == 4 and stats["database_bytes"] > stats["table_bytes"] > 0
