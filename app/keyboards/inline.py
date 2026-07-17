from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.recommender_settings import MOVIE_RATING_MAX, MOVIE_RATING_MIN


class RecommendationCallback(CallbackData, prefix="rc"):
    action: str
    token: str
    cursor: int
    value: int


def recommendation_keyboard(
    token: str,
    cursor: int,
    total: int,
) -> InlineKeyboardMarkup:
    previous_action = "b" if cursor > 0 else "i"
    next_action = "n" if cursor + 1 < total else "n"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                _recommendation_button("◀", previous_action, token, cursor),
                _recommendation_button(
                    f"{cursor + 1}/{total}",
                    "i",
                    token,
                    cursor,
                ),
                _recommendation_button("▶", next_action, token, cursor),
            ],
            [
                _recommendation_button("📌 В планы", "p", token, cursor),
                _recommendation_button("✅ Смотрел", "w", token, cursor),
            ],
            [
                _recommendation_button("👎 Не нравится", "d", token, cursor),
            ],
            [
                _recommendation_button("🔄 Новая подборка", "r", token, cursor),
            ],
        ],
    )


def recommendation_rating_keyboard(
    token: str,
    cursor: int,
) -> InlineKeyboardMarkup:
    buttons = [
        _recommendation_button(str(score), "v", token, cursor, value=score)
        for score in range(MOVIE_RATING_MIN, MOVIE_RATING_MAX + 1)
    ]
    return InlineKeyboardMarkup(
        inline_keyboard=[
            buttons[:6],
            buttons[6:],
            [_recommendation_button("◀ Назад", "c", token, cursor)],
        ],
    )


def recommendation_end_keyboard(
    token: str,
    cursor: int,
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [_recommendation_button("🔄 Новая подборка", "r", token, cursor)],
        ],
    )


def _recommendation_button(
    text: str,
    action: str,
    token: str,
    cursor: int,
    *,
    value: int = -1,
) -> InlineKeyboardButton:
    return InlineKeyboardButton(
        text=text,
        callback_data=RecommendationCallback(
            action=action,
            token=token,
            cursor=cursor,
            value=value,
        ).pack(),
    )
