import os
import unittest
from uuid import uuid4
from unittest.mock import patch

import psycopg
from psycopg.conninfo import make_conninfo

from app import oem_catalog


@unittest.skipUnless(os.getenv("DATABASE_URL"), "PostgreSQL integration database is not configured")
class OemCataloguePostgresIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.base_dsn = os.environ["DATABASE_URL"]
        self.schema = "oem_it_" + uuid4().hex[:12]
        with psycopg.connect(self.base_dsn) as conn:
            conn.execute(f'CREATE SCHEMA "{self.schema}"')
        isolated_dsn = make_conninfo(
            self.base_dsn, options=f"-c search_path={self.schema}"
        )
        self.env_patch = patch.dict("os.environ", {
            "OEM_DATABASE_URL": isolated_dsn,
            "OEM_VIN_HASH_KEY": "integration-test-key-" + ("x" * 40),
        })
        self.env_patch.start()
        oem_catalog._READY = False

    def tearDown(self):
        oem_catalog._READY = False
        self.env_patch.stop()
        with psycopg.connect(self.base_dsn) as conn:
            conn.execute(f'DROP SCHEMA IF EXISTS "{self.schema}" CASCADE')

    def test_source_to_vehicle_to_diagram_to_callout_to_oem_flow(self):
        source = oem_catalog.register_source(
            "vag-integration",
            "VAG integration fixture",
            "https://example.com/licence",
            "Integration fixture licence",
        )
        self.assertFalse(source["storage_allowed"])

        reviewed = oem_catalog.review_source(
            "vag-integration", "integration-admin",
            storage_allowed=True,
            redistribution_allowed=True,
            commercial_use_allowed=True,
        )
        self.assertIsNotNone(reviewed["reviewed_at"])

        variants = [{
            "record_id": "golf-vii-ddya",
            "model": "Golf",
            "generation": "VII",
            "year_from": 2017,
            "year_to": 2020,
            "engine_code": "DDYA",
            "engine_description": "1.6 TDI",
            "transmission_code": "SSV",
            "market": "Europe",
        }]
        vins = [{
            "record_id": "vin-map-001",
            "vin": "WVWZZZAUZJP594600",
            "variant_record_id": "golf-vii-ddya",
        }]
        parts = [{
            "record_id": "part-001",
            "oem_number": "5Q0615301",
            "description": "Brake disc",
        }]
        diagrams = [{
            "source_diagram_id": "front-brake-001",
            "variant_record_id": "golf-vii-ddya",
            "node_code": "43-10",
            "node_title": "Front axle brake system",
            "title": "Front brake disc",
            "language": "en",
            "object_key": "vag-integration/front-brake.webp",
            "mime_type": "image/webp",
            "sha256": "a" * 64,
            "positions": [{
                "callout": "1",
                "oem_number": "5Q0615301",
                "label": "Brake disc",
                "x_percent": 42.5,
                "y_percent": 18.0,
            }],
        }]

        with patch("app.oem_catalog._verify_private_diagram_asset"):
            result = oem_catalog.import_vag_brand_batch(
                "vag-integration", "volkswagen", "Volkswagen", "passenger",
                variants, vins, parts, diagrams,
            )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["records_seen"], 5)
        self.assertEqual(result["records_accepted"], 5)
        self.assertEqual(result["records_rejected"], 0)

        vehicle = oem_catalog.identify_vehicle("WVWZZZAUZJP594600")
        self.assertEqual(vehicle["manufacturer"], "Volkswagen")
        self.assertEqual(vehicle["model"], "Golf")
        self.assertEqual(vehicle["engine_code"], "DDYA")

        vehicle_diagrams = oem_catalog.list_vehicle_diagrams("WVWZZZAUZJP594600")
        self.assertEqual(len(vehicle_diagrams), 1)
        self.assertEqual(vehicle_diagrams[0]["node_title"], "Front axle brake system")

        diagram_id = vehicle_diagrams[0]["id"]
        positions = oem_catalog.diagram_positions(diagram_id)
        self.assertEqual(positions[0]["callout"], "1")
        self.assertEqual(positions[0]["oem_number"], "5Q0615301")
        self.assertAlmostEqual(float(positions[0]["x_percent"]), 42.5)

        search = oem_catalog.search_diagram_positions("WVWZZZAUZJP594600", "Brake disc")
        self.assertEqual(search[0]["diagram_id"], diagram_id)
        self.assertEqual(search[0]["oem_number"], "5Q0615301")

        parts_found = oem_catalog.search_oem_number("5Q0615301")
        self.assertEqual(parts_found[0]["manufacturer"], "Volkswagen")

        with patch("app.oem_catalog._verify_private_diagram_asset"):
            repeated = oem_catalog.import_vag_brand_batch(
                "vag-integration", "volkswagen", "Volkswagen", "passenger",
                variants, vins, parts, diagrams,
            )
        self.assertEqual(repeated["records_accepted"], 0)
        self.assertEqual(repeated["records_rejected"], 5)

        with psycopg.connect(make_conninfo(
            self.base_dsn, options=f"-c search_path={self.schema}"
        )) as conn:
            columns = conn.execute("""
                SELECT column_name FROM information_schema.columns
                WHERE table_schema=%s AND table_name='oem_vin_configurations'
                ORDER BY ordinal_position
            """, (self.schema,)).fetchall()
            self.assertEqual([row[0] for row in columns], ["id", "vin_sha256", "vehicle_variant_id", "source_id", "source_record_id", "verified_at", "created_at"])


if __name__ == "__main__":
    unittest.main()
