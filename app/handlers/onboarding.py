from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants import ONBOARDING_GENRES
from app.db.crud import (
    get_genre_preferences,
    get_or_create_user,
    has_genre_preferences,
    replace_genre_preferences,
)
from app.db.session import async_session
from app.keyboards.menu import main_reply_keyboard
from app.recommender_settings import GENRE_RATING_MAX, GENRE_RATING_MIN


router = Router(name="onboarding")

GENRES: tuple[str, ...] = ONBOARDING_GENRES


class OnboardingStates(StatesGroup):
    rating_genres = State()


def genre_rating_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=str(score), callback_data=f"genre_score:{score}")
                for score in range(GENRE_RATING_MIN, GENRE_RATING_MAX + 1)
            ],
        ],
    )


def main_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Добавить фильм", callback_data="add_movie")],
            [InlineKeyboardButton(text="Подобрать рекомендации", callback_data="recommend")],
        ],
    )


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
    await state.update_data(current_genre_index=0, preferences={})
    await message.answer(
        "Начнём с вкусового профиля. Оцени жанр от 1 до 5:\n\n"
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


@router.callback_query(OnboardingStates.rating_genres, F.data.startswith("genre_score:"))
async def handle_genre_score(callback: CallbackQuery, state: FSMContext) -> None:
    if callback.message is None or callback.from_user is None or callback.data is None:
        await callback.answer()
        return

    score = int(callback.data.split(":", maxsplit=1)[1])
    data = await state.get_data()
    current_index = int(data.get("current_genre_index", 0))
    preferences = dict(data.get("preferences", {}))
    preferences[GENRES[current_index]] = score

    next_index = current_index + 1
    if next_index < len(GENRES):
        await state.update_data(current_genre_index=next_index, preferences=preferences)
        await callback.message.edit_text(
            "Оцени жанр от 1 до 5:\n\n"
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
            preferences=((genre, int(value)) for genre, value in preferences.items()),
        )
        await session.commit()

    await state.clear()
    await callback.message.edit_text(
        "Готово, жанровый профиль сохранён. Теперь можно добавлять просмотренные фильмы "
        "и собирать рекомендации.",
        reply_markup=main_menu_keyboard(),
    )
    await callback.message.answer("Быстрое меню закреплено у поля ввода.", reply_markup=main_reply_keyboard())
    await callback.answer("Профиль сохранён")


@router.message(Command("my_taste"))
async def cmd_my_taste(message: Message) -> None:
    await show_my_taste(message)


async def show_my_taste(message: Message) -> None:
    if message.from_user is None:
        await message.answer("Не удалось определить пользователя Telegram.")
        return

    async with async_session() as session:
        preferences = await get_genre_preferences(session, message.from_user.id)

    if not preferences:
        await message.answer("Профиль ещё не заполнен. Запусти /retake_survey.")
        return

    lines = [f"{item.genre}: {item.score}/5" for item in preferences]
    await message.answer("Твой жанровый профиль:\n\n" + "\n".join(lines))
