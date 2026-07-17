import unittest

from app.services.recommender import (
    _collect_discover_candidates,
    _filter_candidates,
)
from app.services.tmdb_client import DiscoverPage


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
                "year": 1990,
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
                    "year": 1990,
                    "genre_ids": [18],
                    "vote_average": 7,
                    "vote_count": 1000,
                    "popularity": 10,
                }
            )
        return DiscoverPage(movies=movies, page=page, total_pages=10)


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
        self.assertTrue(all(movie["year"] == 1990 for movie in candidates))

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


if __name__ == "__main__":
    unittest.main()
