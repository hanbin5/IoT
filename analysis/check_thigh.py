"""Compare the two causal detectors on labelled pocket recordings.

python analysis/check_thigh.py
python analysis/check_thigh.py --analysis-dir ../main/analysis
python analysis/check_thigh.py estimator/measurement/NEW-RECORDING

Use a matching realtime.py and realtime_model.json. No training or writes.
"""
import argparse
import json
from pathlib import Path
import sys

import numpy as np


def main():
    here = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folders", nargs="*", type=Path)
    parser.add_argument("--analysis-dir", type=Path, default=here)
    args = parser.parse_args()
    sys.path.insert(0, str(args.analysis_dir.resolve()))
    import realtime as rt
    import thigh_live
    import thigh_guarded

    model = rt.Model.load()
    root = here.parent / "estimator" / "measurement"
    folders = args.folders or sorted(f.parent for f in root.glob("*/label.csv"))
    for folder in folders:
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8-sig"))
        if not args.folders and not ("android" in meta.get("source", "") or
                                     meta.get("placement", "").startswith("pocket")):
            continue
        rec = rt.collect(folder)
        truth, t = rec["truth"], rec["t"]
        valid = truth != ""
        if folder.name == "20261212-162106-app":
            valid &= ~((t > 175.5) & (t < 243.5))
        if not valid.any():
            print(folder.name, "no labelled samples")
            continue
        for detector in (thigh_live, thigh_guarded):
            pred = np.array([s["activity"] for s in detector.Live(model).feed(rec["rows"])])
            idle = valid & (truth == "idle")
            flat = valid & np.isin(truth, ["walk", "idle"])
            wrong = flat & (pred == "stairs_down")
            down = valid & (truth == "stairs_down")
            print(folder.name, detector.__name__,
                  f"correct={sum(valid & (truth == pred))}/{sum(valid)}",
                  f"idle={sum(idle & (pred == truth))}/{sum(idle)}",
                  f"down={sum(down & (pred == truth))}/{sum(down)}",
                  f"flat_as_down={wrong.sum()*rt.HOP:.1f}s", flush=True)


if __name__ == "__main__":
    main()
