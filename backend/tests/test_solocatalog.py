import unittest
from unittest.mock import AsyncMock, patch

from app.providers.solocatalog import SoloCatalogAdapter, SoloCatalogError


class SoloCatalogAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_decode_uses_server_side_bearer_api_and_returns_catalog_identity(self):
        adapter = SoloCatalogAdapter("test-secret")
        with patch.object(adapter, "_request", new=AsyncMock(return_value=({
            "vin": "JTNBF4FK0D3000000",
            "manufacturer": "Toyota",
            "model": "Camry",
            "catalogueRegion": "US",
            "catalogueGroupCode": "283410",
            "productionDate": "2013-02",
            "engine": "2ARFE",
        }, {"x-search-remaining": "99", "x-search-charged": "1"}))) as request:
            result = await adapter.decode("JTNBF4FK0D3000000", "en")
        request.assert_awaited_once()
        self.assertEqual(result["catalogueGroupCode"], "283410")
        self.assertEqual(result["_provider"], "solocatalog")
        self.assertEqual(result["_quota"]["remaining"], "99")

    async def test_lookup_maps_groups_to_documented_diagrams_mode(self):
        adapter = SoloCatalogAdapter("test-secret")
        with patch.object(adapter, "_request", new=AsyncMock(return_value=(
            {"diagrams": [{"figureNumber": "123", "title": "Front axle"}]},
            {"x-search-remaining": "98"},
        ))) as request:
            result = await adapter.lookup("JTNBF4FK0D3000000", "groups")
        args = request.await_args
        self.assertEqual(args.args[1], "/lookup")
        self.assertEqual(args.kwargs["payload"]["mode"], "diagrams")
        self.assertEqual(result["diagrams"][0]["figureNumber"], "123")

    async def test_quota_exhaustion_is_explicit(self):
        adapter = SoloCatalogAdapter("test-secret")
        with patch("app.providers.solocatalog.httpx.AsyncClient") as client_cls:
            response = client_cls.return_value.__aenter__.return_value.request
            response.return_value.status_code = 402
            response.return_value.json.return_value = {"detail": "quota"}
            response.return_value.headers = {}
            with self.assertRaises(SoloCatalogError) as caught:
                await adapter._request("POST", "/lookup", payload={"vin": "JTNBF4FK0D3000000"})
        self.assertEqual(caught.exception.code, "quota_exhausted")
