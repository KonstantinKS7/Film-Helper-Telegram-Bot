from typing import Any

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app.db.crud import (
    cache_movie,
    get_or_create_user,
    get_watched_tmdb_ids,
    set_status,
)
from app.db.session import async_session
from app.handlers.my_lists import send_movie_list
from app.recommender_settings import MOVIE_RATING_MAX, MOVIE_RATING_MIN
from app.services.tmdb_client import TmdbClient, TmdbUnavailableError


router = Router(name="add_movie")


class AddMovieStates(StatesGroup):
    waiting_for_title = State()
    waiting_for_movie_selection = State()
    waiting_for_rating = State()


def cancel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="Отмена", callback_data="add_cancel")]],
    )


def rating_keyboard() -> InlineKeyboardMarkup:
    buttons = [
        InlineKeyboardButton(text=str(score), callback_data=f"add_rate:{score}")
        for score in range(MOVIE_RATING_MIN, MOVIE_RATING_MAX + 1)
    ]
    return InlineKeyboardMarkup(
        inline_keyboard=[
            buttons[:6],
            buttons[6:],
            [InlineKeyboardButton(text="Отмена", callback_data="add_cancel")],
        ],
    )


async def ask_movie_title(message: Message, state: FSMContext) -> None:
    await state.set_state(AddMovieStates.waiting_for_title)
    await state.update_data(search_results=[], selected_movie=None)
    await message.answer(
        "Введи название фильма, который ты посмотрел.",
        reply_markup=cancel_keyboard(),
    )


async def ask_movie_rating(message: Message, state: FSMContext, movie_data: dict[str, Any]) -> None:
    await state.set_state(AddMovieStates.waiting_for_rating)
    await state.update_data(selected_movie=movie_data)
    title = movie_data.get("title", "фильм")
    year = f" ({movie_data['year']})" if movie_data.get("year") else ""
    await message.answer(
        f"Какую оценку поставить фильму «{title}»{year}? Выбери от 0 до 10.",
        reply_markup=rating_keyboard(),
    )


@router.message(Command("add"))
async def cmd_add(message: Message, state: FSMContext) -> None:
    await ask_movie_title(message, state)


@router.message(Command("my_movies"))
async def cmd_my_movies(message: Message) -> None:
    await send_movie_list(message, "watched", page=0)


@router.callback_query(F.data == "add_movie")
async def callback_add_movie(callback: CallbackQuery, state: FSMContext) -> None:
    if callback.message is not None:
        await ask_movie_title(callback.message, state)
    await callback.answer()


@router.callback_query(F.data == "add_cancel")
async def callback_cancel(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    if callback.message is not None:
        await callback.message.answer("Ок, отменил добавление фильма.")
    await callback.answer()


@router.message(AddMovieStates.waiting_for_title)
async def handle_movie_title(message: Message, state: FSMContext) -> None:
    if message.from_user is None:
        await message.answer("Не удалось определить пользователя Telegram.")
        return

    query = (message.text or "").strip()
    if not query:
        await message.answer("Напиши название фильма текстом.", reply_markup=cancel_keyboard())
        return

    await message.answer("Ищу фильм в TMDB...")
    try:
        results = await TmdbClient().search_movie(query)
    except TmdbUnavailableError:
        await message.answer(
            "TMDB сейчас недоступен. Попробуй повторить поиск позже.",
            reply_markup=cancel_keyboard(),
        )
        return
    if not results:
        await message.answer(
            "Ничего не нашёл. Попробуй другое название или нажми «Отмена».",
            reply_markup=cancel_keyboard(),
        )
        return

    async with async_session() as session:
        watched_ids = await get_watched_tmdb_ids(session, message.from_user.id)

    results = [movie for movie in results if int(movie["tmdb_id"]) not in watched_ids]
    if not results:
        await message.answer(
            "Похоже, вы уже оценили все найденные варианты по этому запросу.",
            reply_markup=cancel_keyboard(),
        )
        return

    await state.set_state(AddMovieStates.waiting_for_movie_selection)
    await state.update_data(search_results=results)

    for movie in results:
        title = movie.get("title", "Без названия")
        year = movie.get("year") or "год неизвестен"
        overview = _shorten(movie.get("overview") or "Описание пока не найдено.", 180)
        keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="Выбрать",
                        callback_data=f"add_select:{movie['tmdb_id']}",
                    ),
                ],
                [InlineKeyboardButton(text="Отмена", callback_data="add_cancel")],
            ],
        )
        caption = f"{title} ({year})\n\n{overview}"
        if movie.get("poster_url"):
            await message.answer_photo(
                photo=movie["poster_url"],
                caption=caption,
                reply_markup=keyboard,
            )
        else:
            await message.answer(caption, reply_markup=keyboard)


