import re
from typing import Any

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app.constants import GENRE_NAME_BY_ID
from app.db.crud import (
    add_shown_recommendations,
    cache_movie,
    get_or_create_user,
    get_user_year_filter,
    set_status,
    set_user_year_filter,
)
from app.db.session import async_session
from app.handlers.add_movie import ask_movie_rating
from app.recommender_settings import (
    MAX_FILTER_YEAR,
    MIN_FILTER_YEAR,
    RECOMMENDATION_BATCH_SIZE,
)
from app.services.recommender import get_recommendations
from app.services.tmdb_client import TmdbClient, TmdbUnavailableError


router = Router(name="recommend")

TELEGRAM_CAPTION_LIMIT = 1024
SHORT_OVERVIEW_LIMIT = 180


class RecommendFilterStates(StatesGroup):
    waiting_for_year_range = State()


@router.message(Command("recommend"))
async def cmd_recommend(message: Message) -> None:
    await start_recommend_flow(message)


@router.message(Command("recommend_filters"))
async def cmd_recommend_filters(message: Message) -> None:
    await message.answer(
        "Настроим фильтр по годам для рекомендаций.",
        reply_markup=year_filter_keyboard(),
    )


@router.message(Command("reset_year_filter"))
async def cmd_reset_year_filter(message: Message) -> None:
    if message.from_user is None:
        await message.answer("Не удалось определить пользователя Telegram.")
        return
    async with async_session() as session:
        await get_or_create_user(session, message.from_user.id, message.from_user.username)
        await set_user_year_filter(session, message.from_user.id, None, None)
        await session.commit()
    await message.answer("Фильтр по годам сброшен.")


@router.callback_query(F.data == "recommend")
async def callback_recommend(callback: CallbackQuery) -> None:
    if callback.message is not None and callback.from_user is not None:
        await start_recommend_flow_for_user(
            callback.message,
            callback.from_user.id,
            callback.from_user.username,
        )
    await callback.answer()


@router.callback_query(F.data == "yf:none")
async def callback_recommend_without_filter(callback: CallbackQuery) -> None:
    if callback.message is not None and callback.from_user is not None:
        await send_recommendations(
            callback.message,
            year_from=None,
            year_to=None,
            user_id=callback.from_user.id,
            username=callback.from_user.username,
        )
    await callback.answer()


