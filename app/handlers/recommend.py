import re
from typing import Any

from aiogram import Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from app.constants import GENRE_NAME_BY_ID
from app.db import crud
from app.db.models import RecommendationSession, UserMovie
from app.db.session import async_session
from app.keyboards.inline import (
    RecommendationCallback,
    RecommendationFilterCallback,
    RecommendationRequestCallback,
    recommendation_end_keyboard,
    recommendation_filter_keyboard,
    recommendation_keyboard,
    recommendation_rating_keyboard,
    recommendation_request_keyboard,
    recommendation_status_keyboard,
    year_preset_range,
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
    parse_filters_snapshot,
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
    if message.from_user is None:
        await message.answer("Не удалось определить пользователя Telegram.")
        return
    async with async_session() as session:
        await crud.get_or_create_user(
            session,
            message.from_user.id,
            message.from_user.username,
        )
        year_from, year_to = await crud.get_user_year_filter(
            session,
            message.from_user.id,
        )
        await session.commit()
    await message.answer(
        "Выбери годы фильмов. Текущий вариант отмечен галочкой:",
        reply_markup=recommendation_filter_keyboard(year_from, year_to),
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
    await message.answer(
        "Фильтр по годам сброшен. Текущая подборка очищена.",
        reply_markup=recommendation_filter_keyboard(None, None),
    )


@router.callback_query(RecommendationFilterCallback.filter())
async def callback_year_filter(
    callback: CallbackQuery,
    callback_data: RecommendationFilterCallback,
    state: FSMContext,
) -> None:
    if callback.message is None or callback.from_user is None:
        await callback.answer()
        return
    if callback_data.action == "custom":
        await state.set_state(RecommendFilterStates.waiting_for_year_range)
        await state.update_data(selected_genre_id=callback_data.genre or None)
        await callback.message.answer(
            "Введи диапазон лет в формате 2015-2023 или фразу вроде «после 2010»."
        )
        await callback.answer()
        return

    selected_range = year_preset_range(callback_data.action)
    if selected_range is None:
        await callback.answer("Неизвестный пресет")
        return
    year_from, year_to = selected_range
    await _save_year_filter(
        callback.from_user.id,
        callback.from_user.username,
        year_from,
        year_to,
    )
    await callback.message.edit_text(
        "Годы сохранены. Текущий вариант отмечен галочкой:",
        reply_markup=recommendation_filter_keyboard(
            year_from,
            year_to,
            selected_genre_id=callback_data.genre or None,
        ),
    )
    await callback.answer("Фильтр сохранён")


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
    await _save_year_filter(
        message.from_user.id,
        message.from_user.username,
        year_from,
        year_to,
    )
    state_data = await state.get_data()
    selected_genre_id = state_data.get("selected_genre_id")
    await state.clear()
    await message.answer(
        "Диапазон сохранён. Текущая подборка очищена.",
        reply_markup=recommendation_filter_keyboard(
            year_from,
            year_to,
            selected_genre_id=(
                int(selected_genre_id)
                if selected_genre_id is not None
                else None
            ),
        ),
    )


async def _save_year_filter(
    user_id: int,
    username: str | None,
    year_from: int | None,
    year_to: int | None,
) -> None:
    async with async_session() as session:
        await crud.get_or_create_user(session, user_id, username)
        old_year_from, old_year_to = await crud.get_user_year_filter(
            session,
            user_id,
        )
        await crud.set_user_year_filter(session, user_id, year_from, year_to)
        await session.commit()
        if (old_year_from, old_year_to) != (year_from, year_to):
            await activity.log_activity(
                user_id,
                "filters_changed",
                {
                    "filter": "year",
                    "from": [old_year_from, old_year_to],
                    "to": [year_from, year_to],
                },
                session=session,
            )


@router.callback_query(RecommendationRequestCallback.filter())
async def callback_recommendation_request(
    callback: CallbackQuery,
    callback_data: RecommendationRequestCallback,
) -> None:
    if callback.message is None or callback.from_user is None:
        await callback.answer()
        return

    async with async_session() as session:
        await crud.get_or_create_user(
            session,
            callback.from_user.id,
            callback.from_user.username,
        )
        year_from, year_to = await crud.get_user_year_filter(
            session,
            callback.from_user.id,
        )
        await session.commit()

    if callback_data.action == "y":
        await callback.message.edit_text(
            "Выбери годы фильмов. Текущий вариант отмечен галочкой:",
            reply_markup=recommendation_filter_keyboard(
                year_from,
                year_to,
                selected_genre_id=callback_data.value or None,
            ),
        )
        await callback.answer()
        return
    if callback_data.action == "back":
        await _edit_recommendation_request(
            callback.message,
            selected_genre_id=callback_data.value or None,
            year_from=year_from,
            year_to=year_to,
        )
        await callback.answer()
        return
    if callback_data.action == "g":
        selected_genre_id = callback_data.value or None
        if (
            selected_genre_id is not None
            and selected_genre_id not in GENRE_NAME_BY_ID
        ):
            await callback.answer("Неизвестный жанр")
            return
        await _edit_recommendation_request(
            callback.message,
            selected_genre_id=selected_genre_id,
            year_from=year_from,
            year_to=year_to,
        )
        await callback.answer()
        return
    if callback_data.action == "go":
        manual_genre_id = callback_data.value or None
        if manual_genre_id is not None and manual_genre_id not in GENRE_NAME_BY_ID:
            await callback.answer("Неизвестный жанр")
            return
        genre_text = (
            GENRE_NAME_BY_ID[manual_genre_id]
            if manual_genre_id is not None
            else "по твоему вкусу"
        )
        await callback.answer("Собираю подборку...")
        await callback.message.edit_text(f"Подбираю фильмы: {genre_text}...")
        await send_recommendation_carousel(
            callback.message,
            year_from=year_from,
            year_to=year_to,
            manual_genre_id=manual_genre_id,
            user_id=callback.from_user.id,
            username=callback.from_user.username,
            status_message=callback.message,
        )
        return

    await callback.answer("Неизвестное действие")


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

        if callback_data.action == "i":
            await callback.answer()
            return
        if callback_data.action in {"b", "n"}:
            target_cursor = _navigation_target(
                pool,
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
        if callback_data.action == "u":
            await _undo_movie_action(
                callback,
                callback_data,
                session,
                pool,
            )
            return

        current_status = await _current_movie_status(
            session,
            callback.from_user.id,
            pool,
            callback_data.cursor,
        )
        if current_status is not None:
            await session.commit()
            await callback.answer("Статус фильма изменился.")
            await _edit_carousel_position(
                callback.message,
                callback.from_user.id,
                callback_data.token,
                pool,
                callback_data.cursor,
            )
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
        if callback_data.action in {"p", "d", "v"}:
            await _apply_movie_action(
                callback,
                callback_data,
                session,
                recommendation_session,
                pool,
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

    await message.answer(
        "Выбери жанр для этой подборки или оставь вариант «Любой»:",
        reply_markup=recommendation_request_keyboard(
            None,
            format_year_filter(year_from, year_to),
        ),
    )


async def _edit_recommendation_request(
    message: Message,
    *,
    selected_genre_id: int | None,
    year_from: int | None,
    year_to: int | None,
) -> None:
    selected_text = (
        GENRE_NAME_BY_ID[selected_genre_id].capitalize()
        if selected_genre_id is not None
        else "Любой — по моему вкусу"
    )
    await message.edit_text(
        f"Жанр этой подборки: {selected_text}",
        reply_markup=recommendation_request_keyboard(
            selected_genre_id,
            format_year_filter(year_from, year_to),
        ),
    )


async def send_recommendation_carousel(
    message: Message,
    year_from: int | None,
    year_to: int | None,
    user_id: int,
    username: str | None,
    *,
    manual_genre_id: int | None = None,
    status_message: Message | None = None,
    show_survey_prompt: bool = True,
) -> None:
    filter_text = format_year_filter(year_from, year_to)
    genre_text = (
        GENRE_NAME_BY_ID[manual_genre_id]
        if manual_genre_id is not None
        else "по твоему вкусу"
    )
    status = status_message or await message.answer(
        f"Подбираю рекомендации: {genre_text}, {filter_text}..."
    )
    if show_survey_prompt:
        from app.handlers.onboarding import maybe_send_survey_prompt

        await maybe_send_survey_prompt(message, user_id)
    try:
        async with async_session() as session:
            await crud.get_or_create_user(session, user_id, username)
            await session.commit()
            await activity.log_activity(
                user_id,
                "recommendations_requested",
                {
                    "year_from": year_from,
                    "year_to": year_to,
                    "manual_genre_id": manual_genre_id,
                },
                session=session,
            )
            recommendation_session = await get_or_build_recommendation_session(
                session,
                user_id,
                year_from,
                year_to,
                manual_genre_id,
            )
            pool = session_pool(recommendation_session)
            cursor = min(recommendation_session.cursor, len(pool))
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

    reply_markup = await _live_recommendation_keyboard(
        user_id,
        recommendation_session.session_token,
        cursor,
        pool,
    )
    await send_movie_card(
        message,
        pool[cursor],
        reply_markup=reply_markup,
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
    previous_snapshot = parse_filters_snapshot(previous_session)
    snapshot_genre_id = previous_snapshot.get("manual_genre_id")
    manual_genre_id = (
        int(snapshot_genre_id)
        if snapshot_genre_id is not None
        else None
    )
    async with async_session() as session:
        year_from, year_to = await crud.get_user_year_filter(session, user_id)
        await activity.log_activity(
            user_id,
            "recommendations_requested",
            {
                "year_from": year_from,
                "year_to": year_to,
                "manual_genre_id": manual_genre_id,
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
                manual_genre_id,
                force_rebuild=True,
            )
            pool = session_pool(recommendation_session)
            cursor = 0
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
    processed_ids = await crud.get_user_movie_ids(
        session,
        callback.from_user.id,
    )
    next_cursor = _next_available_cursor(
        pool,
        processed_ids | {tmdb_id},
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
    elif callback_data.action == "d":
        status = "disliked"
        rating = None
    else:
        status = "watched"
        rating = callback_data.value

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
    await callback.answer(_action_confirmation(movie, status, rating))
    await _edit_carousel_position(
        callback.message,
        callback.from_user.id,
        recommendation_session.session_token,
        pool,
        next_cursor,
    )


async def _undo_movie_action(
    callback: CallbackQuery,
    callback_data: RecommendationCallback,
    session,
    pool: list[dict[str, Any]],
) -> None:
    if callback_data.cursor >= len(pool):
        await callback.answer("Подборка уже закончилась.")
        return

    moved = await crud.compare_and_set_recommendation_cursor(
        session,
        callback.from_user.id,
        callback_data.token,
        callback_data.cursor,
        callback_data.cursor,
    )
    if not moved:
        await session.rollback()
        await callback.answer("Карточка уже обновилась.")
        return

    movie = pool[callback_data.cursor]
    tmdb_id = int(movie["tmdb_id"])
    current_status = await crud.get_user_movie(
        session,
        callback.from_user.id,
        tmdb_id,
    )
    if current_status is None:
        await session.commit()
        await callback.answer("Действие уже отменено.")
    else:
        await crud.remove_user_movie(
            session,
            callback.from_user.id,
            tmdb_id,
        )
        await session.commit()
        await callback.answer(f"↩️ {_short_movie_title(movie)} — действие отменено")

    await _edit_carousel_position(
        callback.message,
        callback.from_user.id,
        callback_data.token,
        pool,
        callback_data.cursor,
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
    reply_markup = await _live_recommendation_keyboard(
        user_id,
        token,
        cursor,
        pool,
    )
    await edit_movie_card(
        message,
        movie,
        reply_markup=reply_markup,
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


async def _live_recommendation_keyboard(
    user_id: int,
    token: str,
    cursor: int,
    pool: list[dict[str, Any]],
) -> InlineKeyboardMarkup:
    movie = pool[cursor]
    async with async_session() as session:
        user_movie = await crud.get_user_movie(
            session,
            user_id,
            int(movie["tmdb_id"]),
        )
        if user_movie is None:
            return recommendation_keyboard(token, cursor, len(pool))
        status_text = _movie_status_text(user_movie.status, user_movie.rating)
    return recommendation_status_keyboard(
        token,
        cursor,
        len(pool),
        status_text,
    )


async def _current_movie_status(
    session,
    user_id: int,
    pool: list[dict[str, Any]],
    cursor: int,
) -> UserMovie | None:
    if cursor >= len(pool):
        return None
    return await crud.get_user_movie(
        session,
        user_id,
        int(pool[cursor]["tmdb_id"]),
    )


def _movie_status_text(status: str, rating: int | None) -> str:
    if status == "planned":
        return "📌 В планах"
    if status == "watched":
        return f"✅ Просмотрен, оценка {rating}/10"
    return "👎 Не понравился"


def _action_confirmation(
    movie: dict[str, Any],
    status: str,
    rating: int | None,
) -> str:
    title = _short_movie_title(movie)
    if status == "planned":
        return f"📌 {title} — в планах"
    if status == "watched":
        return f"✅ {title} — просмотрен, оценка {rating}/10"
    return f"👎 {title} — не понравился"


def _short_movie_title(movie: dict[str, Any]) -> str:
    title = str(movie.get("title") or "Без названия")
    return title if len(title) <= 120 else title[:117].rstrip() + "..."


def _callback_is_current(
    recommendation_session: RecommendationSession | None,
    callback_data: RecommendationCallback,
) -> bool:
    return (
        recommendation_session is not None
        and recommendation_session.session_token == callback_data.token
        and recommendation_session.cursor == callback_data.cursor
    )


def _navigation_target(
    pool: list[dict[str, Any]],
    cursor: int,
    action: str,
) -> int:
    if action == "b":
        return max(0, cursor - 1)
    return min(len(pool), cursor + 1)


def _next_available_cursor(
    pool: list[dict[str, Any]],
    excluded_ids: set[int],
    start: int,
) -> int:
    for cursor in range(max(0, start), len(pool)):
        if int(pool[cursor]["tmdb_id"]) not in excluded_ids:
            return cursor
    return len(pool)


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
