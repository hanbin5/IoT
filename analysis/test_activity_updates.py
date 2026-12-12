import json
import tempfile
import unittest
from pathlib import Path

import realtime as rt


class ActivityUpdates(unittest.TestCase):
    def test_two_consecutive_samples(self):
        refine = rt.Tracker()._refine_motion
        self.assertEqual(refine(1, "walk", .3), "walk")
        self.assertEqual(refine(1.2, "stairs_up", .4), "idle")
        self.assertEqual(refine(1.4, "elevator_up", .2), "elevator_up")
        self.assertEqual(refine(2, "idle", 3), "idle")
        self.assertEqual(refine(2.2, "idle", 3), "walk")
        self.assertEqual(refine(3, "idle", 3), "idle")

    def test_floor_timer_restarts(self):
        tracker = rt.Tracker(start_floor=1)
        tracker._altitude = lambda t: rt.floor_height(1 if t < 6 else 2 if t < 8 else 3)
        self.assertEqual(tracker._update_floor(1, "idle"), 1)
        for t in (6, 8, 10.8):
            self.assertEqual(tracker._update_floor(t, "stairs_up"), 1)
        self.assertEqual(tracker._update_floor(11, "idle"), 3)

    def test_clock_correction_once_and_first_trigger(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "2026-12-12_23-19-37_441_+0900_0ca7d358"
            folder.mkdir()
            for shift in (0, -8500):
                (folder / "annotation_meta.json").write_text(json.dumps({"csv_shift_ms": shift}))
                for key, rows in {"label": [(10, "stairs_up"), (30, "walk")],
                                  "event": [(11, "stair_entry"), (28, "stair_exit")],
                                  "floor": [(32, "2")]}.items():
                    data = "".join(f"{t * 10**9 + shift * 10**6},{v}\n" for t, v in rows)
                    (folder / (key + ".csv")).write_text(f"time,{key}\n" + data)
                labels, events, floors = rt.aligned_annotations(folder, 0)
                self.assertEqual(labels, [["stairs_up", 1.5], ["walk", 19.5]])
                self.assertEqual(events[0][1], 1.5)
                self.assertEqual(floors, [["2", 19.5]])