@router.callback_query(F.data == "yf:set")
async def callback_set_year_filter(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(RecommendFilterStates.waiting_for_year_range)
    if callback.message is not None:
        await callback.message.answer(
            "Введи диапазон лет в формате 2015-2023 или фразу вроде «после 2010»."
        )
    await callback.answer()


@router.callback_query(F.data == "more_recs")
async def callback_more_recommendations(callback: CallbackQuery) -> None:
    if callback.message is None or callback.from_user is None:
        await callback.answer()
        return

    async with async_session() as session:
        year_from, year_to = await get_user_year_filter(session, callback.from_user.id)

    await send_recommendations(
        callback.message,
        year_from=year_from,
        year_to=year_to,
        user_id=callback.from_user.id,
        username=callback.from_user.username,
    )
    await callback.answer()


@router.message(RecommendFilterStates.waiting_for_year_range)
async def handle_year_filter_input(message: Message, state: FSMContext) -> None:
    if message.from_user is None:
        await message.answer("Не удалось определить пользователя Telegram.")
        return

    parsed = parse_year_filter(message.text or "")
    if parsed is None:
        await message.answer("Не понял диапазон. Пример: 2015-2023 или после 2010.")
        return

    year_from, year_to = parsed
    async with async_session() as session:
        await get_or_create_user(session, message.from_user.id, message.from_user.username)
        await set_user_year_filter(session, message.from_user.id, year_from, year_to)
        await session.commit()

    await state.clear()
    await message.answer(f"Фильтр сохранён: {format_year_filter(year_from, year_to)}.")
    await send_recommendations(
        message,
        year_from=year_from,
        year_to=year_to,
        user_id=message.from_user.id,
        username=message.from_user.username,
    )


@router.callback_query(F.data.startswith("w:"))
async def callback_recommendation_watched(callback: CallbackQuery, state: FSMContext) -> None:
    if callback.message is None or callback.data is None:
        await callback.answer()
        return

    tmdb_id = _extract_tmdb_id(callback.data)
    try:
        movie = await TmdbClient().get_movie_details(tmdb_id)
    except TmdbUnavailableError:
        await callback.message.answer("TMDB сейчас недоступен. Попробуй позже.")
        await callback.answer()
        return
    if not movie:
        await callback.message.answer("Не удалось получить данные фильма для оценки.")
        await callback.answer()
        return

    async with async_session() as session:
        await cache_movie(session, movie)
        await session.commit()

    await ask_movie_rating(callback.message, state, movie)
    await callback.answer()


@router.callback_query(F.data.startswith("p:"))
async def callback_recommendation_plan(callback: CallbackQuery) -> None:
    if callback.message is None or callback.from_user is None or callback.data is None:
        await callback.answer()
        return

    tmdb_id = _extract_tmdb_id(callback.data)
    try:
        movie = await TmdbClient().get_movie_details(tmdb_id)
    except TmdbUnavailableError:
        await callback.message.answer("TMDB сейчас недоступен. Попробуй позже.")
        await callback.answer()
        return
    if not movie:
        await callback.message.answer("Не удалось добавить фильм в планы: TMDB не вернул данные.")
        await callback.answer()
        return

    async with async_session() as session:
        await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
        await cache_movie(session, movie)
        try:
            await set_status(
                session,
                callback.from_user.id,
                tmdb_id,
                status="planned",
            )
        except ValueError:
            await session.rollback()
            await callback.answer(
                "Просмотренный фильм нельзя вернуть в планы.",
                show_alert=True,
            )
            return
        await session.commit()

    await callback.answer("Добавлено в планы")
    await callback.message.answer(f"Добавил в планы: «{movie.get('title', 'Фильм')}».")


@router.callback_query(F.data.startswith("d:"))
async def callback_recommendation_dislike(callback: CallbackQuery) -> None:
    if callback.message is None or callback.from_user is None or callback.data is None:
        await callback.answer()
        return

    tmdb_id = _extract_tmdb_id(callback.data)
    try:
        movie = await TmdbClient().get_movie_details(tmdb_id)
    except TmdbUnavailableError:
        await callback.message.answer("TMDB сейчас недоступен. Попробуй позже.")
        await callback.answer()
        return
    async with async_session() as session:
        await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
        if movie:
            await cache_movie(session, movie)
        await set_status(
            session,
            callback.from_user.id,
            tmdb_id,
            status="disliked",
        )
        await session.commit()

    await callback.message.edit_reply_markup(reply_markup=None)
    await callback.answer("Больше не будем рекомендовать")
    await callback.message.answer("Не рекомендуем этот фильм больше.")


@router.callback_query(F.data.startswith("exp:"))
async def callback_expand_overview(callback: CallbackQuery) -> None:
    await update_recommendation_caption(callback, expanded=True)


@router.callback_query(F.data.startswith("col:"))
async def callback_collapse_overview(callback: CallbackQuery) -> None:
    await update_recommendation_caption(callback, expanded=False)


async def start_recommend_flow(message: Message) -> None:
    if message.from_user is None:
        await message.answer("Не удалось определить пользователя Telegram.")
        return
    await start_recommend_flow_for_user(message, message.from_user.id, message.from_user.username)


async def start_recommend_flow_for_user(
    message: Message,
    user_id: int,
    username: str | None,
) -> None:
    async with async_session() as session:
        await get_or_create_user(session, user_id, username)
        year_from, year_to = await get_user_year_filter(session, user_id)
        await session.commit()

    if year_from is not None or year_to is not None:
        await send_recommendations(
            message,
            year_from=year_from,
            year_to=year_to,
            user_id=user_id,
            username=username,
        )
        return

    await message.answer(
        "Подобрать рекомендации без фильтра по годам или задать диапазон?",
        reply_markup=year_filter_keyboard(),
    )


async def send_recommendations(
    message: Message,
    year_from: int | None,
    year_to: int | None,
    user_id: int | None = None,
    username: str | None = None,
) -> None:
    if user_id is None and message.from_user is None:
        await message.answer("Не удалось определить пользователя Telegram.")
        return
    if user_id is None and message.from_user is not None:
        user_id = message.from_user.id
        username = message.from_user.username

    filter_text = format_year_filter(year_from, year_to)
    status_message = await message.answer(f"Подбираю рекомендации ({filter_text})...")
    try:
        async with async_session() as session:
            await get_or_create_user(session, user_id, username)
            recommendations = await get_recommendations(
                session,
                user_id,
                top_n=RECOMMENDATION_BATCH_SIZE,
                year_from=year_from,
                year_to=year_to,
            )
            await session.commit()
    except TmdbUnavailableError:
        await status_message.edit_text(
            "TMDB сейчас недоступен. Это временная ошибка внешнего сервиса — "
            "попробуй получить рекомендации позже."
        )
        return

    if not recommendations:
        if year_from is not None or year_to is not None:
            await status_message.edit_text(
                "По этому диапазону лет ничего не нашлось, либо ты уже видел все подходящие варианты. "
                "Попробуй расширить диапазон через /recommend_filters или сбросить фильтр командой "
                "/reset_year_filter."
            )
            return
        await status_message.edit_text(
            "Пока не получилось собрать рекомендации. Добавь несколько фильмов через /add, "
            "обнови профиль через /retake_survey или попробуй позже."
        )
        return

    await status_message.edit_text("Нашёл несколько вариантов:")
    for movie in recommendations:
        await send_recommendation(message, movie)

    async with async_session() as session:
        await add_shown_recommendations(
            session,
            user_id,
            [int(movie["tmdb_id"]) for movie in recommendations],
        )
        await session.commit()

    await message.answer("Хочешь ещё варианты?", reply_markup=more_recommendations_keyboard())


async def send_recommendation(message: Message, movie: dict[str, Any]) -> None:
    caption = build_caption(movie, expanded=False)
    keyboard = recommendation_keyboard(int(movie["tmdb_id"]), expanded=False)

    if movie.get("poster_url"):
        await message.answer_photo(
            photo=movie["poster_url"],
            caption=caption,
            reply_markup=keyboard,
        )
    else:
        await message.answer(caption, reply_markup=keyboard)


async def update_recommendation_caption(callback: CallbackQuery, expanded: bool) -> None:
    if callback.message is None or callback.data is None:
        await callback.answer()
        return

    tmdb_id = _extract_tmdb_id(callback.data)
    try:
        movie = await TmdbClient().get_movie_details(tmdb_id)
    except TmdbUnavailableError:
        await callback.answer("TMDB сейчас недоступен")
        return
    if not movie:
        await callback.answer("Не удалось обновить описание")
        return

    caption = build_caption(movie, expanded=expanded)
    keyboard = recommendation_keyboard(tmdb_id, expanded=expanded)

    # Карточка обычно отправляется как photo с caption, но для фильмов без постера это text-message.
    if callback.message.caption is not None:
        await callback.message.edit_caption(caption=caption, reply_markup=keyboard)
    else:
        await callback.message.edit_text(text=caption, reply_markup=keyboard)
    await callback.answer()


def year_filter_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Без фильтра", callback_data="yf:none"),
                InlineKeyboardButton(text="Задать диапазон лет", callback_data="yf:set"),
            ],
        ],
    )


