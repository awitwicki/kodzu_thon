"""In-memory stand-in for kodzu_thon.web.repository.Repository. Same method
names, same dict shapes, simple Python filtering. Records calls for assertions."""

from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from kodzu_thon.db import SCHEMA_VERSION
from kodzu_thon.web.repository import CHAT_KINDS, PAGE_SIZE, MessageFilters

NOW = datetime(2026, 9, 13, 12, 0, tzinfo=UTC)


def make_message_row(**overrides: Any) -> dict:
    row = {
        "chat_id": -100,
        "id": 1,
        "sender_user_id": 7,
        "sender_chat_id": None,
        "is_outgoing": False,
        "sent_at": NOW,
        "text": "hello",
        "reply_to_msg_id": None,
        "grouped_id": None,
        "fwd_from_user_id": None,
        "fwd_from_chat_id": None,
        "fwd_from_name": None,
        "fwd_date": None,
        "media_type": None,
        "media_size": None,
        "media_meta": None,
        "media_blob_id": None,
        "edited_at": None,
        "edit_count": 0,
        "deleted_at": None,
        "chat_title": "Grp",
        "chat_type": "supergroup",
        "topic_id": None,
        "topic_title": None,
        "sender_first_name": "Ann",
        "sender_last_name": "Lee",
        "sender_username": "ann",
        "sender_photo_blob_id": None,
        "sender_is_bot": False,
        "sender_chat_title": None,
        "sender_chat_photo_blob_id": None,
        "reply_text": None,
        "reply_first_name": None,
        "reply_last_name": None,
        "reply_chat_title": None,
        "fwd_first_name": None,
        "fwd_last_name": None,
        "fwd_chat_title": None,
        "raw": {},
    }
    row.update(overrides)
    return row


