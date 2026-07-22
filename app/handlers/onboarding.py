from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import SURVEY_PROMPT_COOLDOWN_HOURS
from app.constants import GENRE_ID_BY_NAME, GENRE_NAME_BY_ID, ONBOARDING_GENRES
from app.db.crud import (
    disable_survey_prompt,
    get_excluded_genre_ids,
    get_genre_preferences,
    get_or_create_user,
    has_genre_preferences,
    record_survey_prompt,
    replace_excluded_genres,
    replace_genre_preferences,
    set_genre_excluded,
    set_full_survey_completed,
    should_show_survey_prompt,
)
from app.db.session import async_session
from app.keyboards.inline import (
    ProfileCallback,
    excluded_genres_keyboard,
    genre_rating_keyboard,
    quick_genre_keyboard,
    survey_prompt_keyboard,
    taste_settings_keyboard,
)
from app.keyboards.menu import main_reply_keyboard
from app.recommender_settings import (
    GENRE_RATING_MAX,
    GENRE_RATING_NEUTRAL,
)
from app.services import activity


router = Router(name="onboarding")

GENRES: tuple[str, ...] = ONBOARDING_GENRES


class OnboardingStates(StatesGroup):
    quick_genres = State()
    rating_genres = State()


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


async def start_quick_onboarding(message: Message, state: FSMContext) -> None:
    await state.set_state(OnboardingStates.quick_genres)
    await state.update_data(selected_genre_ids=[])
    await message.answer(
        "Привет! Я помогу быстро найти кино под твой вкус.\n\n"
        "Выбери 2–3 любимых жанра:",
        reply_markup=quick_genre_keyboard(set()),
    )


@router.message(Command("start"))
async def cmd_start(message: Message, state: FSMContext) -> None:
    if message.from_user is None:
        await message.answer("Не удалось определить пользователя Telegram.")
        return

    async with async_session() as session:
        await ensure_user(session, message)
        already_onboarded = await has_genre_preferences(session, message.from_user.id)
        is_first_start = not await activity.has_activity(
            session,
            message.from_user.id,
            "start",
        )
        await session.commit()
        if is_first_start:
            await activity.log_activity(
                message.from_user.id,
                "start",
                None,
                session=session,
            )

    if already_onboarded:
        await message.answer(
            "С возвращением в FilmHelper.\n\n"
            "🎬 «Рекомендации» открывает карусель в одном сообщении.\n"
            "✅, 📌 и 👎 открывают компактные списки: номер ведёт к карточке, "
            "а действия возвращают на ту же страницу.",
            reply_markup=main_reply_keyboard(),
        )
        return

    await start_quick_onboarding(message, state)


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
    OnboardingStates.quick_genres,
    ProfileCallback.filter(F.action == "q"),
)
async def handle_quick_genre_toggle(
    callback: CallbackQuery,
    callback_data: ProfileCallback,
    state: FSMContext,
) -> None:
    if callback.message is None:
        await callback.answer()
        return
    if callback_data.value not in GENRE_NAME_BY_ID:
        await callback.answer("Неизвестный жанр")
        return

    data = await state.get_data()
    selected_genre_ids = set(data.get("selected_genre_ids", []))
    if callback_data.value in selected_genre_ids:
        selected_genre_ids.remove(callback_data.value)
    else:
        selected_genre_ids.add(callback_data.value)
    await state.update_data(selected_genre_ids=sorted(selected_genre_ids))
    await callback.message.edit_reply_markup(
        reply_markup=quick_genre_keyboard(selected_genre_ids)
    )
    await callback.answer()


@router.callback_query(
    OnboardingStates.quick_genres,
    ProfileCallback.filter(F.action == "k"),
)
async def handle_quick_genres_done(
    callback: CallbackQuery,
    state: FSMContext,
) -> None:
    if callback.message is None or callback.from_user is None:
        await callback.answer()
        return

    data = await state.get_data()
    selected_genre_ids = set(data.get("selected_genre_ids", []))
    if not selected_genre_ids:
        await callback.answer("Выбери хотя бы один любимый жанр", show_alert=True)
        return

    preferences = {
        genre_name: (
            GENRE_RATING_MAX
            if genre_id in selected_genre_ids
            else GENRE_RATING_NEUTRAL
        )
        for genre_name, genre_id in GENRE_ID_BY_NAME.items()
    }
    async with async_session() as session:
        await get_or_create_user(
            session,
            callback.from_user.id,
            callback.from_user.username,
        )
        await replace_genre_preferences(
            session,
            callback.from_user.id,
            preferences.items(),
        )
        await replace_excluded_genres(session, callback.from_user.id, [])
        await set_full_survey_completed(
            session,
            callback.from_user.id,
            completed=False,
        )
        await session.commit()
        await activity.log_activity(
            callback.from_user.id,
            "filters_changed",
            {
                "filter": "quick_genre_preferences",
                "selected_genre_ids": sorted(selected_genre_ids),
            },
            session=session,
        )

    await state.clear()
    await callback.answer("Собираю первую подборку...")
    await callback.message.edit_text("Отлично, вкус уловил. Первая подборка уже в пути!")
    await callback.message.answer(
        "Быстрое меню закреплено у поля ввода.",
        reply_markup=main_reply_keyboard(),
    )

    # Локальный импорт не связывает роутеры циклически при запуске приложения.
    from app.handlers.recommend import send_recommendation_carousel

    await send_recommendation_carousel(
        callback.message,
        year_from=None,
        year_to=None,
        user_id=callback.from_user.id,
        username=callback.from_user.username,
        show_survey_prompt=False,
    )


