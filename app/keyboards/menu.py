from aiogram.types import KeyboardButton, ReplyKeyboardMarkup


RECOMMEND_BUTTON = "🎬 Рекомендации"
ADD_MOVIE_BUTTON = "➕ Добавить фильм"
MY_MOVIES_BUTTON = "📋 Мои фильмы"
PLANNED_BUTTON = "🕒 В планах"
DISLIKED_BUTTON = "🚫 Не хочу смотреть"
MY_TASTE_BUTTON = "🎭 Мой вкус"
HELP_BUTTON = "❓ Помощь"


def main_reply_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=RECOMMEND_BUTTON), KeyboardButton(text=ADD_MOVIE_BUTTON)],
            [KeyboardButton(text=MY_MOVIES_BUTTON), KeyboardButton(text=PLANNED_BUTTON)],
            [KeyboardButton(text=DISLIKED_BUTTON), KeyboardButton(text=MY_TASTE_BUTTON)],
            [KeyboardButton(text=HELP_BUTTON)],
        ],
        resize_keyboard=True,
    )
