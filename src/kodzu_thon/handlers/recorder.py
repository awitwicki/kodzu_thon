"""Records every message, edit and deletion the account sees: groups, supergroups,
channels and (unless RECORD_PRIVATE_CHATS is off) private chats. The bot's own commands
are skipped, and so are messages from bots and private chats with bots unless
RECORD_BOT_MESSAGES is on. All work is handed to ctx.message_store /
ctx.media_fetcher; nothing blocks the event loop here."""

import sys
from datetime import UTC, datetime

from telethon import events, utils
from telethon.tl import types

from kodzu_thon.services.message_extract import (
    DeletionRecord,
    EditRecord,
    extract_message,
    matches_command,
)


def _is_own_command(event, ctx) -> bool:
    return bool(event.message.out) and matches_command(
        event.message.message or "", ctx.command_patterns
    )


async def _resolve(event):
    chat = event.chat or await event.get_chat()
    sender = event.sender or await event.get_sender()
    return chat, sender


def _is_bot(entity) -> bool:
    return isinstance(entity, types.User) and bool(entity.bot)


async def _recordable(event, ctx):
    """(chat, sender) when the event's message is to be recorded, else None."""
    if _is_own_command(event, ctx):
        return None
    if event.is_private and not ctx.settings.record_private_chats:
        return None
    chat, sender = await _resolve(event)
    if chat is None:
        return None
    if not ctx.settings.record_bot_messages and (_is_bot(sender) or _is_bot(chat)):
        return None
    return chat, sender


async def _new_message_logic(event, ctx) -> None:
    try:
        parties = await _recordable(event, ctx)
        if parties is None:
            return
        chat, sender = parties
        rec = extract_message(
            event.message, chat, sender, max_media_bytes=ctx.settings.record_media_max_bytes
        )
        ctx.message_store.enqueue(rec)
        ctx.media_fetcher.schedule_for_message(event.message, rec)
        ctx.media_fetcher.schedule_profile_photos(chat, sender, rec)
        ctx.topic_tracker.observe(chat, rec)
    except Exception as e:
        print(f"recorder: {e}", file=sys.stderr)


async def _edited_logic(event, ctx) -> None:
    try:
        parties = await _recordable(event, ctx)
        if parties is None:
            return
        chat, sender = parties
        rec = extract_message(
            event.message, chat, sender, max_media_bytes=ctx.settings.record_media_max_bytes
        )
        edited_at = event.message.edit_date or datetime.now(UTC)
        ctx.message_store.enqueue(EditRecord(message=rec, edited_at=edited_at))
        ctx.media_fetcher.schedule_for_message(event.message, rec)
    except Exception as e:
        print(f"recorder: {e}", file=sys.stderr)


async def _deleted_logic(event, ctx) -> None:
    try:
        ctx.message_store.enqueue(
            DeletionRecord(
                chat_id=event.chat_id,
                message_ids=tuple(event.deleted_ids),
                observed_at=datetime.now(UTC),
            )
        )
    except Exception as e:
        print(f"recorder: {e}", file=sys.stderr)


async def _topic_service_logic(update, ctx) -> None:
    """Forum topic create/edit arrive as service messages, which events.NewMessage skips."""
    try:
        msg = getattr(update, "message", None)
        if not isinstance(msg, types.MessageService):
            return
        action = msg.action
        chat_id = utils.get_peer_id(msg.peer_id)
        if isinstance(action, types.MessageActionTopicCreate):
            ctx.topic_tracker.topic_created(chat_id, msg.id, action.title, action.icon_emoji_id)
        elif isinstance(action, types.MessageActionTopicEdit):
            reply = msg.reply_to
            topic_id = getattr(reply, "reply_to_top_id", None) or getattr(
                reply, "reply_to_msg_id", None
            )
            if topic_id:
                ctx.topic_tracker.topic_edited(msg.peer_id, chat_id, topic_id)
    except Exception as e:
        print(f"recorder: {e}", file=sys.stderr)


def register(client, ctx) -> None:
    @client.on(events.NewMessage())
    async def _on_new_message(event):
        await _new_message_logic(event, ctx)

    @client.on(events.MessageEdited())
    async def _on_edited(event):
        await _edited_logic(event, ctx)

    @client.on(events.MessageDeleted())
    async def _on_deleted(event):
        await _deleted_logic(event, ctx)

    @client.on(events.Raw(types.UpdateNewChannelMessage))
    async def _on_channel_service_message(update):
        await _topic_service_logic(update, ctx)
