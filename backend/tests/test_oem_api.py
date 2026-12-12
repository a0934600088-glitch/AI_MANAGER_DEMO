import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.oem_api import require_catalog_access, router


class OemApiTests(unittest.TestCase):
    def setUp(self):
        self.app = FastAPI()
        self.app.include_router(router)
        self.app.dependency_overrides[require_catalog_access] = lambda: {
            "id": 1, "role": "super_admin", "tenant_id": None
        }
        self.client = TestClient(self.app)

    def tearDown(self):
        self.client.close()

    def test_vehicle_identify_returns_not_found_without_guessing(self):
        with patch("app.oem_api.oem_catalog.identify_vehicle", return_value=None):
            response = self.client.post(
                "/api/oem/v1/vehicles/identify",
                json={"vin": "VWVZZZAUZJP594600"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "not_found")
        self.assertIsNone(response.json()["vehicle"])

    def test_vehicle_identify_normalizes_lowercase_and_whitespace(self):
        with patch("app.oem_api.oem_catalog.identify_vehicle", return_value=None) as lookup:
            response = self.client.post(
                "/api/oem/v1/vehicles/identify",
                json={"vin": " vwvzzzauzjp594600 "},
            )
        self.assertEqual(response.status_code, 200)
        lookup.assert_called_once_with("VWVZZZAUZJP594600")

    def test_vehicle_identify_returns_verified_match(self):
        vehicle = {
            "manufacturer": "Volkswagen",
            "model": "Golf",
            "engine_code": "DDYA",
            "source": "Approved source",
            "verified": True,
        }
        with patch("app.oem_api.oem_catalog.identify_vehicle", return_value=vehicle):
            response = self.client.post(
                "/api/oem/v1/vehicles/identify",
                json={"vin": "VWVZZZAUZJP594600"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "matched")
        self.assertEqual(response.json()["vehicle"]["engine_code"], "DDYA")

    def test_invalid_vin_is_rejected_before_catalogue_lookup(self):
        with patch("app.oem_api.oem_catalog.identify_vehicle") as lookup:
            response = self.client.post(
                "/api/oem/v1/vehicles/identify",
                json={"vin": "NOT-A-VIN"},
            )
        self.assertEqual(response.status_code, 422)
        lookup.assert_not_called()

    def test_catalogue_api_rejects_missing_authentication(self):
        self.app.dependency_overrides.clear()
        response = self.client.get("/api/oem/v1/health")
        self.assertEqual(response.status_code, 401)

    def test_catalogue_api_accepts_configured_service_key(self):
        self.app.dependency_overrides.clear()
        with patch.dict("os.environ", {"OEM_SERVICE_API_KEY": "s" * 48}):
            with patch("app.oem_api.oem_catalog.database_health", return_value={
                "status": "connected", "schema": "ready"
            }):
                response = self.client.get(
                    "/api/oem/v1/health",
                    headers={"X-OEM-Service-Key": "s" * 48},
                )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["service"], "intelligent_catalogue")

    def test_catalogue_api_rejects_wrong_service_key(self):
        self.app.dependency_overrides.clear()
        with patch.dict("os.environ", {"OEM_SERVICE_API_KEY": "s" * 48}):
            response = self.client.get(
                "/api/oem/v1/health",
                headers={"X-OEM-Service-Key": "wrong"},
            )
        self.assertEqual(response.status_code, 401)

    def test_catalogue_api_rejects_non_admin_user(self):
        self.app.dependency_overrides.clear()
        with patch("app.oem_api.auth.authenticate", return_value={
            "id": 7, "role": "manager", "tenant_id": 3
        }):
            response = self.client.get(
                "/api/oem/v1/health",
                headers={"Authorization": "Bearer test-session"},
            )
        self.assertEqual(response.status_code, 403)

    def test_oem_lookup_returns_empty_not_found_result(self):
        with patch("app.oem_api.oem_catalog.search_oem_number", return_value=[]):
            response = self.client.get("/api/oem/v1/parts/000000000")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "not_found")
        self.assertEqual(response.json()["count"], 0)


if __name__ == "__main__":
    unittest.main()
