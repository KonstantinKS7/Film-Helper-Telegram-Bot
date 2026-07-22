from typing import Any, Literal

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import crud
from app.db.session import async_session
from app.keyboards.inline import (
    MovieListCallback,
    movie_list_card_keyboard,
    movie_list_keyboard,
    movie_list_rating_keyboard,
)
from app.recommender_settings import (
    LIST_PAGE_SIZE,
    MOVIE_RATING_MAX,
    MOVIE_RATING_MIN,
)
from app.services import activity
from app.services.tmdb_client import TmdbClient, TmdbUnavailableError
from app.ui.movie_cards import (
    build_movie_caption,
    edit_movie_card,
    send_movie_card,
)


router = Router(name="my_lists")

ListType = Literal["watched", "planned", "disliked"]
LIST_TYPE_BY_CODE: dict[str, ListType] = {
    "w": "watched",
    "p": "planned",
    "d": "disliked",
}
LIST_SETTINGS: dict[ListType, dict[str, str]] = {
    "watched": {
        "title": "🎬 Просмотренные фильмы",
        "empty": (
            "Ты ещё не добавлял просмотренные фильмы. "
            "Найди первый через /add и поставь оценку."
        ),
    },
    "planned": {
        "title": "📌 В планах",
        "empty": (
            "В планах пока пусто. Открой /recommend и нажми "
            "«📌 В планы» у интересного фильма."
        ),
    },
    "disliked": {
        "title": "👎 Не нравится",
        "empty": (
            "Здесь пока пусто. Фильмы появляются после кнопки "
            "«👎 Не нравится» в рекомендациях."
        ),
    },
}


@router.message(Command("planned"))
async def cmd_planned(message: Message) -> None:
    await send_movie_list(message, "planned", page=0)


@router.message(Command("disliked"))
async def cmd_disliked(message: Message) -> None:
    await send_movie_list(message, "disliked", page=0)


@router.callback_query(MovieListCallback.filter())
async def callback_movie_list(
    callback: CallbackQuery,
    callback_data: MovieListCallback,
) -> None:
    if callback.message is None or callback.from_user is None:
        await callback.answer()
        return
    list_type = LIST_TYPE_BY_CODE.get(callback_data.kind)
    if list_type is None:
        await callback.answer("Неизвестный список")
        return

    if callback_data.action in {"g", "b"}:
        await callback.answer()
        await _edit_movie_list(
            callback.message,
            callback.from_user.id,
            list_type,
            callback_data.page,
        )
        return

    movie = await _load_list_movie(
        callback.from_user.id,
        list_type,
        callback_data.movie,
    )
    if movie is None:
        await callback.answer("Список уже изменился.")
        await _edit_movie_list(
            callback.message,
            callback.from_user.id,
            list_type,
            callback_data.page,
        )
        return

    if callback_data.action == "o":
        await edit_movie_card(
            callback.message,
            movie,
            caption=_list_card_caption(movie, list_type),
            reply_markup=movie_list_card_keyboard(
                list_type,
                callback_data.page,
                callback_data.movie,
            ),
        )
        await callback.answer()
        return

    if callback_data.action in {"m", "e"}:
        allowed = (
            callback_data.action == "m" and list_type == "planned"
        ) or (
            callback_data.action == "e" and list_type == "watched"
        )
        if not allowed:
            await callback.answer("Действие больше недоступно.")
            return
        await callback.message.edit_reply_markup(
            reply_markup=movie_list_rating_keyboard(
                list_type,
                callback_data.page,
                callback_data.movie,
            )
        )
        await callback.answer("Выбери оценку от 0 до 10")
        return

    answer_text = await _mutate_list_movie(
        callback.from_user.id,
        list_type,
        callback_data,
        movie,
    )
    if answer_text is None:
        await callback.answer("Действие больше недоступно.")
        return
    await callback.answer(answer_text)
    await _edit_movie_list(
        callback.message,
        callback.from_user.id,
        list_type,
        callback_data.page,
    )


async def send_movie_list(
    message: Message,
    list_type: ListType,
    page: int = 0,
) -> None:
    if message.from_user is None:
        await message.answer("Не удалось определить пользователя Telegram.")
        return

    caption, keyboard, _ = await _load_rendered_list(
        message.from_user.id,
        message.from_user.username,
        list_type,
        page,
    )
    await send_movie_card(
        message,
        None,
        caption=caption,
        reply_markup=keyboard,
    )


async def _edit_movie_list(
    message: Message,
    user_id: int,
    list_type: ListType,
    page: int,
) -> None:
    caption, keyboard, _ = await _load_rendered_list(
        user_id,
        None,
        list_type,
        page,
    )
    await edit_movie_card(
        message,
        None,
        caption=caption,
        reply_markup=keyboard,
    )


async def _load_rendered_list(
    user_id: int,
    username: str | None,
    list_type: ListType,
    page: int,
) -> tuple[str, InlineKeyboardMarkup | None, int]:
    async with async_session() as session:
        await crud.get_or_create_user(session, user_id, username)
        movies = await fetch_movie_list(session, user_id, list_type)
        page = clamp_page(page, len(movies))
        start = page * LIST_PAGE_SIZE
        page_movies = movies[start : start + LIST_PAGE_SIZE]
        await hydrate_missing_movies(session, page_movies)
        await session.commit()

    return render_movie_list(movies, page, list_type)