@router.callback_query(
    OnboardingStates.rating_genres,
    ProfileCallback.filter(F.action == "s"),
)
async def handle_genre_score(
    callback: CallbackQuery,
    callback_data: ProfileCallback,
    state: FSMContext,
) -> None:
    if callback.message is None or callback.from_user is None:
        await callback.answer()
        return

    score = callback_data.value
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


@router.callback_query(
    OnboardingStates.rating_genres,
    ProfileCallback.filter(F.action == "x"),
)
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
        await set_full_survey_completed(session, callback.from_user.id)
        await session.commit()
        await activity.log_activity(
            callback.from_user.id,
            "filters_changed",
            {
                "filter": "genre_preferences",
                "preferences": {
                    genre: int(value)
                    for genre, value in sorted(preferences.items())
                },
                "excluded_genre_ids": sorted(excluded_genre_ids),
            },
            session=session,
        )

    await state.clear()
    await callback.message.edit_text(
        "Готово, жанровый профиль и чёрный список сохранены. "
        "Теперь выбери «🎬 Рекомендации» или добавь просмотренный фильм "
        "через «➕ Добавить фильм».",
    )
    await callback.message.answer(
        "Быстрое меню закреплено у поля ввода.",
        reply_markup=main_reply_keyboard(),
    )
    await callback.answer("Профиль сохранён")


@router.callback_query(ProfileCallback.filter(F.action == "f"))
async def callback_start_full_survey(
    callback: CallbackQuery,
    state: FSMContext,
) -> None:
    if callback.message is None:
        await callback.answer()
        return
    await callback.answer()
    await start_survey(callback.message, state)


@router.callback_query(ProfileCallback.filter(F.action == "a"))
async def callback_accept_survey_prompt(
    callback: CallbackQuery,
    state: FSMContext,
) -> None:
    if callback.message is None or callback.from_user is None:
        await callback.answer()
        return
    async with async_session() as session:
        await record_survey_prompt(session, callback.from_user.id)
        await session.commit()
    await callback.message.edit_text("Запускаю точную настройку вкусов.")
    await callback.answer()
    await start_survey(callback.message, state)


@router.callback_query(ProfileCallback.filter(F.action == "l"))
async def callback_delay_survey_prompt(callback: CallbackQuery) -> None:
    if callback.message is None or callback.from_user is None:
        await callback.answer()
        return
    async with async_session() as session:
        await record_survey_prompt(session, callback.from_user.id)
        await session.commit()
    await callback.message.edit_text("Хорошо, напомню не раньше чем через сутки.")
    await callback.answer()


@router.callback_query(ProfileCallback.filter(F.action == "z"))
async def callback_disable_survey_prompt(callback: CallbackQuery) -> None:
    if callback.message is None or callback.from_user is None:
        await callback.answer()
        return
    async with async_session() as session:
        await disable_survey_prompt(session, callback.from_user.id)
        await session.commit()
    await callback.message.edit_text("Больше не буду предлагать полную настройку.")
    await callback.answer()


async def maybe_send_survey_prompt(message: Message, user_id: int) -> bool:
    async with async_session() as session:
        due = await should_show_survey_prompt(
            session,
            user_id,
            SURVEY_PROMPT_COOLDOWN_HOURS,
        )
        if not due:
            return False
        await record_survey_prompt(session, user_id)
        await session.commit()

    await message.answer(
        "Хочешь рекомендации точнее? Пройди полную настройку вкусов — 2 минуты.",
        reply_markup=survey_prompt_keyboard(),
    )
    return True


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


@router.callback_query(ProfileCallback.filter(F.action == "o"))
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


@router.callback_query(ProfileCallback.filter(F.action == "t"))
async def callback_toggle_excluded_genre(
    callback: CallbackQuery,
    callback_data: ProfileCallback,
) -> None:
    if callback.message is None or callback.from_user is None:
        await callback.answer()
        return

    genre_id = callback_data.value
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
        excluded = genre_id not in excluded_genre_ids
        await set_genre_excluded(
            session,
            callback.from_user.id,
            genre_id,
            excluded=excluded,
        )
        await session.commit()
        await activity.log_activity(
            callback.from_user.id,
            "filters_changed",
            {
                "filter": "excluded_genres",
                "genre_id": genre_id,
                "genre": GENRE_NAME_BY_ID[genre_id],
                "excluded": excluded,
            },
            session=session,
        )
        excluded_genre_ids = await get_excluded_genre_ids(
            session,
            callback.from_user.id,
        )

    await callback.message.edit_text(
        _excluded_genres_text(excluded_genre_ids),
        reply_markup=excluded_genres_keyboard(excluded_genre_ids),
    )
    await callback.answer("Чёрный список обновлён")


@router.callback_query(ProfileCallback.filter(F.action == "d"))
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
    await message.answer(
        "Твой жанровый профиль:\n\n"
        + "\n".join(lines)
        + f"\n\nЧёрный список: {blacklist_text}",
        reply_markup=taste_settings_keyboard(),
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
