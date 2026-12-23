import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mock-server"))
import mock_ghl


class PhoneTests(unittest.TestCase):
    def test_find_contact_ignores_extension(self):
        contact = {"phone": "+442012345678"}
        with patch.dict(mock_ghl.STATE, contacts={"1": contact}):
            for suffix in (" ext. 123", "x45", " extension 6", " EXT 7"):
                with self.subTest(suffix=suffix):
                    self.assertIs(mock_ghl.find_contact("0044 20 1234 5678" + suffix), contact)

    def test_normalise_phone(self):
        for raw, expected in [
            (" +1 (555) 012-3456 ", "+15550123456"),
            ("12.34+56abc", "123456"),
            ("+abc", ""),
            (None, ""),
        ]:
            with self.subTest(raw=raw):
                self.assertEqual(mock_ghl.normalise_phone(raw), expected)