async def _load_list_movie(
    user_id: int,
    list_type: ListType,
    tmdb_id: int,
) -> dict[str, Any] | None:
    async with async_session() as session:
        movies = await fetch_movie_list(session, user_id, list_type)
        movie = next(
            (
                item
                for item in movies
                if int(item["tmdb_id"]) == tmdb_id
            ),
            None,
        )
        if movie is None:
            return None
        await hydrate_missing_movies(session, [movie])
        await session.commit()
        return movie


async def _mutate_list_movie(
    user_id: int,
    list_type: ListType,
    callback_data: MovieListCallback,
    movie: dict[str, Any],
) -> str | None:
    async with async_session() as session:
        activity_action: str | None = None
        activity_payload: dict[str, Any] | None = None
        if callback_data.action == "x" and list_type in {"planned", "watched"}:
            await crud.remove_user_movie(
                session,
                user_id,
                callback_data.movie,
                expected_status=list_type,
            )
            answer_text = (
                "Фильм убран из планов."
                if list_type == "planned"
                else "Фильм удалён из просмотренных."
            )
        elif callback_data.action == "u" and list_type == "disliked":
            await crud.remove_user_movie(
                session,
                user_id,
                callback_data.movie,
                expected_status="disliked",
            )
            await crud.clear_shown_recommendation(
                session,
                user_id,
                callback_data.movie,
            )
            answer_text = "Фильм снова может появляться в рекомендациях."
            activity_action = "restored_from_disliked"
            activity_payload = {"tmdb_id": callback_data.movie}
        elif callback_data.action == "v" and list_type in {"planned", "watched"}:
            if not (
                MOVIE_RATING_MIN
                <= callback_data.value
                <= MOVIE_RATING_MAX
            ):
                return None
            await crud.cache_movie(session, movie)
            await crud.set_status(
                session,
                user_id,
                callback_data.movie,
                status="watched",
                rating=callback_data.value,
            )
            answer_text = f"Оценка {callback_data.value}/10 сохранена."
            activity_action = "marked_watched"
            activity_payload = {
                "tmdb_id": callback_data.movie,
                "rating": callback_data.value,
                "source": "list",
            }
        else:
            return None
        await session.commit()
        if activity_action is not None:
            await activity.log_activity(
                user_id,
                activity_action,
                activity_payload,
                session=session,
            )
        return answer_text


async def fetch_movie_list(
    session: AsyncSession,
    user_id: int,
    list_type: ListType,
) -> list[dict[str, Any]]:
    if list_type == "watched":
        return await crud.get_watched_movie_list(session, user_id)
    if list_type == "planned":
        return await crud.get_planned_movies(session, user_id)
    return await crud.get_disliked_movies(session, user_id)


async def hydrate_missing_movies(
    session: AsyncSession,
    movies: list[dict[str, Any]],
) -> None:
    tmdb_client = TmdbClient()
    for movie in movies:
        if not needs_hydration(movie):
            continue
        try:
            details = await tmdb_client.get_movie_details(int(movie["tmdb_id"]))
        except TmdbUnavailableError:
            break
        if not details:
            continue
        await crud.cache_movie(session, details)
        movie.update(
            {
                "title": details.get("title") or movie["title"],
                "year": details.get("year"),
                "poster_url": details.get("poster_url"),
                "overview": details.get("overview") or "",
                "genres": details.get("genres") or [],
                "tmdb_rating": details.get("vote_average"),
            }
        )


def needs_hydration(movie: dict[str, Any]) -> bool:
    return str(movie.get("title", "")).startswith("TMDB #")


def render_movie_list(
    movies: list[dict[str, Any]],
    page: int,
    list_type: ListType,
) -> tuple[str, InlineKeyboardMarkup | None, int]:
    page = clamp_page(page, len(movies))
    page_count = max(1, (len(movies) + LIST_PAGE_SIZE - 1) // LIST_PAGE_SIZE)
    settings = LIST_SETTINGS[list_type]
    if not movies:
        return settings["empty"], None, page

    start = page * LIST_PAGE_SIZE
    page_movies = movies[start : start + LIST_PAGE_SIZE]
    lines = [settings["title"], ""]
    numbered_movies: list[tuple[int, int]] = []
    for number, movie in enumerate(page_movies, start=start + 1):
        lines.append(format_movie_line(number, movie, list_type))
        numbered_movies.append((number, int(movie["tmdb_id"])))
    lines.extend(["", f"Страница {page + 1}/{page_count}"])
    return (
        "\n".join(lines),
        movie_list_keyboard(
            list_type,
            page,
            page_count,
            numbered_movies,
        ),
        page,
    )


def format_movie_line(
    number: int,
    movie: dict[str, Any],
    list_type: ListType,
) -> str:
    title = str(movie.get("title") or f"TMDB #{movie['tmdb_id']}")
    year = f" ({movie['year']})" if movie.get("year") else ""
    if list_type == "watched":
        rating = movie.get("user_rating")
        rating_text = f" — {rating}/10" if rating is not None else ""
        return f"{number}. {title}{year}{rating_text}"
    return f"{number}. {title}{year}"


def clamp_page(page: int, movie_count: int) -> int:
    page_count = max(1, (movie_count + LIST_PAGE_SIZE - 1) // LIST_PAGE_SIZE)
    return max(0, min(page, page_count - 1))


def _list_card_caption(
    movie: dict[str, Any],
    list_type: ListType,
) -> str:
    footer = ""
    if list_type == "watched" and movie.get("user_rating") is not None:
        footer = f"Твоя оценка: {movie['user_rating']}/10"
    return build_movie_caption(movie, footer=footer)
