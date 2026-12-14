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
    def test_nested_figure_image_is_exposed_and_duplicate_oem_numbers_are_merged(self):
        record = {
            "figure": {
                "image": {"url": "/api/v1/catalogue/epc/EU/123456/figures/42/image?vin=WVWZZZAUZJP594600"},
                "parts": [
                    {"partNumber": "5Q0-698-151", "callout": "1", "x": 20, "y": 30, "description": "Brake pad set"},
                    {"partNumber": "5Q0698151", "callout": "2", "x": 40, "y": 50, "description": "Brake pad set"},
                    {"partNumber": "1K0615301", "callout": "3", "x": 60, "y": 70, "description": "Brake disc"},
                ],
            }
        }
        result = main._normalize_solocatalog_lookup(record, "parts")["parts"]
        parts = result["partGroups"][0]["parts"]
        self.assertEqual(len(parts), 2)
        self.assertEqual(parts[0]["oeNumber"], "5Q0-698-151")
        self.assertEqual(parts[0]["callouts"], ["1", "2"])
        self.assertEqual([item["number"] for item in result["positions"]], ["1", "2", "3"])
        self.assertTrue(result["img"].startswith("/api/catalog/v1/solocatalog/image?path="))

    def test_duplicate_callout_coordinates_are_not_repeated(self):
        record = {
            "parts": [
                {"partNumber": "5Q0698151", "callout": "1", "x": 25, "y": 50},
                {"partNumber": "5Q0698151", "callout": "1", "x": 25, "y": 50},
            ]
        }
        result = main._normalize_solocatalog_lookup(record, "parts")["parts"]
        self.assertEqual(len(result["partGroups"][0]["parts"]), 1)
        self.assertEqual(len(result["positions"]), 1)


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
