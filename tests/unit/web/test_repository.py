from datetime import UTC, datetime

import asyncpg
import pytest

from kodzu_thon.web import repository as repo_mod
from kodzu_thon.web.repository import MessageFilters, Repository
from tests.fakes import FakeConn, FakePool, fail_once

NOW = datetime(2026, 9, 13, 12, 0, tzinfo=UTC)


def make_repo(conn: FakeConn) -> Repository:
    return Repository(FakePool(conn))


async def test_chat_messages_default_query_fetches_limit_plus_one():
    conn = FakeConn(fetch_results=[[]])
    await make_repo(conn).chat_messages(-100, limit=100)
    sql, args = conn.calls[-1]
    assert sql.startswith(repo_mod.MESSAGE_SELECT)
    assert "WHERE m.chat_id = $1" in sql and "ORDER BY m.id DESC LIMIT $2" in sql
    assert args == (-100, 101)


async def test_chat_messages_applies_keyset_and_every_filter():
    conn = FakeConn(fetch_results=[[]])
    filters = MessageFilters(
        q="50%",
        chat_id=-200,
        sender_id=7,
        deleted_only=True,
        edited_only=True,
        since=NOW,
        until=NOW,
    )
    await make_repo(conn).chat_messages(-100, before_id=500, limit=10, filters=filters)
    sql, args = conn.calls[-1]
    assert "m.id < $2" in sql
    assert "m.chat_id = $3" in sql
    assert "m.deleted_at IS NOT NULL" in sql and "m.edit_count > 0" in sql
    assert "m.sender_user_id = $4" in sql
    assert "m.text ILIKE '%' || $5 || '%' ESCAPE '\\'" in sql
    assert "m.sent_at >= $6" in sql and "m.sent_at < $7" in sql
    assert "s.sent_at >= $8 ORDER BY s.sent_at, s.id LIMIT 1" in sql and sql.endswith("LIMIT $9")
    assert args == (-100, 500, -200, 7, "50\\%", NOW, NOW, NOW, 11)


async def test_deleted_messages_filters_by_chat_id():
    conn = FakeConn(fetch_results=[[]])
    await make_repo(conn).deleted_messages(filters=MessageFilters(chat_id=-200))
    sql, args = conn.calls[-1]
    assert "m.chat_id = $1" in sql
    assert args == (-200, 101)


async def test_message_rows_parse_jsonb_columns():
    row = {"id": 1, "chat_id": -1, "media_meta": '{"media_id": 5}', "grouped_id": None}
    conn = FakeConn(fetch_results=[[row]])
    rows = await make_repo(conn).chat_messages(-1)
    assert rows[0]["media_meta"] == {"media_id": 5}


async def test_get_message_includes_raw_and_parses_it():
    conn = FakeConn(
        fetchrow_results=[{"id": 1, "chat_id": -1, "media_meta": None, "raw": '{"_": "Message"}'}]
    )
    msg = await make_repo(conn).get_message(-1, 1)
    sql, args = conn.calls[-1]
    assert "m.raw" in sql and args == (-1, 1)
    assert msg["raw"] == {"_": "Message"}


async def test_get_message_missing_returns_none():
    conn = FakeConn(fetchrow_results=[None])
    assert await make_repo(conn).get_message(-1, 1) is None


async def test_deleted_messages_keyset_on_deleted_at():
    conn = FakeConn(fetch_results=[[]])
    await make_repo(conn).deleted_messages(before=(NOW, 9), limit=5)
    sql, args = conn.calls[-1]
    assert "m.deleted_at IS NOT NULL" in sql
    assert "(m.deleted_at, m.id) < ($1, $2)" in sql
    assert "ORDER BY m.deleted_at DESC, m.id DESC LIMIT $3" in sql
    assert args == (NOW, 9, 6)


