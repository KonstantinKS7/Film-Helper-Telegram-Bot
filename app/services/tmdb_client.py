import logging
from typing import Any

import httpx

from app.config import get_settings
from app.constants import GENRE_ID_BY_NAME


logger = logging.getLogger(__name__)


class TmdbClient:
    def __init__(self, api_key: str | None = None) -> None:
        settings = get_settings()
        self.api_key = api_key or settings.tmdb_api_key
        self.base_url = settings.tmdb_api_base_url
        self.image_base_url = settings.tmdb_image_base_url

    async def search_movie(self, query: str) -> list[dict[str, Any]]:
        payload = await self._get(
            "/search/movie",
            params={
                "query": query,
                "language": "ru-RU",
                "include_adult": "false",
            },
        )
        return [
            self._movie_from_search_item(item)
            for item in payload.get("results", [])[:5]
            if item.get("id") is not None
        ]

    async def search_movies(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        return (await self.search_movie(query))[:limit]

    async def get_movie_details(self, tmdb_id: int) -> dict[str, Any]:
        movie_payload = await self._get(
            f"/movie/{tmdb_id}",
            params={"language": "ru-RU"},
        )
        if not movie_payload:
            return {}

        keywords_payload = await self._get(f"/movie/{tmdb_id}/keywords")
        keyword_items = keywords_payload.get("keywords") or keywords_payload.get("results") or []

        return {
            "tmdb_id": movie_payload["id"],
            "title": movie_payload.get("title") or movie_payload.get("original_title") or "Без названия",
            "year": _extract_year(movie_payload.get("release_date")),
            "genres": [item["name"] for item in movie_payload.get("genres", []) if item.get("name")],
            "genre_ids": [item["id"] for item in movie_payload.get("genres", []) if item.get("id")],
            "keywords": [item["name"] for item in keyword_items if item.get("name")],
            "overview": movie_payload.get("overview") or "",
            "poster_url": self._poster_url(movie_payload.get("poster_path")),
            "popularity": float(movie_payload.get("popularity") or 0),
            "vote_average": float(movie_payload.get("vote_average") or 0),
        }

    async def discover_by_genres(
        self,
        genre_ids: list[int],
        min_rating: float = 6.5,
        year_from: int | None = None,
        year_to: int | None = None,
        pages: int = 3,
    ) -> list[dict[str, Any]]:
        if not genre_ids:
            return []

        params: dict[str, Any] = {
            "language": "ru-RU",
            "include_adult": "false",
            "sort_by": "popularity.desc",
            "vote_average.gte": min_rating,
            "vote_count.gte": 100,
            "with_genres": "|".join(str(genre_id) for genre_id in genre_ids),
        }
        if year_from is not None:
            params["primary_release_date.gte"] = f"{year_from}-01-01"
        if year_to is not None:
            params["primary_release_date.lte"] = f"{year_to}-12-31"

        movies: list[dict[str, Any]] = []
        for page in range(1, max(1, pages) + 1):
            payload = await self._get("/discover/movie", params={**params, "page": page})
            movies.extend(
                self._movie_from_discover_item(item)
                for item in payload.get("results", [])
                if item.get("id") is not None
            )
        return sorted(
            movies,
            key=lambda item: (item.get("vote_average", 0), item.get("popularity", 0)),
            reverse=True,
        )

    async def get_similar_movies(
        self,
        tmdb_id: int,
        year_from: int | None = None,
        year_to: int | None = None,
    ) -> list[dict[str, Any]]:
        payload = await self._get(
            f"/movie/{tmdb_id}/recommendations",
            params={"language": "ru-RU"},
        )
        results = payload.get("results", [])

        if not results:
            payload = await self._get(
                f"/movie/{tmdb_id}/similar",
                params={"language": "ru-RU"},
            )
            results = payload.get("results", [])

        movies = [
            self._movie_from_discover_item(item)
            for item in results
            if item.get("id") is not None
        ]
        return [
            movie
            for movie in movies
            if _year_in_range(movie.get("year"), year_from=year_from, year_to=year_to)
        ]

    def get_genre_list(self) -> dict[str, int]:
        return dict(GENRE_ID_BY_NAME)

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        request_params = {"api_key": self.api_key}
        if params:
            request_params.update(params)

        try:
            async with httpx.AsyncClient(base_url=self.base_url, timeout=15) as client:
                response = await client.get(path, params=request_params)
        except httpx.TimeoutException:
            logger.warning("TMDB request timed out: %s", path)
            return {}
        except httpx.HTTPError:
            logger.exception("TMDB request failed: %s", path)
            return {}

        if response.status_code == 404:
            logger.warning("TMDB resource not found: %s", path)
            return {}
        if response.status_code == 429:
            logger.warning("TMDB rate limit reached: %s", path)
            return {}
        if response.is_error:
            logger.warning(
                "TMDB returned error %s for %s: %s",
                response.status_code,
                path,
                response.text[:300],
            )
            return {}

        try:
            return response.json()
        except ValueError:
            logger.exception("TMDB returned invalid JSON for %s", path)
            return {}

    def _movie_from_search_item(self, item: dict[str, Any]) -> dict[str, Any]:
        return {
            "tmdb_id": item["id"],
            "title": item.get("title") or item.get("original_title") or "Без названия",
            "year": _extract_year(item.get("release_date")),
            "poster_url": self._poster_url(item.get("poster_path")),
            "overview": item.get("overview") or "",
        }

    def _movie_from_discover_item(self, item: dict[str, Any]) -> dict[str, Any]:
        movie = self._movie_from_search_item(item)
        movie.update(
            {
                "genre_ids": item.get("genre_ids", []),
                "popularity": float(item.get("popularity") or 0),
                "vote_average": float(item.get("vote_average") or 0),
            },
        )
        return movie

    def _poster_url(self, path: str | None) -> str | None:
        if not path:
            return None
        return f"{self.image_base_url}{path}"


def _extract_year(release_date: str | None) -> int | None:
    if not release_date:
        return None
    try:
        return int(release_date[:4])
    except ValueError:
        return None


def _year_in_range(
    year: int | None,
    year_from: int | None,
    year_to: int | None,
) -> bool:
    if year is None:
        return True
    if year_from is not None and year < year_from:
        return False
    if year_to is not None and year > year_to:
        return False
    return True
