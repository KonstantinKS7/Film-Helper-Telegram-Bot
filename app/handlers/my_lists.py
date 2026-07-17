import json
from typing import Any, Literal

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app.db.crud import (
    cache_movie,
    get_disliked_movies,
    get_or_create_user,
    get_planned_movies,
    get_watched_movie_list,
    remove_user_movie,
)
from app.db.session import async_session
from app.services.tmdb_client import TmdbClient, TmdbUnavailableError


router = Router(name="my_lists")

ListType = Literal["watched", "planned", "disliked"]

PAGE_SIZE = 5
LIST_SETTINGS: dict[ListType, dict[str, str]] = {
    "watched": {
        "title": "🎬 Просмотренные фильмы",
        "empty": "Ты ещё не добавлял просмотренные фильмы. Начни с /add.",
        "page_prefix": "mypage",
        "expand_prefix": "mv_exp",
        "collapse_prefix": "mv_col",
    },
    "planned": {
        "title": "📋 В планах",
        "empty": "В планах пока пусто. Добавь фильмы из рекомендаций через /recommend.",
        "page_prefix": "plpage",
        "expand_prefix": "pl_exp",
        "collapse_prefix": "pl_col",
    },
    "disliked": {
        "title": "🚫 Не хочу смотреть",
        "empty": "Здесь пока пусто. В рекомендациях можно нажать «Не хочу смотреть».",
        "page_prefix": "dlpage",
        "expand_prefix": "dl_exp",
        "collapse_prefix": "dl_col",
    },
}


@router.message(Command("planned"))
async def cmd_planned(message: Message) -> None:
    await send_movie_list(message, "planned", page=0)


@router.message(Command("disliked"))
async def cmd_disliked(message: Message) -> None:
    await send_movie_list(message, "disliked", page=0)


@router.callback_query(F.data.startswith("mypage:"))
async def callback_watched_page(callback: CallbackQuery) -> None:
    await update_movie_list(callback, "watched")


@router.callback_query(F.data.startswith("plpage:"))
async def callback_planned_page(callback: CallbackQuery) -> None:
    await update_movie_list(callback, "planned")


@router.callback_query(F.data.startswith("dlpage:"))
async def callback_disliked_page(callback: CallbackQuery) -> None:
    await update_movie_list(callback, "disliked")


@router.callback_query(F.data.startswith("mv_exp:") | F.data.startswith("mv_col:"))
async def callback_watched_expand(callback: CallbackQuery) -> None:
    await update_movie_list(callback, "watched")


@router.callback_query(F.data.startswith("pl_exp:") | F.data.startswith("pl_col:"))
async def callback_planned_expand(callback: CallbackQuery) -> None:
    await update_movie_list(callback, "planned")


@router.callback_query(F.data.startswith("dl_exp:") | F.data.startswith("dl_col:"))
async def callback_disliked_expand(callback: CallbackQuery) -> None:
    await update_movie_list(callback, "disliked")


@router.callback_query(F.data.startswith("restore_pl:"))
async def callback_restore_planned(callback: CallbackQuery) -> None:
    await restore_movie(callback, "planned")


@router.callback_query(F.data.startswith("restore_dl:"))
async def callback_restore_disliked(callback: CallbackQuery) -> None:
    await restore_movie(callback, "disliked")


async def send_movie_list(message: Message, list_type: ListType, page: int = 0) -> None:
    if message.from_user is None:
        await message.answer("Не удалось определить пользователя Telegram.")
        return

    async with async_session() as session:
        await get_or_create_user(session, message.from_user.id, message.from_user.username)
        movies = await fetch_movie_list(session, message.from_user.id, list_type)
        await hydrate_missing_movies(session, movies)
        await session.commit()

    if not movies:
        await message.answer(LIST_SETTINGS[list_type]["empty"])
        return

    text, keyboard = render_movie_list(movies, page=page, list_type=list_type)
    await message.answer(text, reply_markup=keyboard)


async def update_movie_list(callback: CallbackQuery, list_type: ListType) -> None:
    if callback.message is None or callback.from_user is None or callback.data is None:
        await callback.answer()
        return

    page, expanded_tmdb_id = parse_list_callback(callback.data)
    async with async_session() as session:
        movies = await fetch_movie_list(session, callback.from_user.id, list_type)
        await hydrate_missing_movies(session, movies)
        await session.commit()

    if not movies:
        await callback.message.edit_text(LIST_SETTINGS[list_type]["empty"])
        await callback.answer()
        return

    text, keyboard = render_movie_list(
        movies,
        page=page,
        list_type=list_type,
        expanded_tmdb_id=expanded_tmdb_id,
    )
    await callback.message.edit_text(text, reply_markup=keyboard)
    await callback.answer()


async def restore_movie(callback: CallbackQuery, list_type: Literal["planned", "disliked"]) -> None:
    if callback.message is None or callback.from_user is None or callback.data is None:
        await callback.answer()
        return

    tmdb_id = int(callback.data.split(":", maxsplit=1)[1])
    async with async_session() as session:
        if list_type == "planned":
            await remove_user_movie(
                session,
                callback.from_user.id,
                tmdb_id,
                expected_status="planned",
            )
            movies = await get_planned_movies(session, callback.from_user.id)
            message_text = "Фильм убран из планов."
        else:
            await remove_user_movie(
                session,
                callback.from_user.id,
                tmdb_id,
                expected_status="disliked",
            )
            movies = await get_disliked_movies(session, callback.from_user.id)
            message_text = "Фильм возвращён в рекомендации."
        await hydrate_missing_movies(session, movies)
        await session.commit()

    if not movies:
        await callback.message.edit_text(LIST_SETTINGS[list_type]["empty"])
    else:
        text, keyboard = render_movie_list(movies, page=0, list_type=list_type)
        await callback.message.edit_text(text, reply_markup=keyboard)
    await callback.answer(message_text)


