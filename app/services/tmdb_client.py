import asyncio
from dataclasses import dataclass
import logging
from typing import Any

import httpx

from app.config import get_settings
from app.constants import GENRE_ID_BY_NAME
from app.recommender_settings import (
    DISCOVER_MIN_RATING,
    DISCOVER_MIN_VOTE_COUNT,
    METADATA_TOP_CAST_LIMIT,
    TMDB_REQUEST_TIMEOUT_SECONDS,
    TMDB_SEARCH_RESULT_LIMIT,
)


logger = logging.getLogger(__name__)


class TmdbUnavailableError(RuntimeError):
    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class DiscoverPage:
    movies: list[dict[str, Any]]
    page: int
    total_pages: int


class TmdbClient:
    def __init__(self, api_key: str | None = None) -> None:
        settings = get_settings()
        self.api_key = api_key or settings.tmdb_api_key
        self.base_url = settings.tmdb_api_base_url
        self.image_base_url = settings.tmdb_image_base_url
        self.proxy_url = settings.tmdb_proxy_url

    async def search_movie(self, query: str) -> list[dict[str, Any]]:
        payload = await self._get(
            "/search/movie",
            params={
                "query": query,
                "language": "ru-RU",
            },
        )
        return [
            self._movie_from_search_item(item)
            for item in payload.get("results", [])[:TMDB_SEARCH_RESULT_LIMIT]
            if item.get("id") is not None
        ]

    async def search_movies(
        self,
        query: str,
        limit: int = TMDB_SEARCH_RESULT_LIMIT,
    ) -> list[dict[str, Any]]:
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
            "title": movie_payload.get("title")
            or movie_payload.get("original_title")
            or "Без названия",
            "year": _extract_year(movie_payload.get("release_date")),
            "genres": [
                item["name"]
                for item in movie_payload.get("genres", [])
                if item.get("name")
            ],
            "genre_ids": [
                item["id"]
                for item in movie_payload.get("genres", [])
                if item.get("id")
            ],
            "keywords": [item["name"] for item in keyword_items if item.get("name")],
            "overview": movie_payload.get("overview") or "",
            "poster_url": self._poster_url(movie_payload.get("poster_path")),
            "popularity": float(movie_payload.get("popularity") or 0),
            "vote_average": float(movie_payload.get("vote_average") or 0),
            "vote_count": int(movie_payload.get("vote_count") or 0),
        }

    async def discover_by_genres(
        self,
        genre_ids: list[int],
        year_from: int | None = None,
        year_to: int | None = None,
        page: int = 1,
    ) -> DiscoverPage:
        if not genre_ids:
            return DiscoverPage(movies=[], page=page, total_pages=0)

        params: dict[str, Any] = {
            "language": "ru-RU",
            "sort_by": "popularity.desc",
            "vote_average.gte": DISCOVER_MIN_RATING,
            "vote_count.gte": DISCOVER_MIN_VOTE_COUNT,
            "with_genres": "|".join(str(genre_id) for genre_id in genre_ids),
            "page": page,
        }
        if year_from is not None:
            params["primary_release_date.gte"] = f"{year_from}-01-01"
        if year_to is not None:
            params["primary_release_date.lte"] = f"{year_to}-12-31"

        payload = await self._get("/discover/movie", params=params)
        movies = [
            self._movie_from_discover_item(item)
            for item in payload.get("results", [])
            if item.get("id") is not None
        ]
        return DiscoverPage(
            movies=movies,
            page=int(payload.get("page") or page),
            total_pages=int(payload.get("total_pages") or page),
        )

    async def get_movie_metadata(
        self,
        tmdb_id: int,
        semaphore: asyncio.Semaphore | None = None,
    ) -> dict[str, list[int]]:
        credits_payload, keywords_payload = await asyncio.gather(
            self._get_with_semaphore(
                f"/movie/{tmdb_id}/credits",
                semaphore,
            ),
            self._get_with_semaphore(
                f"/movie/{tmdb_id}/keywords",
                semaphore,
            ),
        )
        directors = [
            int(person["id"])
            for person in credits_payload.get("crew", [])
            if person.get("id") is not None and person.get("job") == "Director"
        ]
        top_cast = [
            int(person["id"])
            for person in credits_payload.get("cast", [])[:METADATA_TOP_CAST_LIMIT]
            if person.get("id") is not None
        ]
        keyword_items = (
            keywords_payload.get("keywords")
            or keywords_payload.get("results")
            or []
        )
        keywords = [
            int(keyword["id"])
            for keyword in keyword_items
            if keyword.get("id") is not None
        ]
        return {
            "directors": list(dict.fromkeys(directors)),
            "top_cast": list(dict.fromkeys(top_cast)),
            "keywords": list(dict.fromkeys(keywords)),
        }

    async def _get_with_semaphore(
        self,
        path: str,
        semaphore: asyncio.Semaphore | None,
    ) -> dict[str, Any]:
        if semaphore is None:
            return await self._get(path)
        async with semaphore:
            return await self._get(path)

    async def get_similar_movies(self, tmdb_id: int) -> list[dict[str, Any]]:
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

        return [
            self._movie_from_discover_item(item)
            for item in results
            if item.get("id") is not None
        ]

    def get_genre_list(self) -> dict[str, int]:
        return dict(GENRE_ID_BY_NAME)

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        request_params: dict[str, Any] = {
            "api_key": self.api_key,
            "include_adult": "false",
        }
        if params:
            request_params.update(params)
        request_params["include_adult"] = "false"

        client_options: dict[str, Any] = {
            "base_url": self.base_url,
            "timeout": TMDB_REQUEST_TIMEOUT_SECONDS,
        }
        if self.proxy_url:
            client_options["proxy"] = self.proxy_url

        try:
            async with httpx.AsyncClient(**client_options) as client:
                response = await client.get(path, params=request_params)
        except httpx.TimeoutException as error:
            logger.warning("TMDB request timed out: %s", path)
            raise TmdbUnavailableError("TMDB request timed out") from error
        except httpx.RequestError as error:
            logger.warning("TMDB request failed: %s", path, exc_info=True)
            raise TmdbUnavailableError("TMDB request failed") from error

        if response.status_code == 404:
            logger.warning("TMDB resource not found: %s", path)
            return {}
        if response.status_code == 429:
            logger.warning("TMDB rate limit reached: %s", path)
            raise TmdbUnavailableError(
                "TMDB rate limit reached",
                status_code=response.status_code,
            )
        if response.status_code >= 500:
            logger.warning(
                "TMDB server error %s for %s",
                response.status_code,
                path,
            )
            raise TmdbUnavailableError(
                "TMDB server error",
                status_code=response.status_code,
            )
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
        except ValueError as error:
            logger.warning("TMDB returned invalid JSON for %s", path, exc_info=True)
            raise TmdbUnavailableError("TMDB returned invalid JSON") from error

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
                "vote_count": int(item.get("vote_count") or 0),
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
