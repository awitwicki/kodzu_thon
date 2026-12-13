"""Every SQL statement the web viewer runs. Parameterized asyncpg only; rows come
back as plain dicts with JSONB columns decoded, so templates and the test fake
see identical shapes."""

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import asyncpg

from kodzu_thon.web.textfmt import escape_like

PAGE_SIZE = 100
MAX_PAGE_SIZE = 200


@dataclass(frozen=True)
class MessageFilters:
    q: str | None = None
    chat_id: int | None = None
    sender_id: int | None = None
    deleted_only: bool = False
    edited_only: bool = False
    since: datetime | None = None
    until: datetime | None = None
    chat_kinds: tuple[str, ...] | None = None  # None = all, else keys of CHAT_KINDS
    topic_id: int | None = None
    hide_bots: bool = False


MAX_BIGINT = 9223372036854775807

# Chat-type groups the deleted/edited feed can be narrowed to.
CHAT_KINDS: dict[str, tuple[str, ...]] = {
    "groups": ("group", "supergroup"),
    "channels": ("channel",),
    "private": ("private",),
}


MESSAGE_COLUMNS = """
SELECT m.chat_id, m.id, m.sender_user_id, m.sender_chat_id, m.is_outgoing, m.sent_at, m.text,
       m.reply_to_msg_id, m.grouped_id, m.fwd_from_user_id, m.fwd_from_chat_id, m.fwd_from_name,
       m.fwd_date, m.media_type, m.media_size, m.media_meta, m.media_blob_id, m.edited_at,
       m.edit_count, m.deleted_at, m.topic_id,
       c.title AS chat_title, c.type AS chat_type, ft.title AS topic_title,
       u.first_name AS sender_first_name, u.last_name AS sender_last_name,
       u.username AS sender_username, u.photo_blob_id AS sender_photo_blob_id,
       u.is_bot AS sender_is_bot,
       sc.title AS sender_chat_title, sc.photo_blob_id AS sender_chat_photo_blob_id,
       r.text AS reply_text, ru.first_name AS reply_first_name, ru.last_name AS reply_last_name,
       rsc.title AS reply_chat_title,
       fu.first_name AS fwd_first_name, fu.last_name AS fwd_last_name, fc.title AS fwd_chat_title
""".strip()

MESSAGE_JOINS = """
JOIN chats c ON c.id = m.chat_id
LEFT JOIN forum_topics ft ON ft.chat_id = m.chat_id AND ft.id = m.topic_id
LEFT JOIN users u ON u.id = m.sender_user_id
LEFT JOIN chats sc ON sc.id = m.sender_chat_id
LEFT JOIN messages r ON r.chat_id = m.chat_id AND r.id = m.reply_to_msg_id
LEFT JOIN users ru ON ru.id = r.sender_user_id
LEFT JOIN chats rsc ON rsc.id = r.sender_chat_id
LEFT JOIN users fu ON fu.id = m.fwd_from_user_id
LEFT JOIN chats fc ON fc.id = m.fwd_from_chat_id
""".strip()

MESSAGE_SELECT = f"{MESSAGE_COLUMNS}\nFROM messages m\n{MESSAGE_JOINS}"

MESSAGE_SELECT_WITH_RAW = MESSAGE_SELECT.replace(
    "m.edit_count, m.deleted_at,", "m.edit_count, m.deleted_at, m.raw,", 1
)

