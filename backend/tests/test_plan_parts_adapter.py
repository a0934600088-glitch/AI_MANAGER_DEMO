import unittest
from unittest.mock import patch

from app.providers import plan_parts


class FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self.payload = payload

    def json(self):
        return self.payload


class FakeClient:
    def __init__(self, calls, response):
        self.calls = calls
        self.response = response

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def get(self, url, params=None, headers=None):
        self.calls.append((url, params or {}, headers or {}))
        return self.response


class PlanPartsAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_oem_diagram_lookup_uses_bearer_auth_and_vehicle_filter(self):
        calls = []
        response = FakeResponse(200, {"images": [{"url": "https://example.test/diagram.png"}]})
        adapter = plan_parts.PlanPartsAdapter("test-key")
        with patch.object(plan_parts.httpx, "AsyncClient",
                          side_effect=lambda **kwargs: FakeClient(calls, response)):
            result = await adapter.part_images("5Q0698151", "VW", 827)
        self.assertIn("images", result)
        self.assertTrue(calls[0][0].endswith("/api/v1/vag/part/5Q0698151/images"))
        self.assertEqual(calls[0][1], {"catalog": "VW", "epis_typ": 827})
        self.assertEqual(calls[0][2]["Authorization"], "Bearer test-key")

    async def test_oem_search_is_explicitly_type_filtered(self):
        calls = []
        response = FakeResponse(200, {"results": []})
        adapter = plan_parts.PlanPartsAdapter("test-key")
        with patch.object(plan_parts.httpx, "AsyncClient",
                          side_effect=lambda **kwargs: FakeClient(calls, response)):
            await adapter.search_oem("03L115562", "en")
        self.assertEqual(calls[0][1]["type"], "OEM")
        self.assertEqual(calls[0][1]["q"], "03L115562")

    async def test_insufficient_tokens_is_reported_without_retry(self):
        calls = []
        response = FakeResponse(402, {})
        adapter = plan_parts.PlanPartsAdapter("test-key")
        with patch.object(plan_parts.httpx, "AsyncClient",
                          side_effect=lambda **kwargs: FakeClient(calls, response)):
            with self.assertRaises(plan_parts.PlanPartsError) as caught:
                await adapter.part_images("03L115562")
        self.assertEqual(caught.exception.code, "insufficient_tokens")
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
