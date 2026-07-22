import asyncio
from collections import defaultdict
import unittest

from app.services.recommender import (
    _candidate_pool_by_similar_movies,
    _collect_discover_candidates,
    _filter_candidates,
)
from app.services.tmdb_client import (
    DiscoverPage,
    TmdbUnavailableError,
)


class FakeDiscoverClient:
    def __init__(self) -> None:
        self.calls: list[tuple[tuple[int, ...], int | None, int | None, int]] = []

    async def discover_by_genres(
        self,
        genre_ids: list[int],
        year_from: int | None = None,
        year_to: int | None = None,
        page: int = 1,
    ) -> DiscoverPage:
        self.calls.append((tuple(genre_ids), year_from, year_to, page))
        first_tmdb_id = (page - 1) * 20
        movies = [
            {
                "tmdb_id": first_tmdb_id + offset,
                "year": year_from or 1990,
                "genre_ids": [18],
                "vote_average": 7,
                "vote_count": 1000,
                "popularity": 10,
            }
            for offset in range(1, 21)
        ]
        if page > 1:
            movies.append(
                {
                    "tmdb_id": 1,
                    "year": year_from or 1990,
                    "genre_ids": [18],
                    "vote_average": 7,
                    "vote_count": 1000,
                    "popularity": 10,
                }
            )
        return DiscoverPage(movies=movies, page=page, total_pages=10)


class FakeSimilarityClient:
    def __init__(self, failing_seed_ids: set[int]) -> None:
        self.failing_seed_ids = failing_seed_ids
        self.calls: defaultdict[int, int] = defaultdict(int)
        self.active_requests = 0
        self.max_active_requests = 0

    async def get_similar_movies(
        self,
        source_tmdb_id: int,
    ) -> list[dict[str, object]]:
        self.calls[source_tmdb_id] += 1
        self.active_requests += 1
        self.max_active_requests = max(
            self.max_active_requests,
            self.active_requests,
        )
        try:
            await asyncio.sleep(0.01)
            if source_tmdb_id in self.failing_seed_ids:
                raise TmdbUnavailableError("seed unavailable")
            return [
                {
                    "tmdb_id": source_tmdb_id * 100 + offset,
                    "year": 2020,
                    "genre_ids": [18],
                    "vote_average": 7,
                    "vote_count": 1000,
                    "popularity": 10,
                }
                for offset in range(1, 6)
            ]
        finally:
            self.active_requests -= 1


class CandidateCollectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_discover_paginates_deduplicates_and_sends_year(self) -> None:
        client = FakeDiscoverClient()

        candidates = await _collect_discover_candidates(
            tmdb_client=client,
            genre_ids=[18],
            base_excluded_ids={2},
            shown_ids={3},
            excluded_genre_ids=set(),
            year_from=2020,
            year_to=2020,
            target_count=30,
        )

        self.assertEqual(len(client.calls), 2)
        self.assertTrue(
            all(
                year_from == 2020 and year_to == 2020
                for _, year_from, year_to, _ in client.calls
            )
        )
        candidate_ids = [int(movie["tmdb_id"]) for movie in candidates]
        self.assertEqual(len(candidate_ids), len(set(candidate_ids)))
        self.assertNotIn(2, candidate_ids)
        self.assertNotIn(3, candidate_ids)
        self.assertGreaterEqual(len(candidates), 30)
        self.assertTrue(all(movie["year"] == 2020 for movie in candidates))

    async def test_similarity_year_is_filtered_locally(self) -> None:
        candidates = _filter_candidates(
            candidates=[
                {"tmdb_id": 1, "year": 1990, "genre_ids": [18]},
                {"tmdb_id": 2, "year": 2020, "genre_ids": [18]},
            ],
            base_excluded_ids=set(),
            shown_ids=set(),
            excluded_genre_ids=set(),
            year_from=2020,
            year_to=2020,
            apply_year_filter=True,
        )

        self.assertEqual(
            [int(movie["tmdb_id"]) for movie in candidates],
            [2],
        )

    async def test_similarity_continues_after_one_seed_fails(self) -> None:
        client = FakeSimilarityClient(failing_seed_ids={8})

        candidates = await _candidate_pool_by_similar_movies(
            tmdb_client=client,
            liked_tmdb_ids=list(range(1, 9)),
            genre_preferences={"драма": 5},
            base_excluded_ids=set(),
            shown_ids=set(),
            excluded_genre_ids=set(),
            year_from=None,
            year_to=None,
        )

        self.assertEqual(len(candidates), 35)
        self.assertEqual(client.calls[8], 2)
        self.assertTrue(
            all(client.calls[seed_id] == 1 for seed_id in range(1, 8))
        )
        self.assertLessEqual(client.max_active_requests, 4)
        self.assertGreater(client.max_active_requests, 1)

    async def test_similarity_raises_only_when_all_seeds_fail(self) -> None:
        client = FakeSimilarityClient(failing_seed_ids={1, 2, 3})

        with self.assertRaises(TmdbUnavailableError):
            await _candidate_pool_by_similar_movies(
                tmdb_client=client,
                liked_tmdb_ids=[1, 2, 3],
                genre_preferences={"драма": 5},
                base_excluded_ids=set(),
                shown_ids=set(),
                excluded_genre_ids=set(),
                year_from=None,
                year_to=None,
            )

        self.assertEqual(dict(client.calls), {1: 2, 2: 2, 3: 2})


if __name__ == "__main__":
    unittest.main()
