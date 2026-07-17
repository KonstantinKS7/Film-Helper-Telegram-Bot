import unittest

from app.handlers.recommend import (
    _next_available_cursor,
    _previous_available_cursor,
)
from app.keyboards.inline import (
    add_rating_keyboard,
    add_search_result_keyboard,
    excluded_genres_keyboard,
    genre_rating_keyboard,
    recommendation_keyboard,
    recommendation_filter_keyboard,
    recommendation_rating_keyboard,
    taste_settings_keyboard,
)
from app.ui.movie_cards import TELEGRAM_CAPTION_LIMIT, build_movie_caption


class CarouselUiTests(unittest.TestCase):
    def test_navigation_skips_movies_with_a_status(self) -> None:
        pool = [
            {"tmdb_id": 10},
            {"tmdb_id": 20},
            {"tmdb_id": 30},
        ]

        self.assertEqual(_next_available_cursor(pool, {20}, 1), 2)
        self.assertEqual(_next_available_cursor(pool, {20, 30}, 1), 3)
        self.assertEqual(_previous_available_cursor(pool, {20}, 1), 0)

    def test_callback_data_stays_below_telegram_limit(self) -> None:
        keyboards = (
            recommendation_keyboard("abcdefgh", 59, 60),
            recommendation_rating_keyboard("abcdefgh", 59),
            recommendation_filter_keyboard(),
            genre_rating_keyboard(),
            excluded_genres_keyboard({35, 18}),
            taste_settings_keyboard(),
            add_rating_keyboard(),
            add_search_result_keyboard(999999999),
        )

        callback_data = [
            button.callback_data
            for keyboard in keyboards
            for row in keyboard.inline_keyboard
            for button in row
        ]

        self.assertTrue(callback_data)
        self.assertTrue(
            all(
                value is not None and len(value.encode("utf-8")) <= 64
                for value in callback_data
            )
        )

    def test_caption_contains_card_fields_and_fits_limit(self) -> None:
        caption = build_movie_caption(
            {
                "title": "Очень длинный фильм",
                "year": 2026,
                "rating": 8.25,
                "genres": ["драма", "триллер"],
                "overview": "Описание " * 500,
            }
        )

        self.assertIn("Очень длинный фильм (2026)", caption)
        self.assertIn("TMDB: 8.2/10", caption)
        self.assertIn("драма, триллер", caption)
        self.assertLessEqual(len(caption), TELEGRAM_CAPTION_LIMIT)


if __name__ == "__main__":
    unittest.main()
