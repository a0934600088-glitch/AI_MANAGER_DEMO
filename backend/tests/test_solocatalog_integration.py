import asyncio
import unittest
from unittest.mock import patch

from starlette.requests import Request

from app import main


def _request():
    return Request({
        "type": "http", "method": "POST", "scheme": "https", "path": "/",
        "raw_path": b"/", "query_string": b"", "headers": [],
        "server": ("localhost", 443), "client": ("127.0.0.1", 1234), "root_path": "",
    })


class _FakeSoloCatalog:
    async def decode(self, vin, lang):
        return {
            "vin": vin, "manufacturer": "Toyota", "model": "Camry",
            "catalogueRegion": "US", "catalogueGroupCode": "283410",
            "productionDate": "2013-02", "engine": "2ARFE",
        }

    async def lookup(self, vin, mode, query=None, diagram_id=None, lang="en"):
        return {"diagrams": [{
            "figureNumber": "123", "title": "Front brakes",
            "imageUrl": "https://solocatalog.com/api/v1/catalogue/epc/US/283410/figures/123",
        }]}


class SoloCatalogIntegrationTests(unittest.TestCase):
    def test_vin_decode_uses_solo_catalog_when_internal_catalogue_misses(self):
        with patch("app.main.SOLOCATALOG_ADAPTER", _FakeSoloCatalog()), \
             patch("app.main.oem_client.identify_vehicle", return_value=None), \
             patch("app.main.TRADESOFT_ADAPTER", None):
            result = asyncio.run(main.decode_vehicle(
                main.DecodeRequest(vin="JTNBF4FK0D3000000"), _request()
            ))
        self.assertEqual(result["source"], "solocatalog")
        self.assertTrue(result["is_oem_catalog_verified"])
        self.assertEqual(result["vehicle"]["catalogueGroupCode"], "283410")
        self.assertEqual(result["vehicle"]["brand"], "Toyota")

    def test_diagram_lookup_returns_frontend_schema_contract(self):
        with patch("app.main.SOLOCATALOG_ADAPTER", _FakeSoloCatalog()), \
             patch("app.main.oem_client.lookup", return_value=None), \
             patch("app.main.TRADESOFT_ADAPTER", None):
            result = asyncio.run(main.catalogue_lookup(
                main.LookupRequest(vin="JTNBF4FK0D3000000", mode="diagrams"), _request()
            ))
        self.assertEqual(result["source"], "solocatalog")
        schemas = result["result"]["schemas"]["list"]
        self.assertEqual(schemas[0]["groupId"], "123")
        self.assertEqual(schemas[0]["name"], "Front brakes")
        self.assertTrue(schemas[0]["img"].startswith("/api/catalog/v1/solocatalog/image?path="))
