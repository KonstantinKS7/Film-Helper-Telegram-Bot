from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.constants import GENRE_ID_BY_NAME
from app.recommender_settings import (
    GENRE_RATING_MAX,
    GENRE_RATING_MIN,
    MOVIE_RATING_MAX,
    MOVIE_RATING_MIN,
    MIN_FILTER_YEAR,
)


class RecommendationCallback(CallbackData, prefix="rc"):
    action: str
    token: str
    cursor: int
    value: int


class MovieListCallback(CallbackData, prefix="ml"):
    kind: str
    action: str
    page: int
    movie: int
    value: int


class RecommendationFilterCallback(CallbackData, prefix="rf"):
    action: str
    genre: int


class RecommendationRequestCallback(CallbackData, prefix="rq"):
    action: str
    value: int


class ProfileCallback(CallbackData, prefix="pf"):
    action: str
    value: int


class AddMovieCallback(CallbackData, prefix="am"):
    action: str
    value: int


LIST_KIND_CODES = {
    "watched": "w",
    "planned": "p",
    "disliked": "d",
}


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


def recommendation_status_keyboard(
    token: str,
    cursor: int,
    total: int,
    status_text: str,
) -> InlineKeyboardMarkup:
    previous_action = "b" if cursor > 0 else "i"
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
                _recommendation_button("▶", "n", token, cursor),
            ],
            [_recommendation_button(status_text, "i", token, cursor)],
            [_recommendation_button("↩️ Отменить", "u", token, cursor)],
            [
                _recommendation_button("🔄 Новая подборка", "r", token, cursor),
            ],
        ],
    )


def recommendation_request_keyboard(
    selected_genre_id: int | None,
    year_filter_text: str,
) -> InlineKeyboardMarkup:
    genre_buttons = [
        InlineKeyboardButton(
            text=(
                f"✓ {genre_name.capitalize()}"
                if genre_id == selected_genre_id
                else genre_name.capitalize()
            ),
            callback_data=RecommendationRequestCallback(
                action="g",
                value=genre_id,
            ).pack(),
        )
        for genre_name, genre_id in GENRE_ID_BY_NAME.items()
    ]
    rows = [
        genre_buttons[index : index + 2]
        for index in range(0, len(genre_buttons), 2)
    ]
    any_text = "✨ Любой (по моему вкусу)"
    if selected_genre_id is None:
        any_text = f"✓ {any_text}"
    rows.extend(
        [
            [
                InlineKeyboardButton(
                    text=any_text,
                    callback_data=RecommendationRequestCallback(
                        action="g",
                        value=0,
                    ).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text=f"📅 Годы: {year_filter_text}",
                    callback_data=RecommendationRequestCallback(
                        action="y",
                        value=selected_genre_id or 0,
                    ).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="🎬 Подобрать",
                    callback_data=RecommendationRequestCallback(
                        action="go",
                        value=selected_genre_id or 0,
                    ).pack(),
                )
            ],
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def recommendation_filter_keyboard(
    year_from: int | None = None,
    year_to: int | None = None,
    *,
    current_year: int | None = None,
    selected_genre_id: int | None = None,
) -> InlineKeyboardMarkup:
    presets = (
        ("new", "🆕 Новинки"),
        ("ten", "📆 Последние 10 лет"),
        ("00s", "🕰 2000-е"),
        ("old", "📼 Классика"),
        ("any", "🎞 Любые годы"),
        ("custom", "✏️ Свой диапазон"),
    )
    selected_action = next(
        (
            action
            for action, _ in presets[:-1]
            if year_preset_range(action, current_year=current_year)
            == (year_from, year_to)
        ),
        None,
    )
    if selected_action is None:
        selected_action = "custom"
    buttons = [
        InlineKeyboardButton(
            text=f"✓ {label}" if action == selected_action else label,
            callback_data=RecommendationFilterCallback(
                action=action,
                genre=selected_genre_id or 0,
            ).pack(),
        )
        for action, label in presets
    ]
    return InlineKeyboardMarkup(
        inline_keyboard=[
            buttons[:2],
            buttons[2:4],
            [buttons[4]],
            [buttons[5]],
            [
                InlineKeyboardButton(
                    text="🎭 К выбору жанра",
                    callback_data=RecommendationRequestCallback(
                        action="back",
                        value=selected_genre_id or 0,
                    ).pack(),
                )
            ],
        ]
    )


def year_preset_range(
    action: str,
    *,
    current_year: int | None = None,
) -> tuple[int | None, int | None] | None:
    if current_year is None:
        from datetime import datetime, timezone

        current_year = datetime.now(timezone.utc).year
    return {
        "new": (current_year - 2, current_year),
        "ten": (current_year - 9, current_year),
        "00s": (2000, 2009),
        "old": (MIN_FILTER_YEAR, 1999),
        "any": (None, None),
    }.get(action)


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
            [
                _recommendation_button(
                    "◀ К последнему фильму",
                    "b",
                    token,
                    cursor,
                )
            ],
            [_recommendation_button("🔄 Новая подборка", "r", token, cursor)],
        ],
    )