LIST_CHATS = (
    "SELECT id, type, title, username, photo_blob_id, first_seen_at, last_message_at, is_forum "
    "FROM chats ORDER BY last_message_at DESC NULLS LAST, id"
)
GET_CHAT = (
    "SELECT id, type, title, username, photo_blob_id, first_seen_at, last_message_at, is_forum "
    "FROM chats WHERE id = $1"
)
# Topics are ordered by their newest message id (ids grow with time inside a chat), not
# max(sent_at): everything the aggregate needs is then in messages_topic_idx, so it runs as
# an index-only scan instead of fetching every message row of the forum from the heap.
CHAT_TOPICS = (
    "SELECT t.topic_id AS id, ft.title, coalesce(ft.closed, false) AS closed, "
    "t.message_count, t.last_message_id FROM ("
    "SELECT topic_id, count(*) AS message_count, max(id) AS last_message_id "
    "FROM messages WHERE chat_id = $1 AND topic_id IS NOT NULL GROUP BY topic_id) t "
    "LEFT JOIN forum_topics ft ON ft.chat_id = $1 AND ft.id = t.topic_id "
    "ORDER BY t.last_message_id DESC, t.topic_id"
)
# Per-day counts for the chat page's activity chart. Both halves are index-only scans:
# messages_chat_sent_idx and messages_deleted_by_chat_idx.
CHAT_ACTIVITY = (
    "SELECT 'sent' AS kind, (sent_at AT TIME ZONE $3)::date AS day, count(*) AS n "
    "FROM messages WHERE chat_id = $1 AND sent_at >= $2 GROUP BY 2 "
    "UNION ALL "
    "SELECT 'deleted', (deleted_at AT TIME ZONE $3)::date, count(*) "
    "FROM messages WHERE chat_id = $1 AND deleted_at IS NOT NULL AND deleted_at >= $2 GROUP BY 2"
)
# People who wrote in two or more chats, one row per (person, chat). `pairs` is a loose
# index scan: it hops through the distinct (sender_user_id, chat_id) values of
# messages_sender_chat_idx one probe at a time, so the cost follows the number of
# memberships, not the number of messages. Bots, the account owner and private chats (which
# are not a place people share) are left out.
SHARED_MEMBERS = """
WITH RECURSIVE pairs AS (
  (SELECT sender_user_id, chat_id FROM messages WHERE sender_user_id IS NOT NULL
   ORDER BY sender_user_id, chat_id LIMIT 1)
  UNION ALL
  SELECT n.sender_user_id, n.chat_id FROM pairs p CROSS JOIN LATERAL (
    SELECT sender_user_id, chat_id FROM messages
    WHERE sender_user_id IS NOT NULL
      AND (sender_user_id, chat_id) > (p.sender_user_id, p.chat_id)
    ORDER BY sender_user_id, chat_id LIMIT 1) n
), memberships AS (
  SELECT p.sender_user_id, p.chat_id FROM pairs p JOIN chats c ON c.id = p.chat_id
  WHERE c.type <> 'private'
), shared AS (
  SELECT sender_user_id FROM memberships GROUP BY sender_user_id HAVING count(*) >= 2
)
SELECT p.sender_user_id AS user_id, p.chat_id, u.first_name, u.last_name, u.username
FROM memberships p JOIN shared s USING (sender_user_id) JOIN users u ON u.id = p.sender_user_id
WHERE NOT u.is_bot AND NOT u.is_self
ORDER BY p.sender_user_id, p.chat_id
""".strip()
GET_USER = (
    "SELECT id, first_name, last_name, username, is_bot, is_self, photo_blob_id, "
    "first_seen_at, last_seen_at FROM users WHERE id = $1"
)
USER_NAME_HISTORY = (
    "SELECT first_name, last_name, username, seen_at "
    "FROM user_name_history WHERE user_id = $1 ORDER BY seen_at DESC, id DESC"
)
USER_CHATS = (
    "SELECT c.id, c.title, c.type, s.message_count FROM ("
    "SELECT chat_id, count(*) AS message_count FROM messages WHERE sender_user_id = $1 "
    "GROUP BY chat_id) s JOIN chats c ON c.id = s.chat_id "
    "ORDER BY s.message_count DESC, c.id"
)
MESSAGE_EDITS = (
    "SELECT id, edited_at, old_text, old_media_blob_id, old_raw "
    "FROM message_edits WHERE chat_id = $1 AND message_id = $2 ORDER BY edited_at, id"
)
GET_BLOB = "SELECT id, mime_type, size, data FROM blobs WHERE id = $1"
PURGE_BATCH = 200
PURGED_REASON = "purged"

