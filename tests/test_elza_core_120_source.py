from __future__ import annotations

import json
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
class ElzaCore120SourceTests(unittest.TestCase):
    def test_v2_modules_are_vendored_and_pinned_to_official_wheel(self):
        from LS_Elza.elza_core.async_runtime import ElzaCoreAsyncV2
        from LS_Elza.elza_core.async_tools import AsyncToolRegistry
        from LS_Elza.elza_core.contract_v2 import CoreRequestV2

        self.assertTrue(ElzaCoreAsyncV2)
        self.assertTrue(AsyncToolRegistry)
        self.assertTrue(CoreRequestV2)
        pin = json.loads((ROOT / "LS_Elza" / "ELZA_CORE_PIN.json").read_text(encoding="utf-8"))
        receipt = json.loads((ROOT / "LS_Elza" / "ELZA_CORE_VENDOR_RECEIPT.json").read_text(encoding="utf-8"))
        self.assertEqual(pin["core_version"], "1.20.0")
        self.assertEqual(pin["contract_version"], "2")
        self.assertEqual(pin["package_sha256"], receipt["artifact_sha256"])
        self.assertEqual(receipt["artifact_filename"], "elza_core-1.20.0-py3-none-any.whl")
        package_files = sorted(
            path.relative_to(ROOT / "LS_Elza" / "elza_core").as_posix()
            for path in (ROOT / "LS_Elza" / "elza_core").rglob("*.py")
        )
        self.assertEqual(len(package_files), 49)
        self.assertIn("async_runtime.py", package_files)
        self.assertIn("contract_v2.py", package_files)


if __name__ == "__main__":
    unittest.main()
