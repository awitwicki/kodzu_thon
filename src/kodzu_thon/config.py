import os
from dataclasses import dataclass


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Settings:
    api_id: int
    api_hash: str
    gemini_api_key: str
    session_path: str = "session_data/session_name"
    influx_host: str = "monitoring_influxdb"
    influx_port: int = 8086
    influx_db: str = "bots"
    geojson_path: str = "media/ukraine-with-regions_1530.geojson"
    media_dir: str = "media"
    img_dir: str = "img"
    version: str = "v1.27.0"
    bio_update_interval_s: int = 300
    database_url: str | None = None
    record_media_max_bytes: int = 5 * 1024 * 1024
    record_private_chats: bool = True
    record_bot_messages: bool = False

    @classmethod
    def from_env(cls) -> "Settings":
        def required(name: str) -> str:
            v = os.environ.get(name)
            if not v:
                raise ConfigError(f"Missing required env var: {name}")
            return v

        def flag(name: str, default: bool) -> bool:
            v = os.environ.get(name, "").strip().lower()
            if not v:
                return default
            if v in ("1", "true", "yes", "on"):
                return True
            if v in ("0", "false", "no", "off"):
                return False
            raise ConfigError(f"{name} must be true or false, got {v!r}")

        return cls(
            api_id=int(required("TELETHON_API_ID")),
            api_hash=required("TELETHON_API_HASH"),
            gemini_api_key=required("GEMINI_API_KEY"),
            session_path=os.environ.get("SESSION_PATH", cls.session_path),
            influx_host=os.environ.get("INFLUX_HOST", cls.influx_host),
            influx_port=int(os.environ.get("INFLUX_PORT", cls.influx_port)),
            database_url=os.environ.get("DATABASE_URL") or None,
            record_media_max_bytes=int(
                os.environ.get("RECORD_MEDIA_MAX_BYTES", cls.record_media_max_bytes)
            ),
            record_private_chats=flag("RECORD_PRIVATE_CHATS", cls.record_private_chats),
            record_bot_messages=flag("RECORD_BOT_MESSAGES", cls.record_bot_messages),
        )