# $1 = cutoff, $2 = keep media of messages deleted in Telegram. A blob is purgeable when
# nothing that must be kept still points at it (profile photos and edit history never go).
_PURGEABLE = """
b.created_at < $1
AND NOT EXISTS (SELECT 1 FROM messages m WHERE m.media_blob_id = b.id
                AND (m.sent_at >= $1 OR ($2::boolean AND m.deleted_at IS NOT NULL)))
AND NOT EXISTS (SELECT 1 FROM message_edits e WHERE e.old_media_blob_id = b.id)
AND NOT EXISTS (SELECT 1 FROM users u WHERE u.photo_blob_id = b.id)
AND NOT EXISTS (SELECT 1 FROM chats c WHERE c.photo_blob_id = b.id)
"""
MAINTENANCE_RIGHTS = """
SELECT has_table_privilege('blobs', 'DELETE') AND has_table_privilege('messages', 'UPDATE')
         AS can_purge,
       has_table_privilege('messages', 'DELETE') AND has_table_privilege('message_edits', 'DELETE')
         AND has_table_privilege('blobs', 'DELETE') AS can_delete_messages,
       pg_has_role(c.relowner, 'USAGE') AS can_vacuum
FROM pg_class c WHERE c.oid = 'blobs'::regclass
"""
# Row counts are the planner's estimates (pg_class.reltuples): free to read, while an exact
# count(*) of messages would scan the table.
STORAGE_STATS = """
SELECT pg_total_relation_size('blobs') AS table_bytes,
       greatest(c.reltuples, 0)::bigint AS blob_count,
       pg_database_size(current_database()) AS database_bytes,
       (SELECT greatest(m.reltuples, 0)::bigint FROM pg_class m
        WHERE m.oid = 'messages'::regclass) AS message_count
FROM pg_class c WHERE c.oid = 'blobs'::regclass
"""
ESTIMATE_PURGE = (
    "SELECT count(*) AS blobs, coalesce(sum(b.size), 0)::bigint AS bytes "
    f"FROM blobs b WHERE {_PURGEABLE}"
)
PURGE_CANDIDATES = (
    f"SELECT b.id, b.size FROM blobs b WHERE b.id > $3 AND {_PURGEABLE} ORDER BY b.id LIMIT $4"
)
# The candidate list was read a moment ago; the recorder may have attached a fresh message to
# one of these blobs, or a message may have been deleted, since. So the clear step repeats the
# keep rules ($3 cutoff, $4 keep-deleted) and the delete step only takes blobs that nothing
# references any more.
PURGE_CLEAR_MESSAGES = """
UPDATE messages SET media_blob_id = NULL,
  media_meta = jsonb_set(coalesce(media_meta, '{}'::jsonb), '{skipped}', to_jsonb($2::text))
WHERE media_blob_id = ANY($1::bigint[]) AND sent_at < $3
  AND NOT ($4::boolean AND deleted_at IS NOT NULL)
"""
PURGE_DELETE_BLOBS = """
DELETE FROM blobs b WHERE b.id = ANY($1::bigint[])
AND NOT EXISTS (SELECT 1 FROM messages m WHERE m.media_blob_id = b.id)
AND NOT EXISTS (SELECT 1 FROM message_edits e WHERE e.old_media_blob_id = b.id)
AND NOT EXISTS (SELECT 1 FROM users u WHERE u.photo_blob_id = b.id)
AND NOT EXISTS (SELECT 1 FROM chats c WHERE c.photo_blob_id = b.id)
RETURNING b.id, b.size
"""
# Private chats keep one day of history: older messages go unless they were deleted in
# Telegram or edited (those are what the archive is for). $1 = cutoff. Their media is left
# to the media purge, which runs right after and finds the blobs unreferenced.
PURGE_PRIVATE_HISTORY = """
DELETE FROM messages m USING chats c
WHERE c.type = 'private' AND m.chat_id = c.id AND m.sent_at < $1
  AND m.deleted_at IS NULL AND m.edit_count = 0
  AND NOT EXISTS (SELECT 1 FROM message_edits e
                  WHERE e.chat_id = m.chat_id AND e.message_id = m.id)
"""
# "Clear history" of one private chat. Locking the chat row holds the recorder back (it
# upserts the chat before every message or edit), so nothing slips in between the deletes.
LOCK_PRIVATE_CHAT = "SELECT 1 FROM chats WHERE id = $1 AND type = 'private' FOR UPDATE"
CHAT_BLOB_IDS = """
SELECT media_blob_id AS id FROM messages WHERE chat_id = $1 AND media_blob_id IS NOT NULL
UNION
SELECT old_media_blob_id FROM message_edits
WHERE chat_id = $1 AND old_media_blob_id IS NOT NULL
"""
DELETE_CHAT_EDITS = "DELETE FROM message_edits WHERE chat_id = $1"
DELETE_CHAT_MESSAGES = "DELETE FROM messages WHERE chat_id = $1"
PING = "SELECT 1"
SCHEMA_VERSION_SQL = "SELECT max(version) FROM schema_migrations"

