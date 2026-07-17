import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from app.recommender_settings import (
    GENRE_SCORE_WEIGHT,
    KEYWORD_SCORE_WEIGHT,
    PERSON_SCORE_WEIGHT,
    POPULARITY_SCORE_WEIGHT,
    QUALITY_SCORE_WEIGHT,
    TOP_METADATA_CANDIDATES,
)
from app.services.recommender import (
    MovieSignals,
    TasteProfile,
    _candidate_allowed,
    _score_and_rank_candidates,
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


class CandidateMetadataScoringTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_cheap_top_is_enriched_with_limited_concurrency(
        self,
    ) -> None:
        client = _FakeMetadataClient()
        candidates = [
            {
                "tmdb_id": tmdb_id,
                "genre_ids": [18],
                "vote_average": 7,
                "vote_count": 1000,
                "popularity": float(tmdb_id),
            }
            for tmdb_id in range(1, TOP_METADATA_CANDIDATES + 6)
        ]
        profile = TasteProfile(
            directors={
                str(tmdb_id): 1.0
                for tmdb_id in range(1, TOP_METADATA_CANDIDATES + 6)
            },
            actors={},
            keywords={},
            mean_rating=7.0,
        )

        async def cache_metadata(
            session: object,
            tmdb_id: int,
            directors: list[int],
            top_cast: list[int],
            keywords: list[int],
        ) -> SimpleNamespace:
            return SimpleNamespace(
                directors=f"[{tmdb_id}]",
                top_cast="[]",
                keywords="[]",
            )

        cached_tmdb_id = TOP_METADATA_CANDIDATES + 5

        async def get_cached_metadata(
            session: object,
            tmdb_id: int,
        ) -> SimpleNamespace | None:
            if tmdb_id != cached_tmdb_id:
                return None
            return SimpleNamespace(
                directors=f"[{tmdb_id}]",
                top_cast="[]",
                keywords="[]",
            )

        with (
            patch(
                "app.services.recommender.crud.get_movie_metadata",
                new=AsyncMock(side_effect=get_cached_metadata),
            ),
            patch(
                "app.services.recommender.crud.cache_movie_metadata",
                new=AsyncMock(side_effect=cache_metadata),
            ),
        ):
            ranked = await _score_and_rank_candidates(
                session=object(),
                tmdb_client=client,
                candidates=candidates,
                genre_preferences={"драма": 5},
                taste_profile=profile,
            )

        expected_enriched_ids = set(
            range(6, TOP_METADATA_CANDIDATES + 6)
        )
        self.assertEqual(
            set(client.requested_tmdb_ids),
            expected_enriched_ids - {cached_tmdb_id},
        )
        self.assertEqual(
            len(client.requested_tmdb_ids),
            TOP_METADATA_CANDIDATES - 1,
        )
        self.assertLessEqual(client.max_active_requests, 6)
        self.assertGreater(client.max_active_requests, 1)
        self.assertEqual(
            {
                int(movie["tmdb_id"])
                for movie in ranked[:TOP_METADATA_CANDIDATES]
            },
            expected_enriched_ids,
        )
        self.assertTrue(
            all(
                movie["score_components"]["person"] == 0.0
                and movie["score_components"]["keyword"] == 0.0
                for movie in ranked[TOP_METADATA_CANDIDATES:]
            )
        )


class _FakeMetadataClient:
    def __init__(self) -> None:
        self.requested_tmdb_ids: list[int] = []
        self.active_requests = 0
        self.max_active_requests = 0

    async def get_movie_metadata(
        self,
        tmdb_id: int,
        semaphore: asyncio.Semaphore | None = None,
    ) -> dict[str, list[int]]:
        self.requested_tmdb_ids.append(tmdb_id)
        await asyncio.gather(
            self._fetch_metadata_part(semaphore),
            self._fetch_metadata_part(semaphore),
        )
        return {
            "directors": [tmdb_id],
            "top_cast": [],
            "keywords": [],
        }

    async def _fetch_metadata_part(
        self,
        semaphore: asyncio.Semaphore | None,
    ) -> None:
        if semaphore is None:
            await self._track_metadata_request()
            return
        async with semaphore:
            await self._track_metadata_request()

    async def _track_metadata_request(self) -> None:
        self.active_requests += 1
        self.max_active_requests = max(
            self.max_active_requests,
            self.active_requests,
        )
        try:
            await asyncio.sleep(0.01)
        finally:
            self.active_requests -= 1


if __name__ == "__main__":
    unittest.main()
