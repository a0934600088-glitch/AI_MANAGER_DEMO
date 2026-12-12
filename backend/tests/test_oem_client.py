import asyncio
import unittest
from unittest.mock import patch

from app import oem_client


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class FakeAsyncClient:
    def __init__(self, response):
        self.response = response
        self.request = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def post(self, url, json, headers):
        self.request = {"url": url, "json": json, "headers": headers}
        return self.response


class OemClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_client_is_disabled_without_service_configuration(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertIsNone(await oem_client.identify_vehicle("VWVZZZAUZJP594600"))

    async def test_client_calls_versioned_catalogue_with_private_key(self):
        fake = FakeAsyncClient(FakeResponse({
            "status": "matched",
            "vehicle": {"manufacturer": "Volkswagen", "model": "Golf"},
        }))
        with patch.dict("os.environ", {
            "OEM_CATALOG_API_URL": "https://catalog.internal",
            "OEM_SERVICE_API_KEY": "k" * 48,
        }, clear=True):
            with patch("app.oem_client.httpx.AsyncClient", return_value=fake):
                result = await oem_client.identify_vehicle("VWVZZZAUZJP594600")
        self.assertEqual(result["model"], "Golf")
        self.assertEqual(fake.request["url"], "https://catalog.internal/api/oem/v1/vehicles/identify")
        self.assertEqual(fake.request["headers"]["X-OEM-Service-Key"], "k" * 48)

    async def test_client_returns_none_for_catalogue_not_found(self):
        fake = FakeAsyncClient(FakeResponse({"status": "not_found", "vehicle": None}))
        with patch.dict("os.environ", {
            "OEM_CATALOG_API_URL": "https://catalog.internal",
            "OEM_SERVICE_API_KEY": "k" * 48,
        }, clear=True):
            with patch("app.oem_client.httpx.AsyncClient", return_value=fake):
                result = await oem_client.identify_vehicle("VWVZZZAUZJP594600")
        self.assertIsNone(result)


if __name__ == "__main__":
    unittest.main()
