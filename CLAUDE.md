# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Working agreement

- **Do not create git commits until the user explicitly asks.** Stage/edit freely, but never run `git commit` (or `git commit --amend`) on your own initiative. Wait for an explicit instruction like "commit this" before committing. This rule overrides any default behavior to commit at the end of a task.
- **Bump `version` in `Settings` (`src/kodzu_thon/config.py`) whenever you make a code change.** It's a plain `vMAJOR.MINOR.PATCH` string with no other tooling behind it — increment the patch number for a normal change. It's surfaced by the `help` command (`handlers/help.py`), so it's the user's way of confirming a deploy picked up the latest code.

## Project overview

`kodzu_thon` is a Telethon-based Telegram **userbot** (runs as the user's own account, not a bot account). It listens for outgoing messages matching specific patterns and replaces them with command output — every handler uses `outgoing=True` and edits, deletes, or replies to the user's own message.

## Run / build

First-time login (interactive — prompts for phone, code, optionally 2FA, and writes a `.session` file into the `kodzuthon-session` volume):

```
docker-compose run -it --rm kodzuthon
```

Normal run:

```
docker-compose up -d
```

`docker-compose up -d` starts both `kodzuthon` and `kodzuthon.web`; the web service needs `WEB_ADMIN_USER` and `WEB_ADMIN_PASSWORD_HASH` in `.env`.

The compose file references an external network `kodzuverse_network`; create it once with `docker network create kodzuverse_network` if it doesn't exist.

Local (non-Docker) iteration is possible with system deps (`ffmpeg`, `libgeos`). InfluxDB connection errors at import are non-fatal and don't prevent bot startup.

## Architecture

The codebase is organized in three layers under `src/kodzu_thon/`:

1. **Handlers** (`handlers/*.py`) — Telethon event orchestration. Each handler registers patterns and edits/deletes/replies to messages. Handlers are stateless and purely delegate work.

2. **Services** (`services/*.py`) and **Speech** (`speech/*.py`) — Business logic and I/O operations. Services are injected via `AppContext` to enable testing. Speech synthesizes and merges audio/video via ffmpeg.

3. **Utils** (`utils/*.py`) — Shared utilities (file I/O, observability).

### Application context and configuration

`app.py` defines `AppContext`, which holds all mutable state and collaborators (InfluxDB client, message store, media fetcher, etc.). Configuration is loaded once at startup via `config.Settings.from_env()` and passed to the context.

### Entry point

`__main__.py` builds the app context and starts the Telethon client, registering all handlers.

### Observability sink (`services/observability.py`)

Writes to InfluxDB measurement `bots` in DB `bots`: one `income_messages: 1.0` point per
incoming group message (via `handlers/autoresponder.py`) with chat/user tags. Nothing else.

### Message recorder (`handlers/recorder.py`, `services/message_store.py`)

With `DATABASE_URL` set, every message, edit and deletion from groups, supergroups,
channels and private chats is written to PostgreSQL (the bot's own commands are skipped via
each handler module's `COMMAND_PATTERNS`). Messages sent by bots, and whole private chats
with a bot, are skipped unless `RECORD_BOT_MESSAGES=true`; `RECORD_PRIVATE_CHATS=false`
turns private chats off (`handlers/recorder.py: _recordable`). Flow:

- `handlers/recorder.py` → `services/message_extract.py` (pure Telethon → dataclass) →
  `MessageStore.enqueue` (bounded `asyncio.Queue`) → background writer task → asyncpg.
- `services/media_fetcher.py` downloads media ≤ `RECORD_MEDIA_MAX_BYTES` and profile
  photos and enqueues `BlobRecord`s; blobs are deduplicated by SHA-256 in table `blobs`.
  Media the live path missed (store disconnected, pending cap, dropped blob, restart) is
  retried by a 5-minute backfill pass over the last 7 days (`MediaFetcher.backfill_once`);
  messages Telegram no longer returns are marked `skipped: unavailable`.
- `db/migrate.py: ensure_database_exists` creates the target database itself if missing
  (connects to the `postgres` maintenance database with the same credentials; needs
  `CREATEDB` only when the database doesn't already exist). Schema lives in
  `db/migrations/*.sql` and is applied by the store on its first connection
  (`db/migrate.py: apply_migrations`). Bump `db/__init__.py: SCHEMA_VERSION` when adding
  a file. Both run automatically on every `MessageStore` connect — no manual SQL required
  for a plain `DATABASE_URL` pointed at a role with `CREATEDB` (e.g. `postgres`).
- Forum topics: `messages.topic_id` (General = 1, NULL outside forums; derived from
  `reply_to.forum_topic` in `message_extract.topic_id_of`) and `chats.is_forum`. Topic
  titles live in `forum_topics`, kept current by `services/forum_topics.py: TopicTracker`
  (fetches all topics on the first message from a forum chat per process, then new ones;
  topic create/edit service messages arrive via an `events.Raw` handler in the recorder).
- Chat ids are Telethon marked ids. A private chat is a `chats` row of type `private` whose
  id is the other person's user id and whose title is their name (migration 0007 widened the
  type check). Deletions in basic groups and private chats arrive without a chat id and are
  matched by message id across chats of type `group` and `private` (they share the
  account's one message id sequence).
- Private chats keep one day of history. The trimming is done by the web service's nightly
  purge, not by the recorder: see `/storage` below.
- If PostgreSQL is down the queue buffers (10 000 events, 256 MiB of blobs) and the bot
  keeps running; the oldest events are dropped with a stderr log when the buffer fills.

Design spec: `docs/superpowers/specs/2026-09-13-message-archive-design.md`.

### Web viewer (`web/`)

`kodzu_thon.web` is a separate FastAPI service (its own `Dockerfile.web`, compose service
`kodzuthon.web`) that reads the archive. It imports only `kodzu_thon.db` (for
`SCHEMA_VERSION`) — never handlers/services — so its image installs just the `web` extras.

- `web/repository.py` holds every SQL statement (parameterized asyncpg, rows as dicts with
  JSONB decoded); `tests/unit/web/fake_repo.py` mirrors its interface in memory for route tests.
- `web/auth.py` (argon2id, sessions hashed with SHA-256 in `web_sessions`, TOTP with replay
  protection in `web_totp_state`, rate limits from `web_login_attempts`) and `web/security.py`
  (cookie, CSRF, `require_authed` dependency, security headers) implement the OWASP controls
  from the design spec §6. Every route except `/login`, `/login/totp`, `/healthz` and `/static`
  requires an authed session.
- Templates are Jinja2 with autoescape. The only JavaScript is `static/graph.js` (see `/graph`) and `static/chat-picker.js`, which
  turns the filter form's chat `<select data-picker>` into a type-to-filter list (the plain
  select works without it; `routes/common.py: chat_options` sorts it by title). The CSP is
  `script-src 'none'` unless a template calls `csp_nonce()` for its `<script nonce>` tag
  (`security.csp_nonce`); then that response allows only that nonce. Never `'self'`: `/media`
  serves uploaded files. Inline styles stay forbidden, so scripts style through classes. Text is
  rendered through `web/textfmt.py` (escape, `http(s)`-only linkify, `nl2br`).
- The `edited (n)` badge in a chat timeline links to the message's permalink page
  (`/chats/{id}/messages/{id}`), where the full edit history and raw JSON actually render —
  it is not shown inline in the timeline, since the timeline query doesn't join
  `message_edits` and inlining it there would mean an extra query per row.
- Deleted and edited messages across all chats share one page, `/changes` (`show=deleted|edited`
  tabs; `/deleted` redirects there). Feed pages use a two-column `.split` layout: messages on
  the left, the filter form (and on a chat page the activity chart) in a side column.
- Defaults live in `web/routes/common.py: filters_dependency`: pages with a "Since" input
  (chat timeline, search, user profile) show the last 30 days when `since` is absent from the
  URL, and a blank `since=` means all time; the chat timeline also hides bots unless the URL
  says `nobots=0` (the form sends a hidden `nobots=0` ahead of the checkbox), and so does
  `/changes`: every page that shows the "hide messages from bots" box has it ticked by
  default. `/changes` narrows by chat kind with one checkbox per `repository.CHAT_KINDS`
  entry (chats, channels, private); none or all ticked means no filter. Web unit tests
  therefore pin the clock to the fixtures' `NOW` (`tests/unit/web/conftest.py: pinned_clock`).
- The chat page's activity chart (`web/chart.py`, `templates/activity_chart.html`) is inline
  SVG styled only through CSS classes and presentation attributes, since the CSP forbids
  scripts and inline styles.
- `/graph` draws chats and the people they share (`web/graph.py`, `templates/graph.html`). A
  "member" is a user with at least one recorded message in the chat — there are no member
  lists in the archive. The layout is computed server-side and is deterministic; bots and the
  account owner are excluded in `repository.SHARED_MEMBERS`, and so are private chats.
  That query is too slow for a page request on the production archive (it timed out), so
  it never runs in one: `web/members_cache.py: SharedMembersCache` runs it in a background
  task without the statement timeout, keeps the rows in memory, and refreshes them when
  older than 6 hours. The lifespan warms it up; until the first result the page says the
  graph is being computed.
  The page narrows the cached rows per request (`graph.focus`, no SQL): `chat=` (repeated)
  shows only those chats, `near=1` adds the other chats of their members, `min=N` keeps
  people in at least N shown chats, `nodots=1` drops the dots. Exactly one `chat=` is a star
  (`shared_members_graph(centre=)`, `_layout_star`): that chat in the middle, the other chats
  of its members on rings around it, each numbered by what it shares with the centre. A chat's
  circle links to that star (`/graph?chat=ID`), not to the chat; the chosen chats' pages are
  linked above the picture ("Open chat") and from the tables. With at most `graph.NAMED_DOTS`
  people to draw, each is a named row of a list instead of a bare dot. `graph.chat_options` feeds
  the chooser from the unfocused rows. Under the picture a People table names everyone
  (first `routes/graph.py: PEOPLE_LIMIT` rows). `static/graph.js` (nonce, like the chat
  picker) zooms and pans by rewriting the SVG `viewBox` and adds a filter box over the chat
  list; the page works without it. Zooming spreads nodes apart without enlarging them: every
  node is a `translate` group holding a `.unzoom` group that CSS scales by `--unzoom`, which
  the script sets on the svg through CSSOM (allowed by the CSP, unlike style attributes);
  lines use `vector-effect="non-scaling-stroke"`. The script also shows people's names (class
  `names` on the svg) once no more than `NAMES_IN_VIEW` dots are in view.
- `/storage` purges stored media and hands the disk space back (`web/routes/storage.py`,
  `web/maintenance.py`, `templates/storage.html`). The purge removes blobs older than N hours
  (default 24) that no kept message points at; by default media of messages deleted in
  Telegram is kept, and profile photos and edit-history media (`message_edits.old_media_blob_id`)
  are always kept. Purged messages get `media_blob_id = NULL` and `media_meta.skipped =
  'purged'`, so the recorder does not fetch them again (edits keep the marker, `MESSAGE_MEDIA_IS_CURRENT`
  treats it as current, `ATTACH_MESSAGE_BLOB` refuses it). It runs as one background
  asyncio job (state in memory, reload to see progress) and works only with a writable web role;
  `VACUUM FULL blobs` is a separate button and needs the table owner. Migration 0006 indexes the
  four FK columns that reference `blobs`; without them each deleted blob seq-scans `messages`.
  The same purge runs nightly at `WEB_AUTO_PURGE_AT` (local `HH:MM`, default `04:00`, `off`
  disables) via `maintenance.nightly_purge_loop`, started in the web lifespan; it uses the page
  defaults, is skipped (stderr log) without rights or while another job runs, and never vacuums.
  The nightly run (only it, never the page's button) first trims private chats:
  `repository.PURGE_PRIVATE_HISTORY` deletes private messages older than
  `maintenance.PRIVATE_HISTORY_HOURS` (24) that were neither deleted in Telegram nor edited;
  the media purge that follows then finds their media unreferenced. It needs `DELETE` on
  `messages` (`maintenance_rights()["can_delete_messages"]`), else that step is skipped.
- The page also shows the whole database's size and an estimated message count
  (`pg_class.reltuples`, never `count(*)`: the table is large and the disk is slow).
- A private chat's page has a "Clear history" form (`POST /chats/{id}/clear`,
  `repository.clear_chat_history`): it deletes all of that chat's messages, deleted and
  edited ones included, their edit history and the media nothing else references, in one
  transaction that locks the chat row to hold the recorder back. The chat row itself stays.
  The route 404s for any other chat type.
- The web service never migrates. On startup `web/app.py: wait_for_schema` polls until the
  recorder has brought the schema to `SCHEMA_VERSION` (logging why it is waiting), and gives
  up after 30 minutes; so both containers can be deployed together.
- CLI: `python -m kodzu_thon.web [serve | hash-password | totp-secret]`.

### Speech pipeline (`speech/*.py`)

Modules shell out to `ffmpeg` and `ffprobe` to synthesize, merge, and compose audio/video. Filenames are generated internally (timestamps, UUIDs). User-controlled text is escaped before interpolation. Output files go to `media/` and are deleted after sending.

### Air-alarm map (`services/air_alarm_*.py`)

Loads Ukrainian oblast polygons from `media/ukraine-with-regions_1530.geojson` at import time, then on each `ppo` invocation fetches alarm state and renders an oblast-colored Basemap PNG.

### Session, secrets, network boundaries

- `session_data/session_name.session` is the Telegram auth state — kept in the `kodzuthon-session` Docker volume. Losing it means re-running interactive login.
- `.env` (gitignored) supplies `TELETHON_API_ID`, `TELETHON_API_HASH`, and `GEMINI_API_KEY`.

## Testing

Test stack: pytest + pytest-asyncio + pytest-mock + freezegun. All I/O is mocked at library boundaries.

```bash
pip install -e ".[dev,web]"
pytest -v
ruff check src tests
```

Integration tests (`tests/integration`, marker `integration`) run only when `TEST_DATABASE_URL`
points at a disposable database whose name contains `test`; see README.
