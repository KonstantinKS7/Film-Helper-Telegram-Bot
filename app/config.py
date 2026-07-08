from dataclasses import dataclass
import os
from pathlib import Path

from dotenv import load_dotenv


BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DATABASE_URL = f"sqlite+aiosqlite:///{(BASE_DIR / 'filmhelper.db').as_posix()}"

load_dotenv(BASE_DIR / ".env")


@dataclass(frozen=True)
class Settings:
    bot_token: str
    tmdb_api_key: str
    database_url: str = DEFAULT_DATABASE_URL
    tmdb_api_base_url: str = "https://api.themoviedb.org/3"
    tmdb_image_base_url: str = "https://image.tmdb.org/t/p/w500"


def get_settings() -> Settings:
    bot_token = os.getenv("BOT_TOKEN", "")
    tmdb_api_key = os.getenv("TMDB_API_KEY", "")
    database_url = resolve_database_url(os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL))
    tmdb_api_base_url = os.getenv("TMDB_API_BASE_URL", "https://api.themoviedb.org/3")
    tmdb_image_base_url = os.getenv("TMDB_IMAGE_BASE_URL", "https://image.tmdb.org/t/p/w500")

    if not bot_token:
        raise RuntimeError("BOT_TOKEN is not set")
    if not tmdb_api_key:
        raise RuntimeError("TMDB_API_KEY is not set")

    return Settings(
        bot_token=bot_token,
        tmdb_api_key=tmdb_api_key,
        database_url=database_url,
        tmdb_api_base_url=tmdb_api_base_url,
        tmdb_image_base_url=tmdb_image_base_url,
    )


def resolve_database_url(database_url: str) -> str:
    prefix = "sqlite+aiosqlite:///"
    if not database_url.startswith(prefix):
        return database_url

    raw_path = database_url.removeprefix(prefix)
    if raw_path == ":memory:":
        return database_url

    db_path = Path(raw_path)
    if db_path.is_absolute():
        return database_url

    absolute_path = (BASE_DIR / db_path).resolve()
    return f"{prefix}{absolute_path.as_posix()}"
