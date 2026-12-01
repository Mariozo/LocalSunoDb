from __future__ import annotations

import unittest


class ElzaVersionLabelTests(unittest.TestCase):
    def test_core_versions_use_requested_visible_labels(self):
        from LS_Elza.version_labels import visible_elza_core_version

        self.assertEqual(visible_elza_core_version("1.3.0"), "1.3")
        self.assertEqual(visible_elza_core_version("1.20.0"), "1.20")
        self.assertEqual(visible_elza_core_version("1.20.1"), "1.20.1")

    def test_elza_ui_exposes_the_current_core_label(self):
        from LS_Elza import ui

        self.assertIn("Core 1.20", ui.render_ls_elza_dialog_markup())


if __name__ == "__main__":
    unittest.main()