async def test_feed_query_picks_page_keys_before_joining_display_columns():
    conn = FakeConn(fetch_results=[[]])
    await make_repo(conn).deleted_messages(filters=MessageFilters(hide_bots=True))
    sql, args = conn.calls[-1]
    page, outer = sql.split(") SELECT ", 1)
    assert page.startswith("WITH page AS MATERIALIZED (SELECT m.chat_id, m.id FROM messages m")
    assert "LEFT JOIN users u" in page and "u.is_bot IS NOT TRUE" in page
    assert "LIMIT $1" in page and "LEFT JOIN messages r" not in page
    # page drives the display joins: it must be first in FROM (join_collapse_limit)
    assert "FROM page p JOIN messages m ON m.chat_id = p.chat_id AND m.id = p.id" in outer
    assert "LEFT JOIN messages r" in outer
    assert outer.endswith("ORDER BY m.deleted_at DESC, m.id DESC")
    assert args == (101,)


async def test_deleted_feed_by_chat_kind_reads_each_chat_off_the_per_chat_index():
    """A global walk of the deleted index filtered by chat type times out when that type is
    rare; the page must instead be the merged per-chat tops (messages_deleted_by_chat_idx)."""
    conn = FakeConn(fetch_results=[[]])
    await make_repo(conn).deleted_messages(
        before=(NOW, 9), filters=MessageFilters(chat_kinds=("channels",), hide_bots=True)
    )
    sql, args = conn.calls[-1]
    page = sql.split(") SELECT ", 1)[0]
    assert page.startswith(
        "WITH page AS MATERIALIZED (SELECT m.chat_id, m.id FROM chats c CROSS JOIN LATERAL ("
        "SELECT m.chat_id, m.id, m.deleted_at FROM messages m "
        "LEFT JOIN users u ON u.id = m.sender_user_id "
        "WHERE m.chat_id = c.id AND m.deleted_at IS NOT NULL AND (m.deleted_at, m.id) < ($1, $2) "
        "AND u.is_bot IS NOT TRUE ORDER BY m.deleted_at DESC, m.id DESC LIMIT $4) m "
        "WHERE c.type = ANY($3::text[]) ORDER BY m.deleted_at DESC, m.id DESC LIMIT $4"
    )
    assert args == (NOW, 9, ["channel"], 101)


async def test_search_by_chat_kind_keeps_the_plain_join():
    conn = FakeConn(fetch_results=[[]])
    await make_repo(conn).search_messages(filters=MessageFilters(q="x", chat_kinds=("groups",)))
    page = conn.calls[-1][0].split(") SELECT ", 1)[0]
    assert "FROM messages m JOIN chats c ON c.id = m.chat_id WHERE" in page
    assert "LATERAL" not in page


async def test_feed_page_query_skips_joins_no_filter_needs():
    conn = FakeConn(fetch_results=[[]])
    await make_repo(conn).deleted_messages()
    page = conn.calls[-1][0].split(") SELECT ", 1)[0]
    assert "FROM messages m WHERE m.deleted_at IS NOT NULL ORDER BY" in page


def test_feed_query_falls_back_to_true_when_no_clauses_apply():
    """No caller hits this today (search_messages requires filters.q, and the other feed
    callers always pass a non-empty base_clauses), but _feed_query must not degrade to the
    syntax error `WHERE  ORDER BY ...` if a future caller ever does."""
    sql, params = repo_mod._feed_query(
        [],
        [],
        keyset_columns=("m.sent_at", "m.id"),
        before=None,
        limit=10,
        filters=MessageFilters(),
    )
    assert "WHERE true ORDER" in sql
    assert "WHERE  ORDER" not in sql
    assert params == [11]


