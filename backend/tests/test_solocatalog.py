import os
import unittest
from unittest.mock import AsyncMock, patch

from app.providers.solocatalog import SoloCatalogAdapter, SoloCatalogError


VIN = "WVWZZZAUZJP594600"


class SoloCatalogAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_decode_requires_exact_vin_and_catalogue_identity(self):
        adapter = SoloCatalogAdapter("test-secret")
        with patch.object(adapter, "_request", new=AsyncMock(return_value=({
            "vin": VIN, "manufacturer": "Volkswagen", "model": "Golf",
            "catalogueRegion": "EU", "catalogueGroupCode": "123456",
            "productionDate": "2018-03", "engine": "DDYA",
            "figuresUrl": "/api/v1/catalogue/epc/EU/123456/figures?vin=" + VIN,
        }, {"x-search-remaining": "99", "x-search-charged": "1"}))) as request:
            result = await adapter.decode(VIN, "en")
        request.assert_awaited_once()
        self.assertEqual(request.await_args.args[1], "/vin/decode")
        self.assertEqual(request.await_args.kwargs["payload"]["vin"], VIN)
        self.assertEqual(result["catalogueGroupCode"], "123456")
        self.assertEqual(result["_provider"], "solocatalog")
        self.assertEqual(result["_quota"]["remaining"], "99")

    async def test_decode_rejects_response_for_another_vin(self):
        adapter = SoloCatalogAdapter("test-secret")
        with patch.object(adapter, "_request", new=AsyncMock(return_value=({
            "vin": "JTNBF4FK0D3000000", "manufacturer": "Toyota", "model": "Camry",
            "catalogueRegion": "US", "catalogueGroupCode": "283410",
        }, {}))):
            with self.assertRaises(SoloCatalogError) as caught:
                await adapter.decode(VIN)
        self.assertEqual(caught.exception.code, "vin_mismatch")

    async def test_diagrams_use_the_exact_vin_scoped_figures_url(self):
        adapter = SoloCatalogAdapter("test-secret")
        request = AsyncMock(side_effect=[
            ({
                "vin": VIN, "manufacturer": "Volkswagen", "model": "Golf",
                "catalogueRegion": "EU", "catalogueGroupCode": "123456",
                "figuresUrl": "/api/v1/catalogue/epc/EU/123456/figures?vin=" + VIN,
            }, {}),
            ({"figures": [{"figureNumber": "42", "title": "Front brakes"}]}, {}),
        ])
        with patch.object(adapter, "_request", new=request):
            result = await adapter.lookup(VIN, "diagrams")
        self.assertEqual(request.await_count, 2)
        self.assertEqual(request.await_args_list[1].args[:2], ("GET", "/catalogue/epc/EU/123456/figures"))
        self.assertEqual(request.await_args_list[1].kwargs["params"]["vin"], VIN)
        self.assertEqual(result["figures"][0]["figureNumber"], "42")

    async def test_selected_figure_is_opened_by_its_catalogue_figure_url(self):
        adapter = SoloCatalogAdapter("test-secret")
        request = AsyncMock(side_effect=[
            ({
                "vin": VIN, "manufacturer": "Volkswagen", "model": "Golf",
                "catalogueRegion": "EU", "catalogueGroupCode": "123456",
                "figuresUrl": "/api/v1/catalogue/epc/EU/123456/figures?vin=" + VIN,
            }, {}),
            ({"figures": [{
                "figureNumber": "42",
                "figureUrl": "/api/v1/catalogue/epc/EU/123456/figures/42?vin=" + VIN,
            }]}, {}),
            ({"imageUrl": "/api/v1/catalogue/epc/EU/123456/figures/42/image?vin=" + VIN,
              "parts": [{"partNumber": "5Q0698151", "callout": "1"}]}, {}),
        ])
        with patch.object(adapter, "_request", new=request):
            result = await adapter.lookup(VIN, "parts", diagram_id="42")
        self.assertEqual(request.await_count, 3)
        self.assertEqual(request.await_args_list[2].args[:2], ("GET", "/catalogue/epc/EU/123456/figures/42"))
        self.assertEqual(request.await_args_list[2].kwargs["params"]["vin"], VIN)
        self.assertEqual(result["parts"][0]["partNumber"], "5Q0698151")

    async def test_unknown_figure_is_not_replaced_with_model_level_lookup(self):
        adapter = SoloCatalogAdapter("test-secret")
        request = AsyncMock(side_effect=[
            ({
                "vin": VIN, "manufacturer": "Volkswagen", "model": "Golf",
                "catalogueRegion": "EU", "catalogueGroupCode": "123456",
                "figuresUrl": "/api/v1/catalogue/epc/EU/123456/figures?vin=" + VIN,
            }, {}),
            ({"figures": [{"figureNumber": "99"}]}, {}),
        ])
        with patch.object(adapter, "_request", new=request):
            with self.assertRaises(SoloCatalogError) as caught:
                await adapter.lookup(VIN, "parts", diagram_id="42")
        self.assertEqual(caught.exception.code, "not_found")
        self.assertEqual(request.await_count, 2)

    async def test_provider_requires_explicit_enable_flag_and_key(self):
        with patch.dict(os.environ, {"SOLOCATALOG_API_KEY": "test-secret"}, clear=True):
            self.assertIsNone(SoloCatalogAdapter.from_environment())
        with patch.dict(os.environ, {
            "SOLOCATALOG_ENABLED": "true", "SOLOCATALOG_API_KEY": "test-secret"
        }, clear=True):
            self.assertIsNotNone(SoloCatalogAdapter.from_environment())

    async def test_quota_exhaustion_is_explicit(self):
        adapter = SoloCatalogAdapter("test-secret")
        with patch("app.providers.solocatalog.httpx.AsyncClient") as client_cls:
            response = client_cls.return_value.__aenter__.return_value.request
            response.return_value.status_code = 402
            response.return_value.json.return_value = {"detail": "quota"}
            response.return_value.headers = {}
            with self.assertRaises(SoloCatalogError) as caught:
                await adapter._request("POST", "/lookup", payload={"vin": VIN})
        self.assertEqual(caught.exception.code, "quota_exhausted")
