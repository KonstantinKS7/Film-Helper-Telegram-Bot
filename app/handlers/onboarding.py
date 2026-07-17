from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants import GENRE_ID_BY_NAME, GENRE_NAME_BY_ID, ONBOARDING_GENRES
from app.db.crud import (
    get_excluded_genre_ids,
    get_genre_preferences,
    get_or_create_user,
    has_genre_preferences,
    replace_excluded_genres,
    replace_genre_preferences,
    set_genre_excluded,
)
from app.db.session import async_session
from app.keyboards.menu import main_reply_keyboard
from app.recommender_settings import (
    GENRE_RATING_MAX,
    GENRE_RATING_MIN,
    GENRE_RATING_NEUTRAL,
)


router = Router(name="onboarding")

GENRES: tuple[str, ...] = ONBOARDING_GENRES


class OnboardingStates(StatesGroup):
    rating_genres = State()


def genre_rating_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=str(score),
                    callback_data=f"genre_score:{score}",
                )
                for score in range(GENRE_RATING_MIN, GENRE_RATING_MAX + 1)
            ],
            [
                InlineKeyboardButton(
                    text="🚫 Не показывать этот жанр вообще",
                    callback_data="genre_exclude",
                )
            ],
        ],
    )


def main_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Добавить фильм", callback_data="add_movie")],
            [InlineKeyboardButton(text="Подобрать рекомендации", callback_data="recommend")],
            [
                InlineKeyboardButton(
                    text="Настроить чёрный список жанров",
                    callback_data="excluded_genres_settings",
                )
            ],
        ],
    )


