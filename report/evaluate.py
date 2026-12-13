"""Reproduce the activity results without changing recordings or trained models."""

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

import numpy as np

sys.dont_write_bytecode = True
ANALYSIS = Path(__file__).resolve().parents[1] / "analysis"
sys.path.insert(0, str(ANALYSIS))
import benchmark


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, default=2)
    args = parser.parse_args()
    bench = benchmark.Bench(ANALYSIS / "realtime.py", args.jobs)
    rt = benchmark.rt
    try:
        records, enabled = bench.scored()
        models = bench.models[bench.names]
        disabled = [rt.play(r, models[i], config=rt.Config(ride=False))[1]
                    for i, r in zip(bench.labeled, records)]
        metadata = [json.loads((f / "meta.json").read_text(encoding="utf-8-sig"))
                    for f in rt.labeled_folders()]
        print(f"Recordings: {len(bench.data)} total, {len(records)} labeled")
        print(f"Labeled-recording duration: {sum(r['rows'][-1][0] - r['rows'][0][0] for r in records) / 6e10:.2f} min")
        print("Models:", dict(Counter(m.get("model") for m in metadata)))
        print("Placement:", dict(Counter(m.get("placement", "unrecorded") for m in metadata)))
        print("Class order:", ", ".join(rt.OUTPUTS))
        for name, predictions in (("off", disabled), ("on", enabled)):
            accuracy, macro, recall, matrix = rt.score(records, predictions)
            print(f"Ride {name}: accuracy {accuracy:.2%}; macro recall {macro:.2%}")
            print("Recall (%):", (100 * recall).round(2))
            print("Confusion matrix (seconds):\n", matrix.round(1))
            for label in rt.OUTPUTS:
                delays = [d for _, y, d in rt.delays(records, predictions) if y == label]
                matched = [d for d in delays if np.isfinite(d)]
                median = f"{np.median(matched):.2f} s" if matched else "not available"
                print(f"Label-boundary delay {label}: {median}, matched {len(matched)}/{len(delays)}")
        benchmark.rides(bench)
        benchmark.stairs(bench)
    finally:
        bench.pool.close()
        bench.pool.join()


if __name__ == "__main__":
    main()
