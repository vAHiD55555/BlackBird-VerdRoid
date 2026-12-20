"""Regression test for the LocalSecurityWatch ConfigGuard import path."""

import unittest

from blackbird.live.config import LiveConfig
from blackbird.security.local_watch import LocalSecurityWatch


class LocalSecurityWatchGovernanceImportTests(unittest.TestCase):
    def test_config_guard_check_loads_without_import_error(self):
        watch = LocalSecurityWatch(LiveConfig.from_env())
        item = watch._check_config_guard()
        self.assertEqual(item.id, "config_guard")
        self.assertTrue(item.ok)
        self.assertIn("درخواست", item.detail)


if __name__ == "__main__":
    unittest.main()