async def fetch_movie_list(session, user_id: int, list_type: ListType) -> list[dict[str, Any]]:
    if list_type == "watched":
        return await get_watched_movie_list(session, user_id)
    if list_type == "planned":
        return await get_planned_movies(session, user_id)
    return await get_disliked_movies(session, user_id)


async def hydrate_missing_movies(session, movies: list[dict[str, Any]]) -> None:
    tmdb_client = TmdbClient()
    for movie in movies:
        if not needs_hydration(movie):
            continue
        try:
            details = await tmdb_client.get_movie_details(int(movie["tmdb_id"]))
        except TmdbUnavailableError:
            return
        if not details:
            continue
        await cache_movie(session, details)
        movie.update(
            {
                "title": details.get("title") or movie["title"],
                "year": details.get("year"),
                "poster_url": details.get("poster_url"),
                "overview": details.get("overview") or "",
                "genres": json.dumps(details.get("genres", []), ensure_ascii=False),
            },
        )


def needs_hydration(movie: dict[str, Any]) -> bool:
    return str(movie.get("title", "")).startswith("TMDB #") or not movie.get("overview")


def render_movie_list(
    movies: list[dict[str, Any]],
    page: int,
    list_type: ListType,
    expanded_tmdb_id: int | None = None,
) -> tuple[str, InlineKeyboardMarkup]:
    page_count = max(1, (len(movies) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, page_count - 1))
    start = page * PAGE_SIZE
    page_movies = movies[start : start + PAGE_SIZE]
    settings = LIST_SETTINGS[list_type]

    lines = [f"{settings['title']} · страница {page + 1}/{page_count}", ""]
    keyboard_rows: list[list[InlineKeyboardButton]] = []

    for index, movie in enumerate(page_movies, start=start + 1):
        lines.append(format_movie_line(index, movie, list_type))
        is_expanded = expanded_tmdb_id == movie["tmdb_id"]
        if is_expanded:
            lines.append(format_expanded_overview(movie))

        prefix = settings["collapse_prefix"] if is_expanded else settings["expand_prefix"]
        button_text = f"Свернуть {index}" if is_expanded else f"Подробнее {index}"
        row = [
            InlineKeyboardButton(
                text=button_text,
                callback_data=f"{prefix}:{movie['tmdb_id']}:{page}",
            ),
        ]
        if list_type == "planned":
            row.append(
                InlineKeyboardButton(
                    text="Убрать из планов",
                    callback_data=f"restore_pl:{movie['tmdb_id']}",
                ),
            )
        elif list_type == "disliked":
            row.append(
                InlineKeyboardButton(
                    text="Вернуть",
                    callback_data=f"restore_dl:{movie['tmdb_id']}",
                ),
            )
        keyboard_rows.append(row)

    nav_buttons = []
    if page > 0:
        nav_buttons.append(
            InlineKeyboardButton(
                text="Назад",
                callback_data=f"{settings['page_prefix']}:{page - 1}",
            ),
        )
    if page < page_count - 1:
        nav_buttons.append(
            InlineKeyboardButton(
                text="Вперёд",
                callback_data=f"{settings['page_prefix']}:{page + 1}",
            ),
        )
    if nav_buttons:
        keyboard_rows.append(nav_buttons)

    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=keyboard_rows)


def format_movie_line(index: int, movie: dict[str, Any], list_type: ListType) -> str:
    title = movie["title"]
    year = f" ({movie['year']})" if movie.get("year") else ""
    if list_type == "watched":
        rating = movie.get("rating")
        rating_text = f" — оценка {rating:g}/10" if rating is not None else ""
        return f"{index}. {title}{year}{rating_text}"
    return f"{index}. {title}{year}"


def format_expanded_overview(movie: dict[str, Any]) -> str:
    genres = parse_genres(movie.get("genres"))
    genres_text = ", ".join(genres) if genres else "не указаны"
    overview = movie.get("overview") or "Описание пока не найдено."
    return f"   Жанры: {genres_text}\n   {shorten(overview, 650)}"


def parse_list_callback(callback_data: str) -> tuple[int, int | None]:
    parts = callback_data.split(":")
    if len(parts) == 2:
        return int(parts[1]), None
    # Для раскрытия хранится tmdb_id и страница, чтобы не терять текущую пагинацию.
    tmdb_id = int(parts[1])
    page = int(parts[2]) if len(parts) > 2 else 0
    if "_col" in parts[0]:
        return page, None
    return page, tmdb_id


def parse_genres(raw_genres: str | list[str] | None) -> list[str]:
    if not raw_genres:
        return []
    if isinstance(raw_genres, list):
        return [str(item) for item in raw_genres]
    try:
        genres = json.loads(raw_genres)
    except json.JSONDecodeError:
        return []
    if not isinstance(genres, list):
        return []
    return [str(item) for item in genres]


def shorten(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."