class FakeRepository:
    def __init__(self) -> None:
        self.chats: dict[int, dict] = {}
        self.users: dict[int, dict] = {}
        self.messages: list[dict] = []
        self.edits: dict[tuple[int, int], list[dict]] = {}
        self.blobs: dict[int, dict] = {}
        self.name_history: dict[int, list[dict]] = {}
        self.topics: dict[tuple[int, int], dict] = {}
        self.sessions: dict[bytes, dict] = {}
        self.attempts: list[dict] = []
        self.totp_counter: int | None = None
        self.ping_ok = True
        self.rights = {"can_purge": True, "can_delete_messages": True, "can_vacuum": True}
        self.estimate_timeout = False
        self.vacuumed = 0
        self.version: int | None = SCHEMA_VERSION
        self.closed = False
        self.calls: list[tuple[str, dict]] = []

    # ---- builders ----------------------------------------------------------

    def add_chat(self, **fields: Any) -> dict:
        chat = {
            "id": -100,
            "type": "supergroup",
            "title": "Grp",
            "username": None,
            "photo_blob_id": None,
            "first_seen_at": NOW,
            "last_message_at": NOW,
            "is_forum": False,
        }
        chat.update(fields)
        self.chats[chat["id"]] = chat
        return chat

    def add_user(self, **fields: Any) -> dict:
        user = {
            "id": 7,
            "first_name": "Ann",
            "last_name": "Lee",
            "username": "ann",
            "is_bot": False,
            "is_self": False,
            "photo_blob_id": None,
            "first_seen_at": NOW,
            "last_seen_at": NOW,
        }
        user.update(fields)
        self.users[user["id"]] = user
        return user

    def add_message(self, **fields: Any) -> dict:
        row = make_message_row(**fields)
        chat = self.chats.get(row["chat_id"])
        if chat is not None:
            row["chat_title"], row["chat_type"] = chat["title"], chat["type"]
        user = self.users.get(row["sender_user_id"]) if row["sender_user_id"] else None
        if user is not None:
            row["sender_first_name"] = user["first_name"]
            row["sender_last_name"] = user["last_name"]
            row["sender_username"] = user["username"]
            row["sender_photo_blob_id"] = user["photo_blob_id"]
            row["sender_is_bot"] = user["is_bot"]
        topic = self.topics.get((row["chat_id"], row["topic_id"]))
        if topic is not None:
            row["topic_title"] = topic["title"]
        self.messages.append(row)
        return row

    def add_topic(self, chat_id: int, topic_id: int, **fields: Any) -> dict:
        topic = {"title": f"T{topic_id}", "closed": False}
        topic.update(fields)
        self.topics[(chat_id, topic_id)] = topic
        return topic

    def add_edit(self, chat_id: int, message_id: int, **fields: Any) -> dict:
        edit = {
            "id": len(self.edits) + 1,
            "edited_at": NOW,
            "old_text": None,
            "old_media_blob_id": None,
            "old_raw": {},
        }
        edit.update(fields)
        self.edits.setdefault((chat_id, message_id), []).append(edit)
        return edit

    def add_blob(self, **fields: Any) -> dict:
        blob = {
            "id": 1,
            "mime_type": "image/jpeg",
            "size": 0,
            "data": b"",
            "created_at": NOW - timedelta(days=30),
        }
        blob.update(fields)
        blob["size"] = blob["size"] or len(blob["data"])
        self.blobs[blob["id"]] = blob
        return blob

    def add_name_history(self, user_id: int, **fields: Any) -> dict:
        entry = {"first_name": None, "last_name": None, "username": None, "seen_at": NOW}
        entry.update(fields)
        self.name_history.setdefault(user_id, []).append(entry)
        return entry

    # ---- helpers -----------------------------------------------------------

    def _record(self, name: str, **kwargs: Any) -> None:
        self.calls.append((name, kwargs))

    @staticmethod
    def _apply_filters(rows: list[dict], f: MessageFilters) -> list[dict]:
        if f.chat_id is not None:
            rows = [r for r in rows if r["chat_id"] == f.chat_id]
        if f.deleted_only:
            rows = [r for r in rows if r["deleted_at"] is not None]
        if f.edited_only:
            rows = [r for r in rows if r["edit_count"] > 0]
        if f.sender_id is not None:
            rows = [r for r in rows if r["sender_user_id"] == f.sender_id]
        if f.q:
            rows = [r for r in rows if r["text"] and f.q.lower() in r["text"].lower()]
        if f.since is not None:
            rows = [r for r in rows if r["sent_at"] >= f.since]
        if f.until is not None:
            rows = [r for r in rows if r["sent_at"] < f.until]
        if f.chat_kinds is not None:
            types = {t for kind in f.chat_kinds for t in CHAT_KINDS[kind]}
            rows = [r for r in rows if r["chat_type"] in types]
        if f.topic_id is not None:
            rows = [r for r in rows if r["topic_id"] == f.topic_id]
        if f.hide_bots:
            rows = [r for r in rows if not r["sender_is_bot"]]
        return rows

    @staticmethod
    def _keyset(rows: list[dict], column: str, before: tuple[datetime, int] | None) -> list[dict]:
        if before is None:
            return rows
        ts, mid = before
        return [r for r in rows if (r[column], r["id"]) < (ts, mid)]

    @staticmethod
    def _copy(row: dict | None) -> dict | None:
        return None if row is None else dict(row)

    # ---- meta --------------------------------------------------------------

    async def close(self) -> None:
        self.closed = True

    async def ping(self) -> bool:
        return self.ping_ok

    async def schema_version(self) -> int | None:
        return self.version

    # ---- chats and messages -----------------------------------------------

    async def list_chats(self) -> list[dict]:
        self._record("list_chats")
        chats = sorted(
            self.chats.values(),
            key=lambda c: (
                c["last_message_at"] is None,
                -(c["last_message_at"] or NOW).timestamp(),
                c["id"],
            ),
        )
        return [dict(c) for c in chats]

    async def get_chat(self, chat_id: int) -> dict | None:
        self._record("get_chat", chat_id=chat_id)
        return self._copy(self.chats.get(chat_id))

    async def chat_topics(self, chat_id: int) -> list[dict]:
        self._record("chat_topics", chat_id=chat_id)
        stats: dict[int, dict] = {}
        for r in self.messages:
            if r["chat_id"] != chat_id or r["topic_id"] is None:
                continue
            s = stats.setdefault(r["topic_id"], {"message_count": 0, "last_message_id": r["id"]})
            s["message_count"] += 1
            s["last_message_id"] = max(s["last_message_id"], r["id"])
        result = []
        for tid, s in stats.items():
            topic = self.topics.get((chat_id, tid), {})
            result.append(
                {"id": tid, "title": topic.get("title"), "closed": topic.get("closed", False), **s}
            )
        result.sort(key=lambda t: (-t["last_message_id"], t["id"]))
        return result

    async def chat_activity(self, chat_id: int, since: datetime, timezone: str) -> list[dict]:
        self._record("chat_activity", chat_id=chat_id, since=since, timezone=timezone)
        tz = ZoneInfo(timezone)
        counts: dict[tuple[str, date], int] = {}
        for r in self.messages:
            if r["chat_id"] != chat_id:
                continue
            for kind, ts in (("sent", r["sent_at"]), ("deleted", r["deleted_at"])):
                if ts is not None and ts >= since:
                    key = (kind, ts.astimezone(tz).date())
                    counts[key] = counts.get(key, 0) + 1
        return [{"kind": k, "day": d, "n": n} for (k, d), n in counts.items()]

    async def chat_messages(
        self,
        chat_id: int,
        *,
        before_id: int | None = None,
        limit: int = PAGE_SIZE,
        filters: MessageFilters = MessageFilters(),
    ) -> list[dict]:
        self._record(
            "chat_messages", chat_id=chat_id, before_id=before_id, limit=limit, filters=filters
        )
        rows = [r for r in self.messages if r["chat_id"] == chat_id]
        if before_id is not None:
            rows = [r for r in rows if r["id"] < before_id]
        rows = self._apply_filters(rows, filters)
        rows.sort(key=lambda r: r["id"], reverse=True)
        return [dict(r) for r in rows[: limit + 1]]

    async def get_message(self, chat_id: int, message_id: int) -> dict | None:
        self._record("get_message", chat_id=chat_id, message_id=message_id)
        for r in self.messages:
            if r["chat_id"] == chat_id and r["id"] == message_id:
                return dict(r)
        return None

    async def message_edits(self, chat_id: int, message_id: int) -> list[dict]:
        self._record("message_edits", chat_id=chat_id, message_id=message_id)
        return [dict(e) for e in self.edits.get((chat_id, message_id), [])]

    async def deleted_messages(
        self,
        *,
        before: tuple[datetime, int] | None = None,
        limit: int = PAGE_SIZE,
        filters: MessageFilters = MessageFilters(),
    ) -> list[dict]:
        self._record("deleted_messages", before=before, limit=limit, filters=filters)
        rows = [r for r in self.messages if r["deleted_at"] is not None]
        rows = self._keyset(rows, "deleted_at", before)
        rows = self._apply_filters(rows, filters)
        rows.sort(key=lambda r: (r["deleted_at"], r["id"]), reverse=True)
        return [dict(r) for r in rows[: limit + 1]]

    async def edited_messages(
        self,
        *,
        before: tuple[datetime, int] | None = None,
        limit: int = PAGE_SIZE,
        filters: MessageFilters = MessageFilters(),
    ) -> list[dict]:
        self._record("edited_messages", before=before, limit=limit, filters=filters)
        rows = [r for r in self.messages if r["edit_count"] > 0 and r["edited_at"] is not None]
        rows = self._keyset(rows, "edited_at", before)
        rows = self._apply_filters(rows, filters)
        rows.sort(key=lambda r: (r["edited_at"], r["id"]), reverse=True)
        return [dict(r) for r in rows[: limit + 1]]

    async def search_messages(
        self,
        *,
        before: tuple[datetime, int] | None = None,
        limit: int = PAGE_SIZE,
        filters: MessageFilters,
    ) -> list[dict]:
        if not filters.q:
            raise ValueError("search requires filters.q")
        self._record("search_messages", before=before, limit=limit, filters=filters)
        rows = self._keyset(list(self.messages), "sent_at", before)
        rows = self._apply_filters(rows, filters)
        rows.sort(key=lambda r: (r["sent_at"], r["id"]), reverse=True)
        return [dict(r) for r in rows[: limit + 1]]

    # ---- users -------------------------------------------------------------

    async def get_user(self, user_id: int) -> dict | None:
        self._record("get_user", user_id=user_id)
        return self._copy(self.users.get(user_id))

    async def user_name_history(self, user_id: int) -> list[dict]:
        self._record("user_name_history", user_id=user_id)
        entries = sorted(
            self.name_history.get(user_id, []), key=lambda e: e["seen_at"], reverse=True
        )
        return [dict(e) for e in entries]

    async def shared_members(self) -> list[dict]:
        self._record("shared_members")
        private = {c["id"] for c in self.chats.values() if c["type"] == "private"}
        pairs = sorted(
            {
                (r["sender_user_id"], r["chat_id"])
                for r in self.messages
                if r["sender_user_id"] and r["chat_id"] not in private
            }
        )
        chats_of: dict[int, int] = {}
        for user_id, _ in pairs:
            chats_of[user_id] = chats_of.get(user_id, 0) + 1
        result = []
        for user_id, chat_id in pairs:
            user = self.users.get(user_id)
            if chats_of[user_id] < 2 or user is None or user["is_bot"] or user["is_self"]:
                continue
            result.append(
                {
                    "user_id": user_id,
                    "chat_id": chat_id,
                    "first_name": user["first_name"],
                    "last_name": user["last_name"],
                    "username": user["username"],
                }
            )
        return result

    async def user_chats(self, user_id: int) -> list[dict]:
        self._record("user_chats", user_id=user_id)
        counts: dict[int, int] = {}
        for r in self.messages:
            if r["sender_user_id"] == user_id:
                counts[r["chat_id"]] = counts.get(r["chat_id"], 0) + 1
        result = [
            {
                "id": cid,
                "title": self.chats[cid]["title"],
                "type": self.chats[cid]["type"],
                "message_count": n,
            }
            for cid, n in counts.items()
            if cid in self.chats
        ]
        result.sort(key=lambda c: c["message_count"], reverse=True)
        return result

    async def user_messages(
        self,
        user_id: int,
        *,
        before: tuple[datetime, int] | None = None,
        limit: int = PAGE_SIZE,
        filters: MessageFilters = MessageFilters(),
    ) -> list[dict]:
        self._record("user_messages", user_id=user_id, before=before, limit=limit, filters=filters)
        rows = [r for r in self.messages if r["sender_user_id"] == user_id]
        rows = self._keyset(rows, "sent_at", before)
        rows = self._apply_filters(rows, filters)
        rows.sort(key=lambda r: (r["sent_at"], r["id"]), reverse=True)
        return [dict(r) for r in rows[: limit + 1]]

    # ---- media -------------------------------------------------------------

    async def get_blob(self, blob_id: int) -> dict | None:
        self._record("get_blob", blob_id=blob_id)
        return self._copy(self.blobs.get(blob_id))

    # ---- storage maintenance -------------------------------------------------

    def _purgeable_ids(self, cutoff: datetime, keep_deleted: bool) -> list[int]:
        kept = {c["photo_blob_id"] for c in self.chats.values()}
        kept |= {u["photo_blob_id"] for u in self.users.values()}
        kept |= {e["old_media_blob_id"] for es in self.edits.values() for e in es}
        for m in self.messages:
            if m.get("media_blob_id") is not None and (
                m["sent_at"] >= cutoff or (keep_deleted and m.get("deleted_at") is not None)
            ):
                kept.add(m["media_blob_id"])
        return sorted(
            b["id"] for b in self.blobs.values() if b["created_at"] < cutoff and b["id"] not in kept
        )

    async def maintenance_rights(self) -> dict:
        self._record("maintenance_rights")
        return dict(self.rights)

    async def storage_stats(self) -> dict:
        self._record("storage_stats")
        return {
            "table_bytes": sum(b["size"] for b in self.blobs.values()),
            "blob_count": len(self.blobs),
            "database_bytes": sum(b["size"] for b in self.blobs.values()) + 1000,
            "message_count": len(self.messages),
        }

    async def purge_private_history(self, cutoff: datetime) -> int:
        self._record("purge_private_history", cutoff=cutoff)
        private = {c["id"] for c in self.chats.values() if c["type"] == "private"}
        keep = [
            m
            for m in self.messages
            if m["chat_id"] not in private
            or m["sent_at"] >= cutoff
            or m["deleted_at"] is not None
            or m["edit_count"] > 0
        ]
        removed = len(self.messages) - len(keep)
        self.messages = keep
        return removed

    async def clear_chat_history(self, chat_id: int) -> dict | None:
        self._record("clear_chat_history", chat_id=chat_id)
        chat = self.chats.get(chat_id)
        if chat is None or chat["type"] != "private":
            return None
        gone = [m for m in self.messages if m["chat_id"] == chat_id]
        blob_ids = {m["media_blob_id"] for m in gone}
        for key in [k for k in self.edits if k[0] == chat_id]:
            blob_ids |= {e["old_media_blob_id"] for e in self.edits.pop(key)}
        self.messages = [m for m in self.messages if m["chat_id"] != chat_id]
        used = {m["media_blob_id"] for m in self.messages}
        used |= {e["old_media_blob_id"] for es in self.edits.values() for e in es}
        used |= {c["photo_blob_id"] for c in self.chats.values()}
        used |= {u["photo_blob_id"] for u in self.users.values()}
        orphans = [i for i in blob_ids - used if i in self.blobs]
        for i in orphans:
            del self.blobs[i]
        return {"messages": len(gone), "blobs": len(orphans)}

    async def estimate_purge(self, cutoff: datetime, keep_deleted: bool) -> dict | None:
        self._record("estimate_purge", cutoff=cutoff, keep_deleted=keep_deleted)
        if self.estimate_timeout:
            return None
        ids = self._purgeable_ids(cutoff, keep_deleted)
        return {"blobs": len(ids), "bytes": sum(self.blobs[i]["size"] for i in ids)}

    async def purge_media_batch(
        self, cutoff: datetime, keep_deleted: bool, *, after_id: int = 0, limit: int = 200
    ) -> dict:
        self._record("purge_media_batch", cutoff=cutoff, keep_deleted=keep_deleted, after_id=after_id)
        ids = [i for i in self._purgeable_ids(cutoff, keep_deleted) if i > after_id][:limit]
        if not ids:
            return {"last_id": None, "blobs": 0, "bytes": 0, "messages": 0}
        cleared = 0
        for m in self.messages:
            if m.get("media_blob_id") in ids:
                m["media_blob_id"] = None
                m["media_meta"] = {**(m.get("media_meta") or {}), "skipped": "purged"}
                cleared += 1
        size = sum(self.blobs[i]["size"] for i in ids)
        for i in ids:
            del self.blobs[i]
        return {"last_id": ids[-1], "blobs": len(ids), "bytes": size, "messages": cleared}

    async def vacuum_blobs(self) -> None:
        self._record("vacuum_blobs")
        self.vacuumed += 1

    # ---- auth tables -------------------------------------------------------

    async def get_session(self, token_hash: bytes) -> dict | None:
        return self._copy(self.sessions.get(token_hash))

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
        self.sessions[token_hash] = {
            "token_hash": token_hash,
            "state": state,
            "username": username,
            "csrf_token": csrf_token,
            "created_at": created_at,
            "last_seen_at": created_at,
            "expires_at": expires_at,
            "ip": ip,
            "user_agent": user_agent,
        }

    async def touch_session(
        self, token_hash: bytes, last_seen_at: datetime, expires_at: datetime
    ) -> None:
        if token_hash in self.sessions:
            self.sessions[token_hash].update(last_seen_at=last_seen_at, expires_at=expires_at)

    async def set_session_state(self, token_hash: bytes, state: str) -> None:
        if token_hash in self.sessions:
            self.sessions[token_hash]["state"] = state

    async def delete_session(self, token_hash: bytes) -> None:
        self.sessions.pop(token_hash, None)

    async def delete_expired_sessions(self, now: datetime) -> int:
        expired = [h for h, s in self.sessions.items() if s["expires_at"] <= now]
        for h in expired:
            del self.sessions[h]
        return len(expired)

    async def record_login_attempt(self, ip: str, username: str | None, success: bool) -> None:
        self.attempts.append(
            {"ip": ip, "username": username, "success": success, "attempted_at": datetime.now(UTC)}
        )

    async def failed_attempts_by_ip(self, ip: str, since: datetime) -> int:
        return sum(
            1
            for a in self.attempts
            if a["ip"] == ip and not a["success"] and a["attempted_at"] >= since
        )

    async def failed_attempts_by_username(self, username: str, since: datetime) -> int:
        return sum(
            1
            for a in self.attempts
            if a["username"] == username and not a["success"] and a["attempted_at"] >= since
        )

    async def get_totp_counter(self) -> int | None:
        return self.totp_counter

    async def set_totp_counter(self, counter: int) -> None:
        self.totp_counter = counter


def seed_purge_scenario(repo: FakeRepository) -> datetime:
    """Six blobs (sizes 1..6) and the cutoff 24h before NOW. With keep_deleted: blobs 1 (old
    message) and 6 (orphan) are purgeable; 2 is kept (deleted message, also shared with an old
    live message), 3 (recent message), 4 (edit history) and 5 (chat avatar) are kept."""
    old = NOW - timedelta(days=3)
    for i in range(1, 7):
        repo.add_blob(id=i, data=b"x" * i)
    repo.add_chat(id=-1, title="C", type="supergroup", photo_blob_id=5)
    repo.add_message(chat_id=-1, id=1, sent_at=old, media_type="photo", media_blob_id=1)
    repo.add_message(
        chat_id=-1, id=2, sent_at=old, deleted_at=NOW, media_type="photo", media_blob_id=2
    )
    repo.add_message(chat_id=-1, id=3, sent_at=NOW, media_type="photo", media_blob_id=3)
    repo.add_message(chat_id=-1, id=4, sent_at=old, media_type="photo", media_blob_id=2)
    repo.add_edit(-1, 1, old_media_blob_id=4)
    return NOW - timedelta(hours=24)
