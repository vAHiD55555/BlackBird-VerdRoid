import os
import unittest
from unittest.mock import patch

from angrybird_gate import normalize, phrases


class KataBumpGateHardeningTests(unittest.TestCase):
    def test_builtin_phrases_can_be_disabled(self):
        with patch.dict(os.environ, {
            "GATE_DISABLE_BUILTINS": "1",
            "GATE_PHRASES": "private phrase chosen for this test",
        }, clear=False):
            self.assertEqual(phrases(), {normalize("private phrase chosen for this test")})
            self.assertNotIn(normalize("open sesame"), phrases())

    def test_builtin_phrases_remain_default_for_existing_deployments(self):
        with patch.dict(os.environ, {"GATE_DISABLE_BUILTINS": "0", "GATE_PHRASES": ""}, clear=False):
            self.assertIn(normalize("open sesame"), phrases())


if __name__ == "__main__":
    unittest.main()