async def test_search_messages_requires_q_and_keysets_on_sent_at():
    conn = FakeConn(fetch_results=[[]])
    repo = make_repo(conn)
    with pytest.raises(ValueError, match=r"filters\.q"):
        await repo.search_messages(filters=MessageFilters())
    await repo.search_messages(before=(NOW, 3), limit=2, filters=MessageFilters(q="hi"))
    sql, args = conn.calls[-1]
    assert "(m.sent_at, m.id) < ($1, $2)" in sql
    assert "m.text ILIKE '%' || $3 || '%' ESCAPE '\\'" in sql
    assert "ORDER BY m.sent_at DESC, m.id DESC LIMIT $4" in sql
    assert args == (NOW, 3, "hi", 3)


async def test_user_messages_and_aggregates():
    conn = FakeConn(fetch_results=[[], [], []], fetchrow_results=[{"id": 7}])
    repo = make_repo(conn)
    assert await repo.get_user(7) == {"id": 7}
    await repo.user_name_history(7)
    await repo.user_chats(7)
    await repo.user_messages(7, before=(NOW, 1), limit=1)
    sqls = conn.sqls()
    assert "FROM users WHERE id = $1" in sqls[0]
    assert "FROM user_name_history WHERE user_id = $1 ORDER BY seen_at DESC, id DESC" in sqls[1]
    assert "WHERE sender_user_id = $1 GROUP BY chat_id" in sqls[2]
    assert "m.sender_user_id = $1" in sqls[3] and "(m.sent_at, m.id) < ($2, $3)" in sqls[3]
    assert conn.calls[-1][1] == (7, NOW, 1, 2)


async def test_chats_and_blob_queries():
    conn = FakeConn(
        fetch_results=[[{"id": -1}]], fetchrow_results=[{"id": -1}, {"id": 3, "data": b"x"}]
    )
    repo = make_repo(conn)
    assert await repo.list_chats() == [{"id": -1}]
    assert "ORDER BY last_message_at DESC NULLS LAST" in conn.sqls()[0]
    assert await repo.get_chat(-1) == {"id": -1}
    assert await repo.get_blob(3) == {"id": 3, "data": b"x"}
    assert conn.calls[-1][1] == (3,)


async def test_meta_queries():
    conn = FakeConn(fetchval_results=[1, 1])
    repo = make_repo(conn)
    assert await repo.ping() is True
    assert await repo.schema_version() == 1
    assert conn.sqls() == ["SELECT 1", "SELECT max(version) FROM schema_migrations"]


async def test_ping_returns_false_on_error():
    conn = FakeConn(fail_on=lambda sql, args: OSError("down") if sql == "SELECT 1" else None)
    assert await make_repo(conn).ping() is False


async def test_session_statements():
    conn = FakeConn(fetchrow_results=[{"token_hash": b"h"}])
    repo = make_repo(conn)
    assert await repo.get_session(b"h") == {"token_hash": b"h"}
    await repo.create_session(b"h", "anon", None, "csrf", NOW, NOW, "127.0.0.1", "ua")
    await repo.touch_session(b"h", NOW, NOW)
    await repo.set_session_state(b"h", "authed")
    await repo.delete_session(b"h")
    sqls = conn.sqls()
    assert "FROM web_sessions WHERE token_hash = $1" in sqls[0]
    assert sqls[1].startswith("INSERT INTO web_sessions")
    assert conn.calls[1][1] == (b"h", "anon", None, "csrf", NOW, NOW, NOW, "127.0.0.1", "ua")
    assert "SET last_seen_at = $2, expires_at = $3" in sqls[2]
    assert "SET state = $2" in sqls[3]
    assert sqls[4] == "DELETE FROM web_sessions WHERE token_hash = $1"


async def test_delete_expired_sessions_parses_count():
    conn = FakeConn()
    conn.execute = _execute_returning(conn, "DELETE 3")
    assert await make_repo(conn).delete_expired_sessions(NOW) == 3
    assert conn.calls[-1] == ("DELETE FROM web_sessions WHERE expires_at <= $1", (NOW,))


def _execute_returning(conn, status):
    async def execute(sql, *args):
        conn.calls.append((sql, args))
        return status

    return execute