def movie_list_keyboard(
    list_type: str,
    page: int,
    page_count: int,
    numbered_movies: list[tuple[int, int]],
) -> InlineKeyboardMarkup:
    kind = LIST_KIND_CODES[list_type]
    number_buttons = [
        _movie_list_button(
            str(number),
            kind,
            "o",
            page,
            tmdb_id,
        )
        for number, tmdb_id in numbered_movies
    ]
    rows = [
        number_buttons[index : index + 4]
        for index in range(0, len(number_buttons), 4)
    ]
    navigation: list[InlineKeyboardButton] = []
    if page > 0:
        navigation.append(
            _movie_list_button("◀ стр.", kind, "g", page - 1, 0)
        )
    if page + 1 < page_count:
        navigation.append(
            _movie_list_button("стр. ▶", kind, "g", page + 1, 0)
        )
    if navigation:
        rows.append(navigation)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def movie_list_card_keyboard(
    list_type: str,
    page: int,
    tmdb_id: int,
) -> InlineKeyboardMarkup:
    kind = LIST_KIND_CODES[list_type]
    if list_type == "planned":
        action_rows = [
            [
                _movie_list_button(
                    "✅ Посмотрел",
                    kind,
                    "m",
                    page,
                    tmdb_id,
                ),
                _movie_list_button(
                    "🗑 Убрать",
                    kind,
                    "x",
                    page,
                    tmdb_id,
                ),
            ]
        ]
    elif list_type == "watched":
        action_rows = [
            [
                _movie_list_button(
                    "✏️ Изменить оценку",
                    kind,
                    "e",
                    page,
                    tmdb_id,
                )
            ],
            [
                _movie_list_button(
                    "🗑 Удалить",
                    kind,
                    "x",
                    page,
                    tmdb_id,
                )
            ],
        ]
    else:
        action_rows = [
            [
                _movie_list_button(
                    "↩️ Вернуть в рекомендации",
                    kind,
                    "u",
                    page,
                    tmdb_id,
                )
            ]
        ]
    action_rows.append(
        [_movie_list_button("◀ К списку", kind, "b", page, tmdb_id)]
    )
    return InlineKeyboardMarkup(inline_keyboard=action_rows)


def movie_list_rating_keyboard(
    list_type: str,
    page: int,
    tmdb_id: int,
) -> InlineKeyboardMarkup:
    kind = LIST_KIND_CODES[list_type]
    buttons = [
        _movie_list_button(
            str(score),
            kind,
            "v",
            page,
            tmdb_id,
            value=score,
        )
        for score in range(MOVIE_RATING_MIN, MOVIE_RATING_MAX + 1)
    ]
    return InlineKeyboardMarkup(
        inline_keyboard=[
            buttons[:6],
            buttons[6:],
            [
                _movie_list_button(
                    "◀ К карточке",
                    kind,
                    "o",
                    page,
                    tmdb_id,
                )
            ],
        ],
    )


