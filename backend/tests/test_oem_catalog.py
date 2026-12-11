import unittest
from unittest.mock import patch

from app import oem_catalog


class OemCatalogValidationTests(unittest.TestCase):
    def test_vin_fingerprint_normalizes_case_and_whitespace(self):
        with patch.dict("os.environ", {"OEM_VIN_HASH_KEY": "x" * 64}):
            self.assertEqual(
                oem_catalog.vin_fingerprint(" wvwzzzauzjp594600 "),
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
