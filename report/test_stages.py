"""Test the report's dataset selection (front-pocket iPhone recordings) and training split."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import stages


class DatasetTest(unittest.TestCase):
    def test_selects_pocket_iphone_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cases = [
                ("iphone-pocket", {"source": "ios-app", "placement": "pocket_front"}),
                ("iphone-hand", {"source": "ios-app", "placement": "hand_front"}),
                ("iphone-unknown", {"source": "ios-app"}),
                ("android", {"source": "android-app"}),
                ("android-pocket", {"source": "android-app", "placement": "pocket_front"}),
            ]
            folders = []
            for name, meta in cases:
                folder = root / name
                folder.mkdir()
                (folder / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
                folders.append(folder)
            rt = Mock()
            rt.labeled_folders.return_value = folders
            with patch.object(stages.benchmark, "rt", rt):
                self.assertEqual(stages.recording_folders(), [folders[0]])

    def test_missing_metadata_is_not_silently_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt = Mock()
            rt.labeled_folders.return_value = [Path(tmp)]
            with patch.object(stages.benchmark, "rt", rt):
                with self.assertRaises(FileNotFoundError):
                    stages.recording_folders()

    def test_fit_holds_out_one_recording_from_selected_data(self):
        records = [{"name": name} for name in ("pocket-a", "pocket-b", "pocket-c")]
        rt = Mock()
        with patch.object(stages, "DATA", records), patch.object(stages.benchmark, "rt", rt):
            stages.fit(1)
        rt.train.assert_called_once_with([records[0], records[2]])


if __name__ == "__main__":
    unittest.main()