def excluded_genres_keyboard(excluded_genre_ids: set[int]) -> InlineKeyboardMarkup:
    buttons = [
        InlineKeyboardButton(
            text=(
                f"🚫 {genre_name}"
                if genre_id in excluded_genre_ids
                else f"➕ {genre_name}"
            ),
            callback_data=f"eg_toggle:{genre_id}",
        )
        for genre_name, genre_id in GENRE_ID_BY_NAME.items()
    ]
    rows = [buttons[index : index + 2] for index in range(0, len(buttons), 2)]
    rows.append(
        [InlineKeyboardButton(text="Готово", callback_data="eg_done")]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def ensure_user(session: AsyncSession, message: Message) -> None:
    if message.from_user is None:
        return
    await get_or_create_user(
        session=session,
        user_id=message.from_user.id,
        telegram_username=message.from_user.username,
    )


async def start_survey(message: Message, state: FSMContext) -> None:
    await state.set_state(OnboardingStates.rating_genres)
    await state.update_data(
        current_genre_index=0,
        preferences={},
        excluded_genre_ids=[],
    )
    await message.answer(
        "Начнём с вкусового профиля. Оцени жанр от 1 до 5 "
        "или полностью исключи его:\n\n"
        f"{GENRES[0].capitalize()}",
        reply_markup=genre_rating_keyboard(),
    )


@router.message(Command("start"))
async def cmd_start(message: Message, state: FSMContext) -> None:
    if message.from_user is None:
        await message.answer("Не удалось определить пользователя Telegram.")
        return

    async with async_session() as session:
        await ensure_user(session, message)
        already_onboarded = await has_genre_preferences(session, message.from_user.id)
        await session.commit()

    if already_onboarded:
        await message.answer(
            "С возвращением. Быстрое меню закреплено у поля ввода.",
            reply_markup=main_reply_keyboard(),
        )
        await message.answer(
            "Могу добавить просмотренный фильм или подобрать рекомендации.",
            reply_markup=main_menu_keyboard(),
        )
        return

    await start_survey(message, state)


@router.message(Command("retake_survey"))
async def cmd_retake_survey(message: Message, state: FSMContext) -> None:
    if message.from_user is None:
        await message.answer("Не удалось определить пользователя Telegram.")
        return

    async with async_session() as session:
        await ensure_user(session, message)
        await session.commit()

    await start_survey(message, state)


@router.callback_query(
    OnboardingStates.rating_genres,
    F.data.startswith("genre_score:"),
)
async def handle_genre_score(callback: CallbackQuery, state: FSMContext) -> None:
    if callback.message is None or callback.from_user is None or callback.data is None:
        await callback.answer()
        return

    score = int(callback.data.split(":", maxsplit=1)[1])
    data = await state.get_data()
    current_index = int(data.get("current_genre_index", 0))
    preferences = dict(data.get("preferences", {}))
    excluded_genre_ids = set(data.get("excluded_genre_ids", []))
    genre_name = GENRES[current_index]
    genre_id = GENRE_ID_BY_NAME[genre_name]
    preferences[genre_name] = score
    excluded_genre_ids.discard(genre_id)
    await _advance_survey(
        callback,
        state,
        current_index=current_index,
        preferences=preferences,
        excluded_genre_ids=excluded_genre_ids,
    )


@router.callback_query(OnboardingStates.rating_genres, F.data == "genre_exclude")
async def handle_genre_exclusion(
    callback: CallbackQuery,
    state: FSMContext,
) -> None:
    if callback.message is None or callback.from_user is None:
        await callback.answer()
        return

    data = await state.get_data()
    current_index = int(data.get("current_genre_index", 0))
    preferences = dict(data.get("preferences", {}))
    excluded_genre_ids = set(data.get("excluded_genre_ids", []))
    genre_name = GENRES[current_index]
    preferences[genre_name] = GENRE_RATING_NEUTRAL
    excluded_genre_ids.add(GENRE_ID_BY_NAME[genre_name])
    await _advance_survey(
        callback,
        state,
        current_index=current_index,
        preferences=preferences,
        excluded_genre_ids=excluded_genre_ids,
    )


async def _advance_survey(
    callback: CallbackQuery,
    state: FSMContext,
    current_index: int,
    preferences: dict[str, int],
    excluded_genre_ids: set[int],
) -> None:
    if callback.message is None or callback.from_user is None:
        await callback.answer()
        return

    next_index = current_index + 1
    if next_index < len(GENRES):
        await state.update_data(
            current_genre_index=next_index,
            preferences=preferences,
            excluded_genre_ids=sorted(excluded_genre_ids),
        )
        await callback.message.edit_text(
            "Оцени жанр от 1 до 5 или полностью исключи его:\n\n"
            f"{GENRES[next_index].capitalize()}",
            reply_markup=genre_rating_keyboard(),
        )
        await callback.answer()
        return

    async with async_session() as session:
        await get_or_create_user(
            session=session,
            user_id=callback.from_user.id,
            telegram_username=callback.from_user.username,
        )
        await replace_genre_preferences(
            session=session,
            user_id=callback.from_user.id,
            preferences=(
                (genre, int(value))
                for genre, value in preferences.items()
            ),
        )
        await replace_excluded_genres(
            session,
            callback.from_user.id,
            excluded_genre_ids,
        )
        await session.commit()

    await state.clear()
    await callback.message.edit_text(
        "Готово, жанровый профиль и чёрный список сохранены. "
        "Теперь можно добавлять просмотренные фильмы и собирать рекомендации.",
        reply_markup=main_menu_keyboard(),
    )
    await callback.message.answer(
        "Быстрое меню закреплено у поля ввода.",
        reply_markup=main_reply_keyboard(),
    )
    await callback.answer("Профиль сохранён")


@router.message(Command("my_taste"))
async def cmd_my_taste(message: Message) -> None:
    await show_my_taste(message)


@router.message(Command("excluded_genres"))
async def cmd_excluded_genres(message: Message) -> None:
    if message.from_user is None:
        await message.answer("Не удалось определить пользователя Telegram.")
        return
    async with async_session() as session:
        await get_or_create_user(
            session,
            message.from_user.id,
            message.from_user.username,
        )
        excluded_genre_ids = await get_excluded_genre_ids(
            session,
            message.from_user.id,
        )
        await session.commit()
    await message.answer(
        _excluded_genres_text(excluded_genre_ids),
        reply_markup=excluded_genres_keyboard(excluded_genre_ids),
    )


@router.callback_query(F.data == "excluded_genres_settings")
async def callback_excluded_genres_settings(callback: CallbackQuery) -> None:
    if callback.message is None or callback.from_user is None:
        await callback.answer()
        return
    async with async_session() as session:
        await get_or_create_user(
            session,
            callback.from_user.id,
            callback.from_user.username,
        )
        excluded_genre_ids = await get_excluded_genre_ids(
            session,
            callback.from_user.id,
        )
        await session.commit()
    await callback.message.answer(
        _excluded_genres_text(excluded_genre_ids),
        reply_markup=excluded_genres_keyboard(excluded_genre_ids),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("eg_toggle:"))
async def callback_toggle_excluded_genre(callback: CallbackQuery) -> None:
    if callback.message is None or callback.from_user is None or callback.data is None:
        await callback.answer()
        return

    genre_id = int(callback.data.split(":", maxsplit=1)[1])
    if genre_id not in GENRE_NAME_BY_ID:
        await callback.answer("Неизвестный жанр")
        return

    async with async_session() as session:
        await get_or_create_user(
            session,
            callback.from_user.id,
            callback.from_user.username,
        )
        excluded_genre_ids = await get_excluded_genre_ids(
            session,
            callback.from_user.id,
        )
        await set_genre_excluded(
            session,
            callback.from_user.id,
            genre_id,
            excluded=genre_id not in excluded_genre_ids,
        )
        await session.commit()
        excluded_genre_ids = await get_excluded_genre_ids(
            session,
            callback.from_user.id,
        )

    await callback.message.edit_text(
        _excluded_genres_text(excluded_genre_ids),
        reply_markup=excluded_genres_keyboard(excluded_genre_ids),
    )
    await callback.answer("Чёрный список обновлён")


@router.callback_query(F.data == "eg_done")
async def callback_excluded_genres_done(callback: CallbackQuery) -> None:
    if callback.message is not None:
        await callback.message.edit_text("Чёрный список жанров сохранён.")
    await callback.answer()


async def show_my_taste(message: Message) -> None:
    if message.from_user is None:
        await message.answer("Не удалось определить пользователя Telegram.")
        return

    async with async_session() as session:
        preferences = await get_genre_preferences(session, message.from_user.id)
        excluded_genre_ids = await get_excluded_genre_ids(
            session,
            message.from_user.id,
        )

    if not preferences:
        await message.answer("Профиль ещё не заполнен. Запусти /retake_survey.")
        return

    lines = [f"{item.genre}: {item.score}/5" for item in preferences]
    excluded_names = [
        GENRE_NAME_BY_ID[genre_id]
        for genre_id in sorted(excluded_genre_ids)
        if genre_id in GENRE_NAME_BY_ID
    ]
    blacklist_text = (
        ", ".join(excluded_names)
        if excluded_names
        else "пуст"
    )
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Настроить чёрный список",
                    callback_data="excluded_genres_settings",
                )
            ]
        ]
    )
    await message.answer(
        "Твой жанровый профиль:\n\n"
        + "\n".join(lines)
        + f"\n\nЧёрный список: {blacklist_text}",
        reply_markup=keyboard,
    )


def _excluded_genres_text(excluded_genre_ids: set[int]) -> str:
    excluded_names = [
        genre_name
        for genre_name, genre_id in GENRE_ID_BY_NAME.items()
        if genre_id in excluded_genre_ids
    ]
    if excluded_names:
        current = ", ".join(excluded_names)
    else:
        current = "пуст"
    return (
        "Чёрный список жанров. Фильмы с отмеченными жанрами "
        "никогда не попадут в рекомендации.\n\n"
        f"Сейчас: {current}\n\n"
        "🚫 — исключён, ➕ — можно добавить в список."
    )