async def test_login_attempt_statements():
    conn = FakeConn(fetchval_results=[2, 5])
    repo = make_repo(conn)
    await repo.record_login_attempt("10.0.0.1", "admin", False)
    assert await repo.failed_attempts_by_ip("10.0.0.1", NOW) == 2
    assert await repo.failed_attempts_by_username("admin", NOW) == 5
    sqls = conn.sqls()
    assert sqls[0].startswith("INSERT INTO web_login_attempts")
    assert "WHERE ip = $1 AND success = false AND attempted_at >= $2" in sqls[1]
    assert "WHERE username = $1 AND success = false AND attempted_at >= $2" in sqls[2]


async def test_totp_counter_statements():
    conn = FakeConn(fetchval_results=[None])
    repo = make_repo(conn)
    assert await repo.get_totp_counter() is None
    await repo.set_totp_counter(42)
    assert "ON CONFLICT (id) DO UPDATE SET last_counter = EXCLUDED.last_counter" in conn.sqls()[1]
    assert conn.calls[-1][1] == (42,)


async def test_close_closes_pool():
    conn = FakeConn()
    pool = FakePool(conn)
    await Repository(pool).close()
    assert pool.closed is True


async def test_chat_kind_and_hide_bots_filters():
    conn = FakeConn(fetch_results=[[]])
    await make_repo(conn).deleted_messages(
        filters=MessageFilters(chat_kinds=("groups",), hide_bots=True)
    )
    sql, args = conn.calls[-1]
    assert "c.type = ANY($1::text[])" in sql and "u.is_bot IS NOT TRUE" in sql
    assert args == (["group", "supergroup"], 101)


async def test_message_select_exposes_sender_is_bot():
    assert "u.is_bot AS sender_is_bot" in repo_mod.MESSAGE_SELECT


async def test_topic_filter_and_topic_join():
    conn = FakeConn(fetch_results=[[]])
    await make_repo(conn).chat_messages(-100, filters=MessageFilters(topic_id=5))
    sql, args = conn.calls[-1]
    assert "m.topic_id = $2" in sql and args == (-100, 5, 101)
    assert "LEFT JOIN forum_topics ft ON ft.chat_id = m.chat_id AND ft.id = m.topic_id" in sql
    assert "ft.title AS topic_title" in sql


async def test_chat_topics_query():
    conn = FakeConn(fetch_results=[[{"id": 1, "title": None}]])
    assert await make_repo(conn).chat_topics(-100) == [{"id": 1, "title": None}]
    assert conn.calls[-1] == (repo_mod.CHAT_TOPICS, (-100,))


def test_chat_topics_query_is_covered_by_topic_index():
    # messages_topic_idx is (chat_id, topic_id, id): touching any other messages column
    # (e.g. sent_at) forces a heap fetch per message and times out on large forums.
    inner = repo_mod.CHAT_TOPICS.split("FROM (")[1].split(") t ")[0]
    assert "sent_at" not in inner
    assert "max(id)" in inner


async def test_edited_messages_query():
    conn = FakeConn(fetch_results=[[]])
    await make_repo(conn).edited_messages(before=(NOW, 9), limit=5)
    sql, args = conn.calls[-1]
    assert "m.edit_count > 0 AND m.edited_at IS NOT NULL" in sql
    assert "(m.edited_at, m.id) < ($1, $2)" in sql
    assert sql.endswith("ORDER BY m.edited_at DESC, m.id DESC")
    assert args == (NOW, 9, 6)
    await make_repo(conn := FakeConn(fetch_results=[[]])).edited_messages(
        filters=MessageFilters(chat_kinds=("groups",))
    )
    assert "CROSS JOIN LATERAL" in conn.calls[-1][0]  # messages_edited_by_chat_idx


