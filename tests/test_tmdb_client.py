import unittest
from unittest.mock import patch

import httpx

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

    @staticmethod
    def _client_without_environment() -> TmdbClient:
        client = object.__new__(TmdbClient)
        client.api_key = "test-key"
        client.base_url = "https://example.invalid"
        client.image_base_url = "https://images.example.invalid"
        return client


if __name__ == "__main__":
    unittest.main()
