import unittest

from app.recommender_settings import (
    GENRE_SCORE_WEIGHT,
    KEYWORD_SCORE_WEIGHT,
    PERSON_SCORE_WEIGHT,
    POPULARITY_SCORE_WEIGHT,
    QUALITY_SCORE_WEIGHT,
)
from app.services.recommender import (
    MovieSignals,
    TasteProfile,
    _candidate_allowed,
    _score_components,
)


class RecommenderScoringTests(unittest.TestCase):
    def test_favorite_director_outweighs_genre_rating_two(self) -> None:
        profile = TasteProfile(
            directors={"10": 4.0},
            actors={},
            keywords={},
            mean_rating=6.0,
        )
        components = _score_components(
            movie={
                "genre_ids": [18],
                "vote_average": 0,
                "vote_count": 0,
                "popularity": 0,
            },
            signals=MovieSignals(
                directors=(10,),
                actors=(),
                keywords=(),
            ),
            genre_scores_by_id={18: 2},
            taste_profile=profile,
            max_popularity=1,
        )

        self.assertEqual(components["genre"], -0.5)
        self.assertEqual(components["person"], 1.0)
        self.assertGreater(
            components["person"] * PERSON_SCORE_WEIGHT,
            abs(components["genre"] * GENRE_SCORE_WEIGHT),
        )

    def test_explicit_blacklist_always_excludes_candidate(self) -> None:
        candidate = {
            "tmdb_id": 100,
            "genre_ids": [18, 35],
            "year": 2026,
            "vote_average": 10,
            "vote_count": 1_000_000,
            "popularity": 1_000_000,
        }

        self.assertTrue(
            _candidate_allowed(
                candidate,
                base_excluded_ids=set(),
                shown_ids=set(),
                excluded_genre_ids=set(),
                year_from=None,
                year_to=None,
                apply_year_filter=False,
            )
        )
        self.assertFalse(
            _candidate_allowed(
                candidate,
                base_excluded_ids=set(),
                shown_ids=set(),
                excluded_genre_ids={35},
                year_from=None,
                year_to=None,
                apply_year_filter=False,
            )
        )

    def test_score_weights_sum_to_one(self) -> None:
        self.assertAlmostEqual(
            GENRE_SCORE_WEIGHT
            + PERSON_SCORE_WEIGHT
            + KEYWORD_SCORE_WEIGHT
            + QUALITY_SCORE_WEIGHT
            + POPULARITY_SCORE_WEIGHT,
            1.0,
        )


if __name__ == "__main__":
    unittest.main()
