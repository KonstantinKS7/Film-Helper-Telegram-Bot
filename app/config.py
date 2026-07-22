from dataclasses import dataclass
import os
from pathlib import Path

from dotenv import load_dotenv


BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DATABASE_PATH = BASE_DIR / "filmhelper.db"
SURVEY_PROMPT_COOLDOWN_HOURS = 24

load_dotenv(BASE_DIR / ".env")


@dataclass(frozen=True)
class Settings:
    bot_token: str
    tmdb_api_key: str
    admin_id: int | None = None
    database_path: Path = DEFAULT_DATABASE_PATH
    tmdb_api_base_url: str = "https://api.themoviedb.org/3"
    tmdb_image_base_url: str = "https://image.tmdb.org/t/p/w500"
    tmdb_proxy_url: str | None = None

    @property
    def database_url(self) -> str:
        return f"sqlite+aiosqlite:///{self.database_path.as_posix()}"


def get_settings() -> Settings:
    bot_token = os.getenv("BOT_TOKEN", "")
    tmdb_api_key = os.getenv("TMDB_API_KEY", "")
    database_path = resolve_database_path(os.getenv("DATABASE_PATH", str(DEFAULT_DATABASE_PATH)))
    tmdb_api_base_url = os.getenv("TMDB_API_BASE_URL", "https://api.themoviedb.org/3")
    tmdb_image_base_url = os.getenv("TMDB_IMAGE_BASE_URL", "https://image.tmdb.org/t/p/w500")
    tmdb_proxy_url = os.getenv("TMDB_PROXY_URL", "").strip() or None
    admin_id = _parse_optional_int("ADMIN_ID")

    if not bot_token:
        raise RuntimeError("BOT_TOKEN is not set")
    if not tmdb_api_key:
        raise RuntimeError("TMDB_API_KEY is not set")

    return Settings(
        bot_token=bot_token,
        tmdb_api_key=tmdb_api_key,
        admin_id=admin_id,
        database_path=database_path,
        tmdb_api_base_url=tmdb_api_base_url,
        tmdb_image_base_url=tmdb_image_base_url,
        tmdb_proxy_url=tmdb_proxy_url,
    )


def resolve_database_path(database_path: str | Path) -> Path:
    db_path = Path(database_path).expanduser()
    if db_path.is_absolute():
        return db_path.resolve()

    return (BASE_DIR / db_path).resolve()


def _parse_optional_int(name: str) -> int | None:
    raw_value = os.getenv(name, "").strip()
    if not raw_value:
        return None
    try:
        value = int(raw_value)
    except ValueError as error:
        raise RuntimeError(f"{name} must be an integer") from error
    if value <= 0:
        raise RuntimeError(f"{name} must be a positive integer")
    return value