GET_SESSION = (
    "SELECT token_hash, state, username, csrf_token, created_at, last_seen_at, expires_at "
    "FROM web_sessions WHERE token_hash = $1"
)
CREATE_SESSION = (
    "INSERT INTO web_sessions (token_hash, state, username, csrf_token, created_at, "
    "last_seen_at, expires_at, ip, user_agent) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)"
)
TOUCH_SESSION = "UPDATE web_sessions SET last_seen_at = $2, expires_at = $3 WHERE token_hash = $1"
SET_SESSION_STATE = "UPDATE web_sessions SET state = $2 WHERE token_hash = $1"
DELETE_SESSION = "DELETE FROM web_sessions WHERE token_hash = $1"
DELETE_EXPIRED_SESSIONS = "DELETE FROM web_sessions WHERE expires_at <= $1"
RECORD_LOGIN_ATTEMPT = "INSERT INTO web_login_attempts (ip, username, success) VALUES ($1, $2, $3)"
FAILED_BY_IP = (
    "SELECT count(*) FROM web_login_attempts "
    "WHERE ip = $1 AND success = false AND attempted_at >= $2"
)
FAILED_BY_USERNAME = (
    "SELECT count(*) FROM web_login_attempts "
    "WHERE username = $1 AND success = false AND attempted_at >= $2"
)
GET_TOTP_COUNTER = "SELECT last_counter FROM web_totp_state WHERE id = 1"
SET_TOTP_COUNTER = (
    "INSERT INTO web_totp_state (id, last_counter) VALUES (1, $1) "
    "ON CONFLICT (id) DO UPDATE SET last_counter = EXCLUDED.last_counter"
)


