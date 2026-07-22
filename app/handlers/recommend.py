import re
from typing import Any

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from app.db import crud
from app.db.models import RecommendationSession
from app.db.session import async_session
from app.keyboards.inline import (
    RecommendationCallback,
    RecommendationFilterCallback,
    recommendation_end_keyboard,
    recommendation_filter_keyboard,
    recommendation_keyboard,
    recommendation_rating_keyboard,
)
from app.recommender_settings import (
    MAX_FILTER_YEAR,
    MIN_FILTER_YEAR,
    MOVIE_RATING_MAX,
    MOVIE_RATING_MIN,
)
from app.services.recommendation_sessions import (
    get_active_recommendation_session,
    get_or_build_recommendation_session,
    session_pool,
)
from app.services import activity
from app.services.tmdb_client import TmdbUnavailableError
from app.ui.movie_cards import edit_movie_card, send_movie_card


router = Router(name="recommend")


class RecommendFilterStates(StatesGroup):
    waiting_for_year_range = State()


@router.message(Command("recommend"))
async def cmd_recommend(message: Message) -> None:
    await start_recommend_flow(message)


@router.message(Command("recommend_filters"))
async def cmd_recommend_filters(message: Message) -> None:
    await message.answer(
        "Настроим фильтр по годам для рекомендаций.",
        reply_markup=recommendation_filter_keyboard(),
    )


@router.message(Command("reset_year_filter"))
async def cmd_reset_year_filter(message: Message) -> None:
    if message.from_user is None:
        await message.answer("Не удалось определить пользователя Telegram.")
        return
    async with async_session() as session:
        await crud.get_or_create_user(
            session,
            message.from_user.id,
            message.from_user.username,
        )
        old_year_from, old_year_to = await crud.get_user_year_filter(
            session,
            message.from_user.id,
        )
        await crud.set_user_year_filter(session, message.from_user.id, None, None)
        await session.commit()
        if old_year_from is not None or old_year_to is not None:
            await activity.log_activity(
                message.from_user.id,
                "filters_changed",
                {
                    "filter": "year",
                    "from": [old_year_from, old_year_to],
                    "to": [None, None],
                },
                session=session,
            )
    await message.answer("Фильтр по годам сброшен. Текущая подборка очищена.")


@router.callback_query(
    RecommendationFilterCallback.filter(F.action == "n")
)
async def callback_recommend_without_filter(callback: CallbackQuery) -> None:
    if callback.message is None or callback.from_user is None:
        await callback.answer()
        return
    await callback.answer()
    await callback.message.edit_text("Подбираю рекомендации без фильтра по годам...")
    await send_recommendation_carousel(
        callback.message,
        year_from=None,
        year_to=None,
        user_id=callback.from_user.id,
        username=callback.from_user.username,
        status_message=callback.message,
    )