def more_recommendations_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Показать ещё", callback_data="more_recs")],
        ],
    )


def recommendation_keyboard(tmdb_id: int, expanded: bool) -> InlineKeyboardMarkup:
    toggle_text = "Свернуть" if expanded else "Показать полностью"
    toggle_prefix = "col" if expanded else "exp"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Уже смотрел", callback_data=f"w:{tmdb_id}"),
                InlineKeyboardButton(text="В планы", callback_data=f"p:{tmdb_id}"),
                InlineKeyboardButton(text="Не хочу смотреть", callback_data=f"d:{tmdb_id}"),
            ],
            [InlineKeyboardButton(text=toggle_text, callback_data=f"{toggle_prefix}:{tmdb_id}")],
        ],
    )


def build_caption(movie: dict[str, Any], expanded: bool) -> str:
    title = movie.get("title", "Без названия")
    year = movie.get("year") or "год неизвестен"
    genres = _format_genres(movie)
    header = f"{title} ({year})\nЖанры: {genres}\n\n"
    overview = movie.get("overview") or "Описание пока не найдено."

    if expanded:
        overview = _fit_overview_to_caption(header, overview)
    else:
        overview = _shorten(overview, SHORT_OVERVIEW_LIMIT)
        overview = _fit_overview_to_caption(header, overview)

    return header + overview


def parse_year_filter(text: str) -> tuple[int | None, int | None] | None:
    normalized = text.strip().lower().replace("—", "-").replace("–", "-")
    range_match = re.fullmatch(r"(\d{4})\s*-\s*(\d{4})", normalized)
    if range_match:
        year_from = int(range_match.group(1))
        year_to = int(range_match.group(2))
        return validate_year_range(year_from, year_to)

    after_match = re.fullmatch(r"(?:после|от|с)\s+(\d{4})", normalized)
    if after_match:
        return validate_year_range(int(after_match.group(1)), MAX_FILTER_YEAR)

    before_match = re.fullmatch(r"(?:до|раньше)\s+(\d{4})", normalized)
    if before_match:
        return validate_year_range(MIN_FILTER_YEAR, int(before_match.group(1)))

    exact_match = re.fullmatch(r"\d{4}", normalized)
    if exact_match:
        year = int(exact_match.group(0))
        return validate_year_range(year, year)

    return None


def validate_year_range(year_from: int, year_to: int) -> tuple[int, int] | None:
    if year_from > year_to:
        return None
    if year_from < MIN_FILTER_YEAR or year_to > MAX_FILTER_YEAR:
        return None
    return year_from, year_to


def format_year_filter(year_from: int | None, year_to: int | None) -> str:
    if year_from is None and year_to is None:
        return "без фильтра по годам"
    if year_from == year_to:
        return f"{year_from}"
    if year_from is None:
        return f"до {year_to}"
    if year_to is None:
        return f"после {year_from}"
    return f"{year_from}-{year_to}"


def _format_genres(movie: dict[str, Any]) -> str:
    genres = movie.get("genres") or []
    if genres:
        return ", ".join(str(genre) for genre in genres)

    genre_ids = movie.get("genre_ids") or []
    genre_names = [GENRE_NAME_BY_ID[genre_id] for genre_id in genre_ids if genre_id in GENRE_NAME_BY_ID]
    return ", ".join(genre_names) if genre_names else "не указаны"


def _fit_overview_to_caption(header: str, overview: str) -> str:
    available = TELEGRAM_CAPTION_LIMIT - len(header)
    if available <= 3:
        return "..."
    if len(overview) <= available:
        return overview
    return overview[: available - 3].rstrip() + "..."


def _shorten(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def _extract_tmdb_id(callback_data: str) -> int:
    return int(callback_data.split(":", maxsplit=1)[1])