async def test_chat_activity_query():
    conn = FakeConn(fetch_results=[[{"kind": "sent", "day": NOW.date(), "n": 3}]])
    rows = await make_repo(conn).chat_activity(-100, NOW, "Europe/Warsaw")
    assert rows == [{"kind": "sent", "day": NOW.date(), "n": 3}]
    assert conn.calls[-1] == (repo_mod.CHAT_ACTIVITY, (-100, NOW, "Europe/Warsaw"))


async def test_chat_messages_since_floors_the_id_walk():
    """With `since`, the newest-first primary-key walk must stop at the first message of the
    window instead of running to the chat's first message when the window is nearly empty."""
    conn = FakeConn(fetch_results=[[]])
    await make_repo(conn).chat_messages(-100, filters=MessageFilters(since=NOW))
    sql, args = conn.calls[-1]
    assert "m.sent_at >= $2" in sql
    assert (
        "m.id >= coalesce((SELECT s.id FROM messages s WHERE s.chat_id = $1 "
        "AND s.sent_at >= $3 ORDER BY s.sent_at, s.id LIMIT 1), 9223372036854775807)"
    ) in sql
    assert args == (-100, NOW, NOW, 101)
    await make_repo(conn).chat_messages(-100)
    assert "coalesce(" not in conn.calls[-1][0]


async def test_shared_members_query():
    row = {"user_id": 7, "chat_id": -1, "first_name": "A", "last_name": None, "username": None}
    conn = FakeConn(fetch_results=[[row]])
    assert await make_repo(conn).shared_members() == [row]
    # too slow for the request timeout on a large archive, so it runs without one
    assert conn.sqls() == [
        "BEGIN",
        "SET LOCAL statement_timeout = 0",
        repo_mod.SHARED_MEMBERS,
        "COMMIT",
    ]
    sql = repo_mod.SHARED_MEMBERS
    # hops between distinct (user, chat) pairs instead of reading every message
    assert "(sender_user_id, chat_id) > (p.sender_user_id, p.chat_id)" in sql
    assert "HAVING count(*) >= 2" in sql and "NOT u.is_bot AND NOT u.is_self" in sql
    assert "c.type <> 'private'" in sql  # a private chat is not a shared place


async def test_purge_batch_clears_messages_then_deletes_in_one_transaction():
    cands = [{"id": 5, "size": 10}, {"id": 9, "size": 30}]
    conn = FakeConn(fetch_results=[cands, cands])
    out = await make_repo(conn).purge_media_batch(NOW, True, after_id=3, limit=2)
    assert conn.sqls() == [
        "BEGIN",
        "SET LOCAL statement_timeout = 0",
        repo_mod.PURGE_CANDIDATES,
        repo_mod.PURGE_CLEAR_MESSAGES,
        repo_mod.PURGE_DELETE_BLOBS,
        "COMMIT",
    ]
    assert conn.args_for(repo_mod.PURGE_CANDIDATES) == [(NOW, True, 3, 2)]
    assert conn.args_for(repo_mod.PURGE_CLEAR_MESSAGES) == [([5, 9], "purged", NOW, True)]
    assert out["last_id"] == 9 and out["blobs"] == 2 and out["bytes"] == 40


async def test_purge_batch_with_no_candidates_reports_done():
    conn = FakeConn(fetch_results=[[]])
    out = await make_repo(conn).purge_media_batch(NOW, True)
    assert out == {"last_id": None, "blobs": 0, "bytes": 0, "messages": 0}
    assert repo_mod.PURGE_DELETE_BLOBS not in conn.sqls()


async def test_purge_batch_skips_a_batch_that_races_with_the_recorder():
    conn = FakeConn(
        fetch_results=[[{"id": 5, "size": 10}], []],
        fail_on=fail_once(repo_mod.PURGE_DELETE_BLOBS, asyncpg.ForeignKeyViolationError("fk")),
    )
    out = await make_repo(conn).purge_media_batch(NOW, True)
    assert out == {"last_id": 5, "blobs": 0, "bytes": 0, "messages": 0}
    assert conn.sqls()[-1] == "ROLLBACK"


