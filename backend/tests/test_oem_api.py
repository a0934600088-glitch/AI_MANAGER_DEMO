import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.oem_api import require_catalog_access, require_catalog_admin, router


class OemApiTests(unittest.TestCase):
    def setUp(self):
        self.app = FastAPI()
        self.app.include_router(router)
        admin = {"id": 1, "username": "test-admin", "role": "super_admin", "tenant_id": None}
        self.app.dependency_overrides[require_catalog_access] = lambda: admin
        self.app.dependency_overrides[require_catalog_admin] = lambda: admin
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

    def test_source_list_is_admin_only_and_returns_registry(self):
        with patch("app.oem_api.oem_catalog.list_sources", return_value=[
            {"source_key": "vag-feed", "storage_allowed": False}
        ]):
            response = self.client.get("/api/oem/v1/sources")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["sources"][0]["source_key"], "vag-feed")

    def test_diagram_upload_url_is_admin_only_and_returns_scoped_object_key(self):
        expected = {
            "object_key": "vag-feed/front-brake-" + "a" * 12 + ".webp",
            "upload_url": "https://private-bucket.example/presigned-put",
            "required_headers": {
                "Content-Type": "image/webp",
                "Content-Length": "1024",
                "x-amz-meta-sha256": "a" * 64,
            },
            "expires_in_seconds": 300,
            "maximum_size_bytes": 25 * 1024 * 1024,
        }
        with patch("app.oem_api.oem_catalog.create_diagram_upload_url", return_value=expected):
            response = self.client.post(
                "/api/oem/v1/sources/vag-feed/diagram-upload-url",
                json={
                    "source_diagram_id": "front-brake",
                    "mime_type": "image/webp",
                    "sha256": "a" * 64,
                    "content_length": 1024,
                },
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["object_key"], "vag-feed/front-brake-" + "a" * 12 + ".webp")
        self.assertEqual(response.json()["expires_in_seconds"], 300)

    def test_source_registration_starts_unapproved(self):
        source = {
            "id": 4, "source_key": "test-catalog", "display_name": "Test Catalogue",
            "storage_allowed": False, "redistribution_allowed": False,
            "commercial_use_allowed": False, "reviewed_by": None, "reviewed_at": None,
        }
        with patch("app.oem_api.oem_catalog.register_source", return_value=source):
            response = self.client.post("/api/oem/v1/sources", json={
                "source_key": "test-catalog",
                "display_name": "Test Catalogue",
                "terms_url": "https://example.com/terms",
                "license_reference": "License v1",
            })
        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.json()["approval_required"])
        self.assertFalse(response.json()["source"]["storage_allowed"])

    def test_vag_import_uses_admin_only_route_and_calls_importer(self):
        expected = {
            "job_id": 11, "status": "completed", "records_seen": 1,
            "records_accepted": 1, "records_rejected": 0,
            "manufacturer": {"slug": "volkswagen", "name": "Volkswagen"},
        }
        with patch("app.oem_api.oem_catalog.import_vag_brand_batch", return_value=expected) as importer:
            response = self.client.post("/api/oem/v1/imports/vag", json={
                "source_key": "approved-vag-feed",
                "brand_slug": "volkswagen",
                "brand_name": "Volkswagen",
                "category": "passenger",
                "variants": [{
                    "record_id": "variant-1",
                    "model": "Golf",
                    "generation": "VII",
                    "year_from": 2017,
                    "year_to": 2020,
                    "engine_code": "DDYA",
                }],
            })
        self.assertEqual(response.status_code, 200)
        importer.assert_called_once()

    def test_vag_import_accepts_diagram_manifest_with_positions(self):
        with patch("app.oem_api.oem_catalog.import_vag_brand_batch", return_value={
            "job_id": 12, "status": "completed", "records_seen": 2,
            "records_accepted": 2, "records_rejected": 0,
            "manufacturer": {"slug": "volkswagen", "name": "Volkswagen"},
        }) as importer:
            response = self.client.post("/api/oem/v1/imports/vag", json={
                "source_key": "approved-vag-feed",
                "brand_slug": "volkswagen",
                "brand_name": "Volkswagen",
                "diagrams": [{
                    "source_diagram_id": "brake-front-01",
                    "variant_record_id": "golf-vii-ddya",
                    "node_code": "43-10",
                    "node_title": "Front axle brake system",
                    "title": "Front brake",
                    "object_key": "approved-vag-feed/brake-front.webp",
                    "mime_type": "image/webp",
                    "sha256": "a" * 64,
                    "positions": [{
                        "callout": "1",
                        "oem_number": "5Q0615301",
                        "label": "Brake disc",
                        "x_percent": 42.5,
                        "y_percent": 18.0,
                    }],
                }],
            })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(importer.call_args.args[-1][0]["source_diagram_id"], "brake-front-01")

    def test_vag_import_rejects_non_vag_brand(self):
        with patch("app.oem_api.oem_catalog.import_vag_brand_batch") as importer:
            response = self.client.post("/api/oem/v1/imports/vag", json={
                "source_key": "approved-vag-feed",
                "brand_slug": "toyota",
                "brand_name": "Toyota",
                "category": "passenger",
                "parts": [{"record_id": "p1", "oem_number": "123"}],
            })
        self.assertEqual(response.status_code, 422)
        importer.assert_not_called()

    def test_service_key_cannot_register_or_approve_sources(self):
        self.app.dependency_overrides.clear()
        with patch.dict("os.environ", {"OEM_SERVICE_API_KEY": "s" * 48}):
            response = self.client.post(
                "/api/oem/v1/sources",
                headers={"X-OEM-Service-Key": "s" * 48},
                json={
                    "source_key": "test-catalog",
                    "display_name": "Test Catalogue",
                    "terms_url": "https://example.com/terms",
                    "license_reference": "License v1",
                },
            )
        self.assertEqual(response.status_code, 401)

    def test_vehicle_diagrams_are_grouped_by_real_node_code(self):
        diagrams = [
            {"id": 1, "node_code": "43-10", "title": "Front brake", "mime_type": "image/png"},
            {"id": 2, "node_code": "43-10", "title": "Brake caliper", "mime_type": "image/png"},
            {"id": 3, "node_code": "43-20", "title": "Rear brake", "mime_type": "image/png"},
        ]
        with patch("app.oem_api.oem_catalog.list_vehicle_diagrams", return_value=diagrams):
            response = self.client.post(
                "/api/oem/v1/vehicles/diagrams",
                json={"vin": "VWVZZZAUZJP594600"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["count"], 3)
        self.assertEqual(
            [group["node_code"] for group in response.json()["groups"]],
            ["43-10", "43-20"],
        )

    def test_diagram_positions_returns_exact_callouts(self):
        positions = [
            {"callout": "1", "oem_number": "5Q0615301", "x_percent": 42.5, "y_percent": 18.0}
        ]
        with patch("app.oem_api.oem_catalog.diagram_positions", return_value=positions):
            response = self.client.get("/api/oem/v1/diagrams/21/positions")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["positions"][0]["callout"], "1")

    def test_diagram_positions_returns_404_for_unlicensed_diagram(self):
        with patch("app.oem_api.oem_catalog.diagram_positions", side_effect=LookupError("not found")):
            response = self.client.get("/api/oem/v1/diagrams/21/positions")
        self.assertEqual(response.status_code, 404)

    def test_oem_lookup_returns_empty_not_found_result(self):
        with patch("app.oem_api.oem_catalog.search_oem_number", return_value=[]):
            response = self.client.get("/api/oem/v1/parts/000000000")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "not_found")
        self.assertEqual(response.json()["count"], 0)


if __name__ == "__main__":
    unittest.main()
