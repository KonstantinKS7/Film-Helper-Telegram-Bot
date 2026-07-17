from functools import lru_cache
import json
import struct
from typing import Any
import zlib

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import (
    BufferedInputFile,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    Message,
)


TELEGRAM_CAPTION_LIMIT = 1024
CAPTION_SAFETY_MARGIN = 8


def build_movie_caption(
    movie: dict[str, Any],
    *,
    footer: str = "",
) -> str:
    title = str(movie.get("title") or "Без названия")
    year = movie.get("year") or "год неизвестен"
    rating = float(
        movie.get("tmdb_rating")
        or movie.get("vote_average")
        or movie.get("rating")
        or 0
    )
    rating_text = f"{rating:.1f}/10" if rating > 0 else "нет оценки"
    genres = _parse_genres(movie.get("genres"))
    if not genres:
        genres = ["не указаны"]
    header = (
        f"{title} ({year})\n"
        f"⭐ TMDB: {rating_text}\n"
        f"Жанры: {', '.join(genres)}\n\n"
    )
    overview = str(movie.get("overview") or "Описание пока не найдено.")
    footer_text = f"\n\n{footer}" if footer else ""
    return header + _fit_text(
        overview,
        (
            TELEGRAM_CAPTION_LIMIT
            - CAPTION_SAFETY_MARGIN
            - len(header)
            - len(footer_text)
        ),
    ) + footer_text


async def send_movie_card(
    message: Message,
    movie: dict[str, Any] | None,
    *,
    caption: str | None = None,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> Message:
    rendered_caption = caption if caption is not None else build_movie_caption(movie or {})
    photo = _photo_source(movie)
    try:
        return await message.answer_photo(
            photo=photo,
            caption=rendered_caption,
            reply_markup=reply_markup,
        )
    except TelegramBadRequest:
        if not movie or not movie.get("poster_url"):
            raise
        return await message.answer_photo(
            photo=_placeholder_photo(),
            caption=rendered_caption,
            reply_markup=reply_markup,
        )


async def edit_movie_card(
    message: Message,
    movie: dict[str, Any] | None,
    *,
    caption: str | None = None,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> None:
    rendered_caption = caption if caption is not None else build_movie_caption(movie or {})
    media = InputMediaPhoto(
        media=_photo_source(movie),
        caption=rendered_caption,
    )
    try:
        await message.edit_media(media=media, reply_markup=reply_markup)
    except TelegramBadRequest:
        if not movie or not movie.get("poster_url"):
            raise
        await message.edit_media(
            media=InputMediaPhoto(
                media=_placeholder_photo(),
                caption=rendered_caption,
            ),
            reply_markup=reply_markup,
        )


def _photo_source(movie: dict[str, Any] | None) -> str | BufferedInputFile:
    if movie and movie.get("poster_url"):
        return str(movie["poster_url"])
    return _placeholder_photo()


def _placeholder_photo() -> BufferedInputFile:
    return BufferedInputFile(
        _placeholder_png(),
        filename="filmhelper-placeholder.png",
    )


@lru_cache(maxsize=1)
def _placeholder_png() -> bytes:
    width = 600
    height = 900
    color = bytes((23, 32, 51))
    raw_scanline = b"\x00" + color * width
    raw = raw_scanline * height
    signature = b"\x89PNG\r\n\x1a\n"
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        signature
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(raw, level=9))
        + _png_chunk(b"IEND", b"")
    )


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    checksum = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return (
        struct.pack(">I", len(data))
        + chunk_type
        + data
        + struct.pack(">I", checksum)
    )


def _parse_genres(raw_genres: Any) -> list[str]:
    if not raw_genres:
        return []
    if isinstance(raw_genres, list):
        return [str(genre) for genre in raw_genres if genre]
    if isinstance(raw_genres, tuple):
        return [str(genre) for genre in raw_genres if genre]
    if isinstance(raw_genres, str):
        try:
            parsed = json.loads(raw_genres)
        except (TypeError, json.JSONDecodeError):
            return []
        if isinstance(parsed, list):
            return [str(genre) for genre in parsed if genre]
    return []


def _fit_text(text: str, limit: int) -> str:
    if limit <= 3:
        return "..."
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."