@router.callback_query(
    RecommendationFilterCallback.filter(F.action == "s")
)
async def callback_set_year_filter(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(RecommendFilterStates.waiting_for_year_range)
    if callback.message is not None:
        await callback.message.answer(
            "Введи диапазон лет в формате 2015-2023 или фразу вроде «после 2010»."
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
        await crud.get_or_create_user(
            session,
            message.from_user.id,
            message.from_user.username,
        )
        old_year_from, old_year_to = await crud.get_user_year_filter(
            session,
            message.from_user.id,
        )
        await crud.set_user_year_filter(
            session,
            message.from_user.id,
            year_from,
            year_to,
        )
        await session.commit()
        if (old_year_from, old_year_to) != (year_from, year_to):
            await activity.log_activity(
                message.from_user.id,
                "filters_changed",
                {
                    "filter": "year",
                    "from": [old_year_from, old_year_to],
                    "to": [year_from, year_to],
                },
                session=session,
            )

    await state.clear()
    await send_recommendation_carousel(
        message,
        year_from=year_from,
        year_to=year_to,
        user_id=message.from_user.id,
        username=message.from_user.username,
    )


@router.callback_query(RecommendationCallback.filter())
async def callback_recommendation_carousel(
    callback: CallbackQuery,
    callback_data: RecommendationCallback,
) -> None:
    if callback.message is None or callback.from_user is None:
        await callback.answer()
        return

    async with async_session() as session:
        recommendation_session = await get_active_recommendation_session(
            session,
            callback.from_user.id,
        )
        if not _callback_is_current(recommendation_session, callback_data):
            await session.commit()
            await callback.answer("Эта карточка устарела. Открой актуальную подборку.")
            return

        pool = session_pool(recommendation_session)
        if callback_data.action == "r":
            await session.commit()
            await callback.answer("Собираю новую подборку...")
            await _rebuild_carousel(
                callback.message,
                callback.from_user.id,
                callback.from_user.username,
                recommendation_session,
            )
            return

        excluded_ids = await crud.get_user_movie_ids(
            session,
            callback.from_user.id,
        )
        if _current_movie_is_excluded(pool, callback_data.cursor, excluded_ids):
            target_cursor = _next_available_cursor(
                pool,
                excluded_ids,
                callback_data.cursor + 1,
            )
            moved = await crud.compare_and_set_recommendation_cursor(
                session,
                callback.from_user.id,
                callback_data.token,
                callback_data.cursor,
                target_cursor,
            )
            if not moved:
                await session.rollback()
                await callback.answer("Карточка уже обновилась.")
                return
            await session.commit()
            await callback.answer("Фильм уже отмечен — показываю следующий.")
            await _edit_carousel_position(
                callback.message,
                callback.from_user.id,
                callback_data.token,
                pool,
                target_cursor,
            )
            return

        if callback_data.action == "i":
            await callback.answer()
            return
        if callback_data.action == "w":
            await callback.message.edit_reply_markup(
                reply_markup=recommendation_rating_keyboard(
                    callback_data.token,
                    callback_data.cursor,
                )
            )
            await callback.answer("Выбери оценку от 0 до 10")
            return
        if callback_data.action == "c":
            await callback.message.edit_reply_markup(
                reply_markup=recommendation_keyboard(
                    callback_data.token,
                    callback_data.cursor,
                    len(pool),
                )
            )
            await callback.answer()
            return
        if callback_data.action in {"b", "n"}:
            target_cursor = _navigation_target(
                pool,
                excluded_ids,
                callback_data.cursor,
                callback_data.action,
            )
            if target_cursor == callback_data.cursor:
                await callback.answer("Других фильмов в эту сторону нет.")
                return
            moved = await crud.compare_and_set_recommendation_cursor(
                session,
                callback.from_user.id,
                callback_data.token,
                callback_data.cursor,
                target_cursor,
            )
            if not moved:
                await session.rollback()
                await callback.answer("Карточка уже обновилась.")
                return
            await session.commit()
            await callback.answer()
            await _edit_carousel_position(
                callback.message,
                callback.from_user.id,
                callback_data.token,
                pool,
                target_cursor,
            )
            return
        if callback_data.action in {"p", "d", "v"}:
            await _apply_movie_action(
                callback,
                callback_data,
                session,
                recommendation_session,
                pool,
                excluded_ids,
            )
            return

        await callback.answer("Неизвестное действие")


async def start_recommend_flow(message: Message) -> None:
    if message.from_user is None:
        await message.answer("Не удалось определить пользователя Telegram.")
        return
    await start_recommend_flow_for_user(
        message,
        message.from_user.id,
        message.from_user.username,
    )


async def start_recommend_flow_for_user(
    message: Message,
    user_id: int,
    username: str | None,
) -> None:
    async with async_session() as session:
        await crud.get_or_create_user(session, user_id, username)
        year_from, year_to = await crud.get_user_year_filter(session, user_id)
        await session.commit()

    if year_from is not None or year_to is not None:
        await send_recommendation_carousel(
            message,
            year_from=year_from,
            year_to=year_to,
            user_id=user_id,
            username=username,
        )
        return

    await message.answer(
        "Подобрать рекомендации без фильтра по годам или задать диапазон?",
        reply_markup=recommendation_filter_keyboard(),
    )


async def send_recommendation_carousel(
    message: Message,
    year_from: int | None,
    year_to: int | None,
    user_id: int,
    username: str | None,
    *,
    status_message: Message | None = None,
) -> None:
    filter_text = format_year_filter(year_from, year_to)
    status = status_message or await message.answer(
        f"Подбираю рекомендации ({filter_text})..."
    )
    try:
        async with async_session() as session:
            await crud.get_or_create_user(session, user_id, username)
            await session.commit()
            await activity.log_activity(
                user_id,
                "recommendations_requested",
                {"year_from": year_from, "year_to": year_to},
                session=session,
            )
            recommendation_session = await get_or_build_recommendation_session(
                session,
                user_id,
                year_from,
                year_to,
            )
            pool = session_pool(recommendation_session)
            excluded_ids = await crud.get_user_movie_ids(session, user_id)
            cursor = _next_available_cursor(
                pool,
                excluded_ids,
                recommendation_session.cursor,
            )
            recommendation_session.cursor = cursor
            await session.commit()
    except TmdbUnavailableError:
        await status.edit_text(
            "TMDB сейчас недоступен. Это временная ошибка внешнего сервиса — "
            "попробуй получить рекомендации позже."
        )
        return

    if not pool:
        await status.edit_text(_empty_recommendations_text(year_from, year_to))
        return

    await status.delete()
    if cursor >= len(pool):
        await send_movie_card(
            message,
            None,
            caption="Подборка закончилась.",
            reply_markup=recommendation_end_keyboard(
                recommendation_session.session_token,
                cursor,
            ),
        )
        return

    await send_movie_card(
        message,
        pool[cursor],
        reply_markup=recommendation_keyboard(
            recommendation_session.session_token,
            cursor,
            len(pool),
        ),
    )
    await _record_actual_show(user_id, int(pool[cursor]["tmdb_id"]))


async def _rebuild_carousel(
    message: Message,
    user_id: int,
    username: str | None,
    previous_session: RecommendationSession,
) -> None:
    await edit_movie_card(
        message,
        None,
        caption="Собираю и ранжирую новую подборку...",
        reply_markup=None,
    )
    async with async_session() as session:
        year_from, year_to = await crud.get_user_year_filter(session, user_id)
        await activity.log_activity(
            user_id,
            "recommendations_requested",
            {
                "year_from": year_from,
                "year_to": year_to,
                "source": "refresh",
            },
            session=session,
        )
        try:
            recommendation_session = await get_or_build_recommendation_session(
                session,
                user_id,
                year_from,
                year_to,
                force_rebuild=True,
            )
            pool = session_pool(recommendation_session)
            excluded_ids = await crud.get_user_movie_ids(session, user_id)
            cursor = _next_available_cursor(pool, excluded_ids, 0)
            recommendation_session.cursor = cursor
            await session.commit()
        except TmdbUnavailableError:
            await session.rollback()
            await edit_movie_card(
                message,
                None,
                caption="TMDB сейчас недоступен. Попробуй обновить подборку позже.",
                reply_markup=recommendation_end_keyboard(
                    previous_session.session_token,
                    previous_session.cursor,
                ),
            )
            return

    await _edit_carousel_position(
        message,
        user_id,
        recommendation_session.session_token,
        pool,
        cursor,
    )


async def _apply_movie_action(
    callback: CallbackQuery,
    callback_data: RecommendationCallback,
    session,
    recommendation_session: RecommendationSession,
    pool: list[dict[str, Any]],
    excluded_ids: set[int],
) -> None:
    if callback_data.cursor >= len(pool):
        await callback.answer("Подборка уже закончилась.")
        return
    if callback_data.action == "v" and not (
        MOVIE_RATING_MIN <= callback_data.value <= MOVIE_RATING_MAX
    ):
        await callback.answer("Оценка должна быть от 0 до 10.")
        return

    movie = pool[callback_data.cursor]
    tmdb_id = int(movie["tmdb_id"])
    next_cursor = _next_available_cursor(
        pool,
        excluded_ids | {tmdb_id},
        callback_data.cursor + 1,
    )
    moved = await crud.compare_and_set_recommendation_cursor(
        session,
        callback.from_user.id,
        callback_data.token,
        callback_data.cursor,
        next_cursor,
    )
    if not moved:
        await session.rollback()
        await callback.answer("Карточка уже обновилась.")
        return

    await crud.cache_movie(session, movie)
    if callback_data.action == "p":
        status = "planned"
        rating = None
        answer_text = "Добавлено в планы"
    elif callback_data.action == "d":
        status = "disliked"
        rating = None
        answer_text = "Больше не будем рекомендовать"
    else:
        status = "watched"
        rating = callback_data.value
        answer_text = f"Оценка {rating}/10 сохранена"

    await crud.set_status(
        session,
        callback.from_user.id,
        tmdb_id,
        status=status,
        rating=rating,
    )
    await session.commit()
    activity_action = {
        "planned": "marked_planned",
        "disliked": "marked_disliked",
        "watched": "marked_watched",
    }[status]
    payload: dict[str, Any] = {"tmdb_id": tmdb_id, "source": "carousel"}
    if rating is not None:
        payload["rating"] = rating
    await activity.log_activity(
        callback.from_user.id,
        activity_action,
        payload,
        session=session,
    )
    await callback.answer(answer_text)
    await _edit_carousel_position(
        callback.message,
        callback.from_user.id,
        recommendation_session.session_token,
        pool,
        next_cursor,
    )


async def _edit_carousel_position(
    message: Message,
    user_id: int,
    token: str,
    pool: list[dict[str, Any]],
    cursor: int,
) -> None:
    if cursor >= len(pool):
        await edit_movie_card(
            message,
            None,
            caption="Подборка закончилась.",
            reply_markup=recommendation_end_keyboard(token, cursor),
        )
        return

    movie = pool[cursor]
    await edit_movie_card(
        message,
        movie,
        reply_markup=recommendation_keyboard(token, cursor, len(pool)),
    )
    await _record_actual_show(user_id, int(movie["tmdb_id"]))


async def _record_actual_show(user_id: int, tmdb_id: int) -> None:
    async with async_session() as session:
        await crud.mark_recommendation_shown(session, user_id, tmdb_id)
        await session.commit()
        await activity.log_activity(
            user_id,
            "recommendation_shown",
            {"tmdb_id": tmdb_id},
            session=session,
        )


def _callback_is_current(
    recommendation_session: RecommendationSession | None,
    callback_data: RecommendationCallback,
) -> bool:
    return (
        recommendation_session is not None
        and recommendation_session.session_token == callback_data.token
        and recommendation_session.cursor == callback_data.cursor
    )


def _current_movie_is_excluded(
    pool: list[dict[str, Any]],
    cursor: int,
    excluded_ids: set[int],
) -> bool:
    return (
        cursor < len(pool)
        and int(pool[cursor]["tmdb_id"]) in excluded_ids
    )


def _navigation_target(
    pool: list[dict[str, Any]],
    excluded_ids: set[int],
    cursor: int,
    action: str,
) -> int:
    if action == "b":
        target = _previous_available_cursor(pool, excluded_ids, cursor - 1)
        return cursor if target is None else target
    return _next_available_cursor(pool, excluded_ids, cursor + 1)


def _next_available_cursor(
    pool: list[dict[str, Any]],
    excluded_ids: set[int],
    start: int,
) -> int:
    for cursor in range(max(0, start), len(pool)):
        if int(pool[cursor]["tmdb_id"]) not in excluded_ids:
            return cursor
    return len(pool)


def _previous_available_cursor(
    pool: list[dict[str, Any]],
    excluded_ids: set[int],
    start: int,
) -> int | None:
    for cursor in range(min(start, len(pool) - 1), -1, -1):
        if int(pool[cursor]["tmdb_id"]) not in excluded_ids:
            return cursor
    return None


def parse_year_filter(text: str) -> tuple[int | None, int | None] | None:
    normalized = text.strip().lower().replace("—", "-").replace("–", "-")
    range_match = re.fullmatch(r"(\d{4})\s*-\s*(\d{4})", normalized)
    if range_match:
        return validate_year_range(
            int(range_match.group(1)),
            int(range_match.group(2)),
        )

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


def _empty_recommendations_text(
    year_from: int | None,
    year_to: int | None,
) -> str:
    if year_from is not None or year_to is not None:
        return (
            "По этому диапазону лет ничего не нашлось. Расширь диапазон через "
            "/recommend_filters или сбрось фильтр командой /reset_year_filter."
        )
    return (
        "Пока не получилось собрать рекомендации. Добавь фильмы через /add, "
        "обнови профиль через /retake_survey или попробуй позже."
    )
