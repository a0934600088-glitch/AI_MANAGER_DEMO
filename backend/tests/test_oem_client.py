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
    responses = {}
    requests = []

    def __init__(self, timeout=None):
        self.timeout = timeout

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def request(self, method, url, json=None, headers=None):
        self.requests.append({
            "method": method, "url": url, "json": json, "headers": headers
        })
        key = (method, url)
        payload = self.responses.get(key)
        if payload is None:
            raise AssertionError(f"Unexpected catalogue request: {key}")
        return FakeResponse(payload)


class OemClientTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        FakeAsyncClient.responses = {}
        FakeAsyncClient.requests = []

    def _configure(self):
        return patch.dict("os.environ", {
            "OEM_CATALOG_API_URL": "https://catalog.internal",
            "OEM_SERVICE_API_KEY": "k" * 48,
        }, clear=True)

    def _response(self, method, path, payload):
        FakeAsyncClient.responses[(method, "https://catalog.internal/api/oem/v1" + path)] = payload

    async def test_client_is_disabled_without_service_configuration(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertIsNone(await oem_client.identify_vehicle("VWVZZZAUZJP594600"))

    async def test_client_calls_versioned_catalogue_with_private_key(self):
        self._response("POST", "/vehicles/identify", {
            "status": "matched",
            "vehicle": {"manufacturer": "Volkswagen", "model": "Golf"},
        })
        with self._configure():
            with patch("app.oem_client.httpx.AsyncClient", FakeAsyncClient):
                result = await oem_client.identify_vehicle("VWVZZZAUZJP594600")
        self.assertEqual(result["model"], "Golf")
        self.assertEqual(FakeAsyncClient.requests[0]["url"],
                         "https://catalog.internal/api/oem/v1/vehicles/identify")
        self.assertEqual(FakeAsyncClient.requests[0]["headers"]["X-OEM-Service-Key"], "k" * 48)

    async def test_client_returns_none_for_catalogue_not_found(self):
        self._response("POST", "/vehicles/identify", {"status": "not_found", "vehicle": None})
        with self._configure():
            with patch("app.oem_client.httpx.AsyncClient", FakeAsyncClient):
                result = await oem_client.identify_vehicle("VWVZZZAUZJP594600")
        self.assertIsNone(result)

    async def test_group_lookup_uses_verified_internal_diagram_nodes(self):
        self._response("POST", "/vehicles/identify", {
            "status": "matched", "vehicle": {"manufacturer": "Volkswagen", "model": "Golf"}
        })
        self._response("POST", "/vehicles/diagrams", {
            "status": "matched", "groups": [
                {"node_code": "43-10", "diagrams": [{"id": 21, "node_code": "43-10"}]},
                {"node_code": "43-20", "diagrams": [{"id": 22, "node_code": "43-20"}]},
            ]
        })
        with self._configure():
            with patch("app.oem_client.httpx.AsyncClient", FakeAsyncClient):
                result = await oem_client.lookup("VWVZZZAUZJP594600", "groups")
        self.assertEqual(result["catalogId"], "intelligent_catalogue")
        self.assertEqual([x["groupId"] for x in result["groups"]["items"]], ["43-10", "43-20"])

    async def test_parts_lookup_returns_verified_oem_callouts_and_scaled_coordinates(self):
        self._response("POST", "/vehicles/identify", {
            "status": "matched", "vehicle": {"manufacturer": "Volkswagen", "model": "Golf"}
        })
        self._response("POST", "/vehicles/diagrams", {
            "status": "matched", "groups": [
                {"node_code": "43-10", "diagrams": [{
                    "id": 21, "node_code": "43-10", "title": "Front brake"
                }]}
            ]
        })
        self._response("GET", "/diagrams/21/download-url", {
            "url": "https://private-bucket.example/diagram.webp?signature=abc"
        })
        self._response("GET", "/diagrams/21/positions", {
            "status": "matched", "positions": [{
                "callout": "1", "oem_number": "5Q0615301",
                "part_description": "Brake disc", "x_percent": 42.5, "y_percent": 18.0
            }]
        })
        with self._configure():
            with patch("app.oem_client.httpx.AsyncClient", FakeAsyncClient):
                result = await oem_client.lookup(
                    "VWVZZZAUZJP594600", "parts", group_id="43-10"
                )
        part = result["parts"]["partGroups"][0]["parts"][0]
        self.assertEqual(part["oeNumber"], "5Q0615301")
        self.assertEqual(part["callout"], "1")
        self.assertEqual(result["parts"]["positions"][0], {
            "number": "1", "x": 0.425, "y": 0.18
        })


if __name__ == "__main__":
    unittest.main()