@router.callback_query(AddMovieStates.waiting_for_movie_selection, F.data.startswith("add_select:"))
async def handle_movie_selection(callback: CallbackQuery, state: FSMContext) -> None:
    if callback.message is None or callback.data is None:
        await callback.answer()
        return

    tmdb_id = int(callback.data.split(":", maxsplit=1)[1])
    try:
        details = await TmdbClient().get_movie_details(tmdb_id)
    except TmdbUnavailableError:
        details = {}
    if not details:
        data = await state.get_data()
        details = _find_search_result(data.get("search_results", []), tmdb_id)

    if not details:
        await callback.message.answer("Не удалось получить данные фильма. Попробуй другой вариант.")
        await callback.answer()
        return

    async with async_session() as session:
        await cache_movie(session, details)
        await session.commit()

    await ask_movie_rating(callback.message, state, details)
    await callback.answer()


@router.callback_query(AddMovieStates.waiting_for_rating, F.data.startswith("add_rate:"))
async def handle_rating_callback(callback: CallbackQuery, state: FSMContext) -> None:
    if callback.message is None or callback.from_user is None or callback.data is None:
        await callback.answer()
        return

    rating = int(callback.data.split(":", maxsplit=1)[1])
    await save_rating(callback.message, callback.from_user.id, callback.from_user.username, state, rating)
    await callback.answer("Оценка сохранена")


@router.message(AddMovieStates.waiting_for_rating)
async def handle_rating_text(message: Message, state: FSMContext) -> None:
    if message.from_user is None:
        await message.answer("Не удалось определить пользователя Telegram.")
        return

    try:
        rating = int((message.text or "").strip())
    except ValueError:
        await message.answer(
            "Введи целое число от 0 до 10 или выбери кнопку.",
            reply_markup=rating_keyboard(),
        )
        return

    if rating < MOVIE_RATING_MIN or rating > MOVIE_RATING_MAX:
        await message.answer(
            f"Оценка должна быть от {MOVIE_RATING_MIN} до {MOVIE_RATING_MAX}.",
            reply_markup=rating_keyboard(),
        )
        return

    await save_rating(message, message.from_user.id, message.from_user.username, state, rating)


async def save_rating(
    message: Message,
    user_id: int,
    username: str | None,
    state: FSMContext,
    rating: int,
) -> None:
    data = await state.get_data()
    movie = data.get("selected_movie")
    if not movie:
        await state.clear()
        await message.answer("Не нашёл выбранный фильм в текущем диалоге. Начни заново через /add.")
        return

    async with async_session() as session:
        await get_or_create_user(session, user_id, username)
        await cache_movie(session, movie)
        await set_status(
            session,
            user_id,
            int(movie["tmdb_id"]),
            status="watched",
            rating=rating,
        )
        await session.commit()

    await state.clear()
    title = movie.get("title", "Фильм")
    await message.answer(f"Сохранил: «{title}» — {rating:g}/10.")


def _find_search_result(search_results: list[dict[str, Any]], tmdb_id: int) -> dict[str, Any]:
    for movie in search_results:
        if int(movie["tmdb_id"]) == tmdb_id:
            return movie
    return {}


def _shorten(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."
