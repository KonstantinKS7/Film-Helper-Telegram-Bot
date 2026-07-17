import asyncio
import unittest
from unittest.mock import patch

import httpx

from app.recommender_settings import TMDB_REQUEST_TIMEOUT_SECONDS
from app.services.tmdb_client import TmdbClient, TmdbUnavailableError


class FakeAsyncClient:
    def __init__(
        self,
        response: httpx.Response | None = None,
        error: Exception | None = None,
    ) -> None:
        self.response = response
        self.error = error
        self.request_params: dict[str, object] | None = None

    async def __aenter__(self) -> "FakeAsyncClient":
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def get(
        self,
        path: str,
        params: dict[str, object],
    ) -> httpx.Response:
        self.request_params = params
        if self.error is not None:
            raise self.error
        if self.response is None:
            raise AssertionError("Fake response is not configured")
        return self.response


class TmdbClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_every_request_forces_adult_filter_off(self) -> None:
        fake_http_client = FakeAsyncClient(
            response=httpx.Response(200, json={"results": []})
        )
        client = self._client_without_environment()

        with patch(
            "app.services.tmdb_client.httpx.AsyncClient",
            return_value=fake_http_client,
        ):
            await client._get(
                "/movie/1/recommendations",
                params={"include_adult": "true"},
            )

        self.assertIsNotNone(fake_http_client.request_params)
        self.assertEqual(
            fake_http_client.request_params["include_adult"],
            "false",
        )

    async def test_rate_limit_is_reported_as_unavailable(self) -> None:
        fake_http_client = FakeAsyncClient(response=httpx.Response(429))
        client = self._client_without_environment()

        with patch(
            "app.services.tmdb_client.httpx.AsyncClient",
            return_value=fake_http_client,
        ):
            with self.assertRaises(TmdbUnavailableError) as context:
                await client._get("/discover/movie")

        self.assertEqual(context.exception.status_code, 429)

    async def test_timeout_is_reported_as_unavailable(self) -> None:
        fake_http_client = FakeAsyncClient(
            error=httpx.TimeoutException("timeout")
        )
        client = self._client_without_environment()

        with patch(
            "app.services.tmdb_client.httpx.AsyncClient",
            return_value=fake_http_client,
        ):
            with self.assertRaises(TmdbUnavailableError):
                await client._get("/discover/movie")

    async def test_configured_proxy_is_passed_to_http_client(self) -> None:
        fake_http_client = FakeAsyncClient(
            response=httpx.Response(200, json={"results": []})
        )
        client = self._client_without_environment()
        client.proxy_url = "socks5://127.0.0.1:10808"

        with patch(
            "app.services.tmdb_client.httpx.AsyncClient",
            return_value=fake_http_client,
        ) as async_client_mock:
            await client._get("/discover/movie")

        async_client_mock.assert_called_once_with(
            base_url=client.base_url,
            timeout=TMDB_REQUEST_TIMEOUT_SECONDS,
            proxy="socks5://127.0.0.1:10808",
        )

    async def test_empty_proxy_is_not_passed_to_http_client(self) -> None:
        fake_http_client = FakeAsyncClient(
            response=httpx.Response(200, json={"results": []})
        )
        client = self._client_without_environment()

        with patch(
            "app.services.tmdb_client.httpx.AsyncClient",
            return_value=fake_http_client,
        ) as async_client_mock:
            await client._get("/discover/movie")

        async_client_mock.assert_called_once_with(
            base_url=client.base_url,
            timeout=TMDB_REQUEST_TIMEOUT_SECONDS,
        )

    async def test_credits_and_keywords_are_requested_in_parallel(self) -> None:
        client = self._client_without_environment()
        active_requests = 0
        max_active_requests = 0
        requested_paths: list[str] = []

        async def fake_get(
            path: str,
            params: dict[str, object] | None = None,
        ) -> dict[str, object]:
            nonlocal active_requests, max_active_requests
            requested_paths.append(path)
            active_requests += 1
            max_active_requests = max(max_active_requests, active_requests)
            try:
                await asyncio.sleep(0.01)
                if path.endswith("/credits"):
                    return {"crew": [], "cast": []}
                return {"keywords": []}
            finally:
                active_requests -= 1

        with patch.object(client, "_get", side_effect=fake_get):
            await client.get_movie_metadata(123)

        self.assertEqual(
            set(requested_paths),
            {"/movie/123/credits", "/movie/123/keywords"},
        )
        self.assertEqual(max_active_requests, 2)

    async def test_metadata_semaphore_limits_individual_requests(self) -> None:
        client = self._client_without_environment()
        active_requests = 0
        max_active_requests = 0

        async def fake_get(
            path: str,
            params: dict[str, object] | None = None,
        ) -> dict[str, object]:
            nonlocal active_requests, max_active_requests
            active_requests += 1
            max_active_requests = max(max_active_requests, active_requests)
            try:
                await asyncio.sleep(0.01)
                if path.endswith("/credits"):
                    return {"crew": [], "cast": []}
                return {"keywords": []}
            finally:
                active_requests -= 1

        semaphore = asyncio.Semaphore(3)
        with patch.object(client, "_get", side_effect=fake_get):
            await asyncio.gather(
                *(
                    client.get_movie_metadata(
                        tmdb_id,
                        semaphore=semaphore,
                    )
                    for tmdb_id in range(1, 5)
                )
            )

        self.assertEqual(max_active_requests, 3)

    @staticmethod
    def _client_without_environment() -> TmdbClient:
        client = object.__new__(TmdbClient)
        client.api_key = "test-key"
        client.base_url = "https://example.invalid"
        client.image_base_url = "https://images.example.invalid"
        client.proxy_url = None
        return client


if __name__ == "__main__":
    unittest.main()