async def test_vacuum_lifts_and_restores_the_statement_timeout():
    conn = FakeConn()
    await make_repo(conn).vacuum_blobs()
    assert conn.sqls() == ["SET statement_timeout = 0", "VACUUM FULL blobs", "RESET statement_timeout"]


async def test_estimate_returns_none_on_statement_timeout():
    def boom(sql, args):
        return asyncpg.QueryCanceledError("timeout")

    conn = FakeConn(fail_on=boom)
    assert await make_repo(conn).estimate_purge(NOW, True) is None


async def test_maintenance_rights_and_stats_pass_rows_through():
    conn = FakeConn(
        fetchrow_results=[
            {"can_purge": True, "can_delete_messages": True, "can_vacuum": False},
            {"table_bytes": 7, "blob_count": 3, "database_bytes": 90, "message_count": 12},
        ]
    )
    repo = make_repo(conn)
    assert await repo.maintenance_rights() == {
        "can_purge": True,
        "can_delete_messages": True,
        "can_vacuum": False,
    }
    assert await repo.storage_stats() == {
        "table_bytes": 7,
        "blob_count": 3,
        "database_bytes": 90,
        "message_count": 12,
    }
    assert "pg_database_size(current_database())" in repo_mod.STORAGE_STATS


async def test_purge_private_history_deletes_only_untouched_private_messages():
    conn = FakeConn(execute_results={repo_mod.PURGE_PRIVATE_HISTORY: "DELETE 12"})
    assert await make_repo(conn).purge_private_history(NOW) == 12
    assert conn.sqls() == [
        "BEGIN",
        "SET LOCAL statement_timeout = 0",
        repo_mod.PURGE_PRIVATE_HISTORY,
        "COMMIT",
    ]
    assert conn.args_for(repo_mod.PURGE_PRIVATE_HISTORY) == [(NOW,)]
    sql = repo_mod.PURGE_PRIVATE_HISTORY
    assert "c.type = 'private'" in sql and "m.sent_at < $1" in sql
    assert "m.deleted_at IS NULL AND m.edit_count = 0" in sql


async def test_clear_chat_history_removes_edits_messages_and_orphaned_media():
    conn = FakeConn(
        fetchval_results=[1],
        fetch_results=[[{"id": 5}, {"id": 9}], [{"id": 5, "size": 10}]],
        execute_results={repo_mod.DELETE_CHAT_MESSAGES: "DELETE 3"},
    )
    out = await make_repo(conn).clear_chat_history(77)
    assert out == {"messages": 3, "blobs": 1}
    assert conn.sqls() == [
        "BEGIN",
        "SET LOCAL statement_timeout = 0",
        repo_mod.LOCK_PRIVATE_CHAT,
        repo_mod.CHAT_BLOB_IDS,
        repo_mod.DELETE_CHAT_EDITS,
        repo_mod.DELETE_CHAT_MESSAGES,
        repo_mod.PURGE_DELETE_BLOBS,
        "COMMIT",
    ]
    assert conn.args_for(repo_mod.PURGE_DELETE_BLOBS) == [([5, 9],)]


async def test_clear_chat_history_refuses_a_chat_that_is_not_private():
    conn = FakeConn(fetchval_results=[None])
    assert await make_repo(conn).clear_chat_history(-100) is None
    assert repo_mod.DELETE_CHAT_MESSAGES not in conn.sqls()
    assert "type = 'private' FOR UPDATE" in repo_mod.LOCK_PRIVATE_CHAT


async def test_purge_batch_counts_only_blobs_the_delete_actually_removed():
    cands = [{"id": 5, "size": 10}, {"id": 9, "size": 30}]
    conn = FakeConn(fetch_results=[cands, [{"id": 5, "size": 10}]])  # 9 got re-referenced
    out = await make_repo(conn).purge_media_batch(NOW, True)
    assert out["last_id"] == 9 and out["blobs"] == 1 and out["bytes"] == 10