def genre_rating_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=str(score),
                    callback_data=ProfileCallback(
                        action="s",
                        value=score,
                    ).pack(),
                )
                for score in range(GENRE_RATING_MIN, GENRE_RATING_MAX + 1)
            ],
            [
                InlineKeyboardButton(
                    text="🚫 Не показывать этот жанр вообще",
                    callback_data=ProfileCallback(action="x", value=0).pack(),
                )
            ],
        ]
    )


def quick_genre_keyboard(selected_genre_ids: set[int]) -> InlineKeyboardMarkup:
    buttons = [
        InlineKeyboardButton(
            text=(
                f"✓ {genre_name.capitalize()}"
                if genre_id in selected_genre_ids
                else genre_name.capitalize()
            ),
            callback_data=ProfileCallback(action="q", value=genre_id).pack(),
        )
        for genre_name, genre_id in GENRE_ID_BY_NAME.items()
    ]
    rows = [buttons[index : index + 2] for index in range(0, len(buttons), 2)]
    done_text = "Готово" if selected_genre_ids else "Готово · выбери хотя бы 1"
    rows.append(
        [
            InlineKeyboardButton(
                text=done_text,
                callback_data=ProfileCallback(action="k", value=0).pack(),
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def survey_prompt_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🎯 Настроить",
                    callback_data=ProfileCallback(action="a", value=0).pack(),
                ),
                InlineKeyboardButton(
                    text="Позже",
                    callback_data=ProfileCallback(action="l", value=0).pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text="Не предлагать больше",
                    callback_data=ProfileCallback(action="z", value=0).pack(),
                )
            ],
        ]
    )


def excluded_genres_keyboard(
    excluded_genre_ids: set[int],
) -> InlineKeyboardMarkup:
    buttons = [
        InlineKeyboardButton(
            text=(
                f"🚫 {genre_name}"
                if genre_id in excluded_genre_ids
                else f"➕ {genre_name}"
            ),
            callback_data=ProfileCallback(
                action="t",
                value=genre_id,
            ).pack(),
        )
        for genre_name, genre_id in GENRE_ID_BY_NAME.items()
    ]
    rows = [buttons[index : index + 2] for index in range(0, len(buttons), 2)]
    rows.append(
        [
            InlineKeyboardButton(
                text="Готово",
                callback_data=ProfileCallback(action="d", value=0).pack(),
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def taste_settings_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🎯 Точная настройка вкусов",
                    callback_data=ProfileCallback(action="f", value=0).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="Настроить чёрный список",
                    callback_data=ProfileCallback(action="o", value=0).pack(),
                )
            ]
        ]
    )


def add_cancel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Отмена",
                    callback_data=AddMovieCallback(action="c", value=0).pack(),
                )
            ]
        ]
    )


def add_rating_keyboard() -> InlineKeyboardMarkup:
    buttons = [
        InlineKeyboardButton(
            text=str(score),
            callback_data=AddMovieCallback(
                action="r",
                value=score,
            ).pack(),
        )
        for score in range(MOVIE_RATING_MIN, MOVIE_RATING_MAX + 1)
    ]
    return InlineKeyboardMarkup(
        inline_keyboard=[
            buttons[:6],
            buttons[6:],
            [
                InlineKeyboardButton(
                    text="Отмена",
                    callback_data=AddMovieCallback(action="c", value=0).pack(),
                )
            ],
        ]
    )


def add_search_result_keyboard(tmdb_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Выбрать",
                    callback_data=AddMovieCallback(
                        action="s",
                        value=tmdb_id,
                    ).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="Отмена",
                    callback_data=AddMovieCallback(action="c", value=0).pack(),
                )
            ],
        ]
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


def _movie_list_button(
    text: str,
    kind: str,
    action: str,
    page: int,
    movie: int,
    *,
    value: int = -1,
) -> InlineKeyboardButton:
    return InlineKeyboardButton(
        text=text,
        callback_data=MovieListCallback(
            kind=kind,
            action=action,
            page=page,
            movie=movie,
            value=value,
        ).pack(),
    )
