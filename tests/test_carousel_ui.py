import unittest

from app.handlers.recommend import (
    _navigation_target,
    _next_available_cursor,
)
from app.keyboards.inline import (
    RecommendationCallback,
    add_rating_keyboard,
    add_search_result_keyboard,
    excluded_genres_keyboard,
    genre_rating_keyboard,
    recommendation_keyboard,
    recommendation_end_keyboard,
    recommendation_filter_keyboard,
    recommendation_rating_keyboard,
    recommendation_status_keyboard,
    taste_settings_keyboard,
)
from app.ui.movie_cards import TELEGRAM_CAPTION_LIMIT, build_movie_caption


class CarouselUiTests(unittest.TestCase):
    def test_only_action_autoadvance_skips_movies_with_a_status(self) -> None:
        pool = [
            {"tmdb_id": 10},
            {"tmdb_id": 20},
            {"tmdb_id": 30},
        ]

        self.assertEqual(_next_available_cursor(pool, {20}, 1), 2)
        self.assertEqual(_next_available_cursor(pool, {20, 30}, 1), 3)

    def test_manual_navigation_keeps_processed_positions_and_reaches_end(self) -> None:
        pool = [
            {"tmdb_id": 10},
            {"tmdb_id": 20},
            {"tmdb_id": 30},
        ]

        self.assertEqual(_navigation_target(pool, 2, "b"), 1)
        self.assertEqual(_navigation_target(pool, 2, "n"), 3)
        self.assertEqual(_navigation_target(pool, 0, "b"), 0)

    def test_processed_card_replaces_actions_with_status_and_undo(self) -> None:
        keyboard = recommendation_status_keyboard(
            "abcdefgh",
            1,
            3,
            "📌 В планах",
        )
        texts = [
            button.text
            for row in keyboard.inline_keyboard
            for button in row
        ]

        self.assertIn("2/3", texts)
        self.assertIn("📌 В планах", texts)
        self.assertIn("↩️ Отменить", texts)
        self.assertIn("🔄 Новая подборка", texts)
        self.assertNotIn("📌 В планы", texts)
        self.assertNotIn("✅ Смотрел", texts)

    def test_end_screen_can_navigate_back_to_stable_pool(self) -> None:
        keyboard = recommendation_end_keyboard("abcdefgh", 3)
        buttons = [button for row in keyboard.inline_keyboard for button in row]

        self.assertIn("◀ К последнему фильму", [button.text for button in buttons])
        back = next(
            button for button in buttons if button.text == "◀ К последнему фильму"
        )
        callback = RecommendationCallback.unpack(back.callback_data)
        self.assertEqual(callback.action, "b")
        self.assertEqual(callback.cursor, 3)

    def test_callback_data_stays_below_telegram_limit(self) -> None:
        keyboards = (
            recommendation_keyboard("abcdefgh", 59, 60),
            recommendation_rating_keyboard("abcdefgh", 59),
            recommendation_status_keyboard(
                "abcdefgh",
                59,
                60,
                "✅ Просмотрен, оценка 10/10",
            ),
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
