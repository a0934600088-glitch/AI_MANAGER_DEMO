import hashlib
import io
import unittest
from unittest.mock import patch

from app import oem_catalog


class OemCatalogValidationTests(unittest.TestCase):
    def test_vin_fingerprint_normalizes_case_and_whitespace(self):
        with patch.dict("os.environ", {"OEM_VIN_HASH_KEY": "x" * 64}):
            self.assertEqual(
                oem_catalog.vin_fingerprint(" vwvzzzauzjp594600 "),
                oem_catalog.vin_fingerprint("VWVZZZAUZJP594600"),
            )

    def test_vin_fingerprint_rejects_invalid_vin_characters(self):
        with patch.dict("os.environ", {"OEM_VIN_HASH_KEY": "x" * 64}):
            for value in ("", "123", "VWVZZZAUZJP59460", "VWVZZZAUZJP59460I"):
                with self.subTest(value=value):
                    with self.assertRaises(ValueError):
                        oem_catalog.vin_fingerprint(value)

    def test_vin_fingerprint_requires_private_key(self):
        with patch.dict("os.environ", {}, clear=True):
            with self.assertRaises(RuntimeError):
                oem_catalog.vin_fingerprint("VWVZZZAUZJP594600")

    def test_source_cannot_be_reviewed_without_license_metadata(self):
        from unittest.mock import MagicMock

        connection = MagicMock()
        connection.__enter__.return_value = connection
        result = MagicMock()
        result.fetchone.return_value = {
            "id": 3, "terms_url": None, "license_reference": None
        }
        connection.execute.return_value = result
        with patch("app.oem_catalog.ensure_schema"):
            with patch("app.oem_catalog._connect", return_value=connection):
                with self.assertRaises(ValueError):
                    oem_catalog.review_source(
                        "legacy-source", "admin", True, True, True
                    )
        self.assertEqual(connection.execute.call_count, 1)

    def test_import_rejects_source_without_human_permission_review(self):
        from unittest.mock import MagicMock

        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.execute.return_value.fetchone.return_value = {
            "id": 9,
            "storage_allowed": False,
            "redistribution_allowed": False,
            "commercial_use_allowed": False,
            "reviewed_by": None,
            "reviewed_at": None,
        }
        with patch("app.oem_catalog.ensure_schema"):
            with patch("app.oem_catalog._connect", return_value=connection):
                with self.assertRaises(PermissionError):
                    oem_catalog.import_vag_brand_batch(
                        "unreviewed-feed", "volkswagen", "Volkswagen", "passenger",
                        [{"record_id": "v1", "model": "Golf"}], [], [],
                    )
        self.assertEqual(connection.execute.call_count, 1)

    def test_diagram_upload_url_uses_approved_source_and_private_bucket(self):
        from unittest.mock import MagicMock

        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.execute.return_value.fetchone.return_value = {
            "storage_allowed": True,
            "reviewed_at": True,
            "terms_url": "https://example.com/terms",
            "license_reference": "Licence v1",
        }
        s3 = MagicMock()
        s3.generate_presigned_url.return_value = "https://private-bucket.example/upload"
        with patch("app.oem_catalog.ensure_schema"):
            with patch("app.oem_catalog._connect", return_value=connection):
                with patch("app.oem_catalog._private_s3_client", return_value=s3):
                    with patch.dict("os.environ", {"OEM_S3_BUCKET": "private-oem"}):
                        result = oem_catalog.create_diagram_upload_url(
                            "vag-feed", "front-brake", "image/webp", "a" * 64, 2048
                        )
        self.assertEqual(result["object_key"], "vag-feed/front-brake-" + "a" * 12 + ".webp")
        self.assertEqual(result["upload_url"], "https://private-bucket.example/upload")
        self.assertEqual(s3.generate_presigned_url.call_args.kwargs["ExpiresIn"], 300)

    def test_diagram_upload_url_rejects_unreviewed_source(self):
        from unittest.mock import MagicMock

        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.execute.return_value.fetchone.return_value = {
            "storage_allowed": False, "reviewed_at": None,
            "terms_url": "https://example.com/terms", "license_reference": "Licence v1",
        }
        with patch("app.oem_catalog.ensure_schema"):
            with patch("app.oem_catalog._connect", return_value=connection):
                with self.assertRaises(PermissionError):
                    oem_catalog.create_diagram_upload_url(
                        "vag-feed", "front-brake", "image/webp", "a" * 64, 2048
                    )

    def test_diagram_asset_requires_source_scoped_object_key(self):
        with self.assertRaises(ValueError):
            oem_catalog._verify_private_diagram_asset(
                "vag-feed", "other-source/diagram.webp", "image/webp", "a" * 64
            )

    def test_diagram_asset_requires_supported_mime_type(self):
        with self.assertRaises(ValueError):
            oem_catalog._verify_private_diagram_asset(
                "vag-feed", "vag-feed/diagram.svg", "image/svg+xml", "a" * 64
            )

    def test_diagram_asset_checks_private_object_metadata_and_checksum(self):
        from unittest.mock import MagicMock

        client = MagicMock()
        content = b"private factory diagram bytes"
        digest = hashlib.sha256(content).hexdigest()
        client.head_object.return_value = {
            "ContentLength": len(content),
            "ContentType": "image/webp",
            "Metadata": {"sha256": digest},
        }
        client.get_object.return_value = {"Body": io.BytesIO(content)}
        with patch("app.oem_catalog._private_s3_client", return_value=client):
            with patch.dict("os.environ", {"OEM_S3_BUCKET": "private-oem"}):
                oem_catalog._verify_private_diagram_asset(
                    "vag-feed", "vag-feed/diagram.webp", "image/webp", digest
                )
        client.head_object.assert_called_once_with(
            Bucket="private-oem", Key="vag-feed/diagram.webp"
        )
        client.get_object.assert_called_once_with(
            Bucket="private-oem", Key="vag-feed/diagram.webp"
        )

    def test_storage_requires_all_private_bucket_credentials(self):
        with patch.dict("os.environ", {
            "OEM_S3_ENDPOINT_URL": "https://s3.example.invalid",
            "OEM_S3_BUCKET": "private-diagrams",
            "OEM_S3_ACCESS_KEY_ID": "key",
        }, clear=True):
            self.assertFalse(oem_catalog.diagram_storage_configured())

    def test_storage_is_configured_only_with_all_fields(self):
        with patch.dict("os.environ", {
            "OEM_S3_ENDPOINT_URL": "https://s3.example.invalid",
            "OEM_S3_BUCKET": "private-diagrams",
            "OEM_S3_ACCESS_KEY_ID": "key",
            "OEM_S3_SECRET_ACCESS_KEY": "secret",
        }, clear=True):
            self.assertTrue(oem_catalog.diagram_storage_configured())


if __name__ == "__main__":
    unittest.main()