def _json(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


def _affected(status: Any) -> int:
    """Row count out of an asyncpg command status such as 'DELETE 12'."""
    tail = str(status).rsplit(" ", 1)[-1]
    return int(tail) if tail.isdigit() else 0


def _message_row(record: Any) -> dict:
    row = dict(record)
    if "media_meta" in row:
        row["media_meta"] = _json(row["media_meta"])
    if "raw" in row:
        row["raw"] = _json(row["raw"])
    return row


def _filter_clauses(filters: MessageFilters, params: list[Any]) -> list[str]:
    clauses: list[str] = []
    if filters.chat_id is not None:
        params.append(filters.chat_id)
        clauses.append(f"m.chat_id = ${len(params)}")
    if filters.deleted_only:
        clauses.append("m.deleted_at IS NOT NULL")
    if filters.edited_only:
        clauses.append("m.edit_count > 0")
    if filters.sender_id is not None:
        params.append(filters.sender_id)
        clauses.append(f"m.sender_user_id = ${len(params)}")
    if filters.q:
        params.append(escape_like(filters.q))
        clauses.append(f"m.text ILIKE '%' || ${len(params)} || '%' ESCAPE '\\'")
    if filters.since is not None:
        params.append(filters.since)
        clauses.append(f"m.sent_at >= ${len(params)}")
    if filters.until is not None:
        params.append(filters.until)
        clauses.append(f"m.sent_at < ${len(params)}")
    if filters.chat_kinds is not None:
        params.append([t for kind in filters.chat_kinds for t in CHAT_KINDS[kind]])
        clauses.append(f"c.type = ANY(${len(params)}::text[])")
    if filters.topic_id is not None:
        params.append(filters.topic_id)
        clauses.append(f"m.topic_id = ${len(params)}")
    if filters.hide_bots:
        clauses.append("u.is_bot IS NOT TRUE")
    return clauses


def _feed_query(
    base_clauses: list[str],
    params: list[Any],
    *,
    keyset_columns: tuple[str, str],
    before: tuple[datetime, int] | None,
    limit: int,
    filters: MessageFilters,
    per_chat_index: bool = False,
) -> tuple[str, list[Any]]:
    """`per_chat_index`: an index on (chat_id, *keyset_columns) covers `base_clauses`, so a
    chat-kind filter can take each matching chat's newest rows from it (see below)."""
    clauses = list(base_clauses)
    if before is not None:
        params.extend(before)
        clauses.append(
            f"({keyset_columns[0]}, {keyset_columns[1]}) < (${len(params) - 1}, ${len(params)})"
        )
    clauses += _filter_clauses(filters, params)
    if not clauses:
        clauses = ["true"]
    params.append(limit + 1)
    where = " AND ".join(clauses)
    order = f"{keyset_columns[0]} DESC, {keyset_columns[1]} DESC"
    # Two phases: pick the page's keys joining only what the filters need, then join the
    # display columns onto those few rows. The display query has more relations than
    # Postgres' join_collapse_limit (8), so the planner keeps the written join order:
    # `page` must come first or it joins the whole messages table before narrowing.
    user_join = " LEFT JOIN users u ON u.id = m.sender_user_id" if filters.hide_bots else ""
    limit_param = f"${len(params)}"
    if filters.chat_kinds is not None and per_chat_index:
        # Walking the global keyset index and discarding rows of the other chat kind never
        # fills a page when the wanted kind is rare (channels), and times out. Instead take
        # the top rows of each chat of that kind off the per-chat index and merge them.
        kind_clause = next(c for c in clauses if c.startswith("c.type = "))
        inner = " AND ".join(["m.chat_id = c.id", *(c for c in clauses if c != kind_clause)])
        columns = ", ".join(dict.fromkeys(("m.chat_id", "m.id", *keyset_columns)))
        page = (
            f"SELECT m.chat_id, m.id FROM chats c CROSS JOIN LATERAL ("
            f"SELECT {columns} FROM messages m{user_join} WHERE {inner} "
            f"ORDER BY {order} LIMIT {limit_param}) m "
            f"WHERE {kind_clause} ORDER BY {order} LIMIT {limit_param}"
        )
    else:
        chat_join = " JOIN chats c ON c.id = m.chat_id" if filters.chat_kinds is not None else ""
        page = (
            f"SELECT m.chat_id, m.id FROM messages m{chat_join}{user_join} WHERE {where} "
            f"ORDER BY {order} LIMIT {limit_param}"
        )
    sql = (
        f"WITH page AS MATERIALIZED ({page}) {MESSAGE_COLUMNS} "
        "FROM page p JOIN messages m ON m.chat_id = p.chat_id AND m.id = p.id "
        f"{MESSAGE_JOINS} ORDER BY {order}"
    )
    return sql, params


class Repository:
    def __init__(self, pool) -> None:
        self._pool = pool

    async def close(self) -> None:
        await self._pool.close()

    # ---- low-level -------------------------------------------------------

    async def _fetch(self, sql: str, *args: Any) -> list[dict]:
        async with self._pool.acquire() as conn:
            return [dict(r) for r in await conn.fetch(sql, *args)]

    async def _fetchrow(self, sql: str, *args: Any) -> dict | None:
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(sql, *args)
        return None if row is None else dict(row)

    async def _fetchval(self, sql: str, *args: Any) -> Any:
        async with self._pool.acquire() as conn:
            return await conn.fetchval(sql, *args)

    async def _execute(self, sql: str, *args: Any) -> str:
        async with self._pool.acquire() as conn:
            return await conn.execute(sql, *args)

    # ---- meta ------------------------------------------------------------

    async def ping(self) -> bool:
        try:
            return await self._fetchval(PING) == 1
        except Exception:
            return False

    async def schema_version(self) -> int | None:
        """None when no migration has been applied yet (a database the recorder never
        connected to has no schema_migrations table at all)."""
        try:
            return await self._fetchval(SCHEMA_VERSION_SQL)
        except asyncpg.UndefinedTableError:
            return None

    # ---- chats and messages ---------------------------------------------

    async def list_chats(self) -> list[dict]:
        return await self._fetch(LIST_CHATS)

    async def get_chat(self, chat_id: int) -> dict | None:
        return await self._fetchrow(GET_CHAT, chat_id)

    async def chat_topics(self, chat_id: int) -> list[dict]:
        return await self._fetch(CHAT_TOPICS, chat_id)

    async def chat_activity(self, chat_id: int, since: datetime, timezone: str) -> list[dict]:
        """Rows of {kind: 'sent' | 'deleted', day: date (in `timezone`), n}."""
        return await self._fetch(CHAT_ACTIVITY, chat_id, since, timezone)

    async def chat_messages(
        self,
        chat_id: int,
        *,
        before_id: int | None = None,
        limit: int = PAGE_SIZE,
        filters: MessageFilters = MessageFilters(),
    ) -> list[dict]:
        params: list[Any] = [chat_id]
        clauses = ["m.chat_id = $1"]
        if before_id is not None:
            params.append(before_id)
            clauses.append(f"m.id < ${len(params)}")
        clauses += _filter_clauses(filters, params)
        if filters.since is not None:
            # The timeline walks the primary key newest-first. Without a floor on the id, a
            # chat with less than a page of messages after `since` is walked to its very
            # first message. Ids grow with time inside a chat, so the first message at or
            # after `since` (one probe of messages_chat_sent_idx) is that floor.
            params.append(filters.since)
            clauses.append(
                "m.id >= coalesce((SELECT s.id FROM messages s WHERE s.chat_id = $1 "
                f"AND s.sent_at >= ${len(params)} ORDER BY s.sent_at, s.id LIMIT 1), {MAX_BIGINT})"
            )
        params.append(limit + 1)
        sql = f"{MESSAGE_SELECT} WHERE {' AND '.join(clauses)} ORDER BY m.id DESC LIMIT ${len(params)}"
        return [_message_row(r) for r in await self._fetch(sql, *params)]

    async def get_message(self, chat_id: int, message_id: int) -> dict | None:
        sql = f"{MESSAGE_SELECT_WITH_RAW} WHERE m.chat_id = $1 AND m.id = $2"
        row = await self._fetchrow(sql, chat_id, message_id)
        return None if row is None else _message_row(row)

    async def message_edits(self, chat_id: int, message_id: int) -> list[dict]:
        rows = await self._fetch(MESSAGE_EDITS, chat_id, message_id)
        for row in rows:
            row["old_raw"] = _json(row["old_raw"])
        return rows

    async def deleted_messages(
        self,
        *,
        before: tuple[datetime, int] | None = None,
        limit: int = PAGE_SIZE,
        filters: MessageFilters = MessageFilters(),
    ) -> list[dict]:
        sql, params = _feed_query(
            ["m.deleted_at IS NOT NULL"],
            [],
            keyset_columns=("m.deleted_at", "m.id"),
            before=before,
            limit=limit,
            filters=filters,
            per_chat_index=True,  # messages_deleted_by_chat_idx
        )
        return [_message_row(r) for r in await self._fetch(sql, *params)]

    async def edited_messages(
        self,
        *,
        before: tuple[datetime, int] | None = None,
        limit: int = PAGE_SIZE,
        filters: MessageFilters = MessageFilters(),
    ) -> list[dict]:
        sql, params = _feed_query(
            ["m.edit_count > 0", "m.edited_at IS NOT NULL"],
            [],
            keyset_columns=("m.edited_at", "m.id"),
            before=before,
            limit=limit,
            filters=filters,
            per_chat_index=True,  # messages_edited_by_chat_idx
        )
        return [_message_row(r) for r in await self._fetch(sql, *params)]

    async def search_messages(
        self,
        *,
        before: tuple[datetime, int] | None = None,
        limit: int = PAGE_SIZE,
        filters: MessageFilters,
    ) -> list[dict]:
        if not filters.q:
            raise ValueError("search requires filters.q")
        sql, params = _feed_query(
            [],
            [],
            keyset_columns=("m.sent_at", "m.id"),
            before=before,
            limit=limit,
            filters=filters,
        )
        return [_message_row(r) for r in await self._fetch(sql, *params)]

    # ---- users -----------------------------------------------------------

    async def get_user(self, user_id: int) -> dict | None:
        return await self._fetchrow(GET_USER, user_id)

    async def shared_members(self) -> list[dict]:
        """One {user_id, chat_id, first_name, last_name, username} per chat a person wrote
        in, for people (not bots, not the account owner) seen in two or more chats.
        Runs without the statement timeout: it is slow on a large archive, so only the
        background SharedMembersCache calls it, never a page request directly."""
        async with self._pool.acquire() as conn, conn.transaction():
            await conn.execute("SET LOCAL statement_timeout = 0")
            return [dict(r) for r in await conn.fetch(SHARED_MEMBERS)]

    async def user_name_history(self, user_id: int) -> list[dict]:
        return await self._fetch(USER_NAME_HISTORY, user_id)

    async def user_chats(self, user_id: int) -> list[dict]:
        return await self._fetch(USER_CHATS, user_id)

    async def user_messages(
        self,
        user_id: int,
        *,
        before: tuple[datetime, int] | None = None,
        limit: int = PAGE_SIZE,
        filters: MessageFilters = MessageFilters(),
    ) -> list[dict]:
        sql, params = _feed_query(
            ["m.sender_user_id = $1"],
            [user_id],
            keyset_columns=("m.sent_at", "m.id"),
            before=before,
            limit=limit,
            filters=filters,
        )
        return [_message_row(r) for r in await self._fetch(sql, *params)]

    # ---- media -----------------------------------------------------------

    async def get_blob(self, blob_id: int) -> dict | None:
        return await self._fetchrow(GET_BLOB, blob_id)

    # ---- storage maintenance ---------------------------------------------

    async def maintenance_rights(self) -> dict:
        row = await self._fetchrow(MAINTENANCE_RIGHTS)
        return {
            "can_purge": bool(row["can_purge"]),
            "can_delete_messages": bool(row["can_delete_messages"]),
            "can_vacuum": bool(row["can_vacuum"]),
        }

    async def storage_stats(self) -> dict:
        """Sizes on disk are exact; blob_count and message_count are estimates."""
        row = await self._fetchrow(STORAGE_STATS)
        return {
            key: int(row[key] or 0)
            for key in ("table_bytes", "blob_count", "database_bytes", "message_count")
        }

    async def purge_private_history(self, cutoff: datetime) -> int:
        """Delete private-chat messages sent before `cutoff` that were neither deleted in
        Telegram nor edited. Returns how many rows went."""
        async with self._pool.acquire() as conn, conn.transaction():
            await conn.execute("SET LOCAL statement_timeout = 0")
            status = await conn.execute(PURGE_PRIVATE_HISTORY, cutoff)
        return _affected(status)

    async def clear_chat_history(self, chat_id: int) -> dict | None:
        """Delete every recorded message of a private chat, with its edit history and the
        media nothing else uses. None when the chat is not a private one."""
        async with self._pool.acquire() as conn, conn.transaction():
            await conn.execute("SET LOCAL statement_timeout = 0")
            if await conn.fetchval(LOCK_PRIVATE_CHAT, chat_id) is None:
                return None
            blob_ids = [r["id"] for r in await conn.fetch(CHAT_BLOB_IDS, chat_id)]
            await conn.execute(DELETE_CHAT_EDITS, chat_id)
            status = await conn.execute(DELETE_CHAT_MESSAGES, chat_id)
            removed = await conn.fetch(PURGE_DELETE_BLOBS, blob_ids) if blob_ids else []
        return {"messages": _affected(status), "blobs": len(removed)}

    async def estimate_purge(self, cutoff: datetime, keep_deleted: bool) -> dict | None:
        """What a purge would remove, or None when the query hit the statement timeout."""
        try:
            row = await self._fetchrow(ESTIMATE_PURGE, cutoff, keep_deleted)
        except asyncpg.QueryCanceledError:
            return None
        return {"blobs": int(row["blobs"]), "bytes": int(row["bytes"])}

    async def purge_media_batch(
        self, cutoff: datetime, keep_deleted: bool, *, after_id: int = 0, limit: int = PURGE_BATCH
    ) -> dict:
        """Purge one batch of blobs with id > after_id. last_id None = nothing left. A batch
        that lost a race with the recorder (a message attached to one of its blobs after
        the candidates were read) rolls back and reports zero counts with its last id."""
        async with self._pool.acquire() as conn:
            try:
                async with conn.transaction():
                    await conn.execute("SET LOCAL statement_timeout = 0")
                    rows = await conn.fetch(PURGE_CANDIDATES, cutoff, keep_deleted, after_id, limit)
                    if not rows:
                        return {"last_id": None, "blobs": 0, "bytes": 0, "messages": 0}
                    ids = [r["id"] for r in rows]
                    status = await conn.execute(
                        PURGE_CLEAR_MESSAGES, ids, PURGED_REASON, cutoff, keep_deleted
                    )
                    removed = await conn.fetch(PURGE_DELETE_BLOBS, ids)
            except asyncpg.ForeignKeyViolationError:
                return {"last_id": ids[-1], "blobs": 0, "bytes": 0, "messages": 0}
        return {
            "last_id": ids[-1],
            "blobs": len(removed),
            "bytes": sum(int(r["size"]) for r in removed),
            "messages": _affected(status),
        }

    async def vacuum_blobs(self) -> None:
        async with self._pool.acquire() as conn:
            await conn.execute("SET statement_timeout = 0")
            try:
                await conn.execute("VACUUM FULL blobs")
            finally:
                await conn.execute("RESET statement_timeout")

    # ---- auth tables -----------------------------------------------------

    async def get_session(self, token_hash: bytes) -> dict | None:
        return await self._fetchrow(GET_SESSION, token_hash)

    async def create_session(
        self,
        token_hash: bytes,
        state: str,
        username: str | None,
        csrf_token: str,
        created_at: datetime,
        expires_at: datetime,
        ip: str,
        user_agent: str | None,
    ) -> None:
        await self._execute(
            CREATE_SESSION,
            token_hash,
            state,
            username,
            csrf_token,
            created_at,
            created_at,
            expires_at,
            ip,
            user_agent,
        )

    async def touch_session(
        self, token_hash: bytes, last_seen_at: datetime, expires_at: datetime
    ) -> None:
        await self._execute(TOUCH_SESSION, token_hash, last_seen_at, expires_at)

    async def set_session_state(self, token_hash: bytes, state: str) -> None:
        await self._execute(SET_SESSION_STATE, token_hash, state)

    async def delete_session(self, token_hash: bytes) -> None:
        await self._execute(DELETE_SESSION, token_hash)

    async def delete_expired_sessions(self, now: datetime) -> int:
        status = await self._execute(DELETE_EXPIRED_SESSIONS, now)
        try:
            return int(status.rsplit(" ", 1)[-1])
        except (ValueError, AttributeError):
            return 0

    async def record_login_attempt(self, ip: str, username: str | None, success: bool) -> None:
        await self._execute(RECORD_LOGIN_ATTEMPT, ip, username, success)

    async def failed_attempts_by_ip(self, ip: str, since: datetime) -> int:
        return await self._fetchval(FAILED_BY_IP, ip, since) or 0

    async def failed_attempts_by_username(self, username: str, since: datetime) -> int:
        return await self._fetchval(FAILED_BY_USERNAME, username, since) or 0

    async def get_totp_counter(self) -> int | None:
        return await self._fetchval(GET_TOTP_COUNTER)

    async def set_totp_counter(self, counter: int) -> None:
        await self._execute(SET_TOTP_COUNTER, counter)
