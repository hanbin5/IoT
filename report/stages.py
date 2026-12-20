"""Score each fix in the report on the same leave-one-recording-out models.

Stages: SVM only, + elevator CUSUM, + thigh angle (barometer height check), + Kalman height check.
"""

import argparse
import json
import sys
from multiprocessing import Pool
from pathlib import Path

import numpy as np

sys.dont_write_bytecode = True
ANALYSIS = Path(__file__).resolve().parents[1] / "analysis"
sys.path.insert(0, str(ANALYSIS))
import benchmark

STAGES = ("svm", "cusum", "thigh", "kalman")
DATA = None


def setup(shared=None):
    global DATA
    benchmark.setup(ANALYSIS / "realtime.py")
    DATA = shared


def recording_folders():
    """The dataset: labeled iPhone recordings made with the phone in the front pocket (training and evaluation)."""
    out = []
    for folder in benchmark.rt.labeled_folders():
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8-sig"))
        if meta.get("source") == "ios-app" and meta.get("placement") == "pocket_front":
            out.append(folder)
    return out


def android_folders():
    """Labeled Android recordings by another person and phone: used only as a held-out test."""
    return [f for f in benchmark.rt.labeled_folders() if not f.name.endswith("-app")]


def android_test(records, jobs):
    """Train once on all iPhone recordings, then score every stage on the Android recordings."""
    rt = benchmark.rt
    with Pool(jobs, setup) as pool:
        other = [r for r in pool.map(benchmark.load, [(f, True) for f in android_folders()], chunksize=1) if r]
    model = rt.train(records)
    with Pool(jobs, setup, (other,)) as pool:
        flat = pool.map(run, [(i, model, s) for s in STAGES for i in range(len(other))], chunksize=1)
    n = len(other)
    print(f"\n=== Android test: {n} recordings, {sum((r['truth'] != '').sum() for r in other) * rt.HOP:.1f} s scored")
    for k, s in enumerate(STAGES):
        preds = [a for a, _ in flat[k * n:(k + 1) * n]]
        accuracy, macro, recall, _ = rt.score(other, preds)
        far, _, _, _ = rt.score(other, preds, margin=3.0)
        runs = false_stairs(other, preds)
        print(f"[{s}] accuracy {accuracy:.2%}; macro recall {macro:.2%}; away from transitions {far:.2%}")
        print("Recall (%):", (100 * recall).round(2))
        print(f"False stair runs: {len(runs)}, total {runs.sum():.1f} s, longest {runs.max() if len(runs) else 0:.1f} s")
        for label in rt.OUTPUTS:
            d = [x for _, y, x in rt.delays(other, preds) if y == label]
            ok = [x for x in d if np.isfinite(x)]
            print(f"  delay {label}: {np.median(ok) if ok else float('nan'):.2f} s ({len(ok)}/{len(d)})")


def fit(i):
    return benchmark.rt.train([r for j, r in enumerate(DATA) if j != i])


def run(job):
    i, model, stage = job
    import thigh_live
    rt, rows = benchmark.rt, DATA[i]["rows"]
    if stage == "svm":
        steps = rt.Tracker(model, config=rt.Config(ride=False)).feed(rows)
    elif stage == "cusum":
        steps = rt.Tracker(model).feed(rows)
    else:
        live = thigh_live.Live(model)
        if stage == "thigh":  # check the stair call against the barometer alone, as before the Kalman filter
            look = live._look
            live._look = lambda now: None if (x := look(now)) is None else (*x[:-1], False)
        steps = live.feed(rows)
    return np.array([s["activity"] for s in steps]), np.array([s["floor"] for s in steps])


def false_stairs(records, preds):
    """Durations (s) of predicted stair runs that never overlap a true stair label."""
    out = []
    for r, p in zip(records, preds):
        on = np.char.startswith(p.astype(str), "stairs")
        edges = np.flatnonzero(np.diff(np.r_[0, on.astype(int), 0]))
        for a, b in zip(edges[::2], edges[1::2]):
            truth = r["truth"][a:b]
            if (truth != "").all() and not np.char.startswith(truth.astype(str), "stairs").any():
                out.append((b - a) * benchmark.rt.HOP)
    return np.array(out)


def floor_marks(r):
    """(seconds, floor) of each floor the walker entered, or None without floor.csv."""
    path = benchmark.rt.MEASUREMENT / r["name"] / "floor.csv"
    if not path.exists():
        return None
    marks = np.loadtxt(path, delimiter=",", skiprows=1, dtype=np.int64)
    return (marks[:, 0] - r["rows"][0][0]) / 1e9, marks[:, 1]


def floor_check(r, floor):
    """Floor agreement, and the floor-mismatch runs that only show the next entered floor early.

    Returns (agreement, seconds scored, mismatch runs, runs that end within 0.4 s of the next entry and
    stay between the entered floor and the next one, their durations).
    """
    at, marks = floor_marks(r)
    k = np.searchsorted(at, r["t"], side="right") - 1
    truth = np.where(k >= 0, marks[np.maximum(k, 0)], 0)
    keep = (truth > 0) & (r["truth"] != "")
    bad = keep & (floor != truth)
    edges = np.flatnonzero(np.diff(np.r_[0, bad.astype(int), 0]))
    early = []
    for a, b in zip(edges[::2], edges[1::2]):
        later = np.flatnonzero(at > r["t"][b - 1])
        if len(later) and at[later[0]] - r["t"][b - 1] <= 0.4:
            lo, hi = sorted((truth[a], marks[later[0]]))
            if ((floor[a:b] >= lo) & (floor[a:b] <= hi)).all():
                early.append((b - a) * benchmark.rt.HOP)
    return float(np.mean(floor[keep] == truth[keep])), keep.sum() * benchmark.rt.HOP, len(edges) // 2, np.array(early)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, default=3)
    parser.add_argument("--android", action="store_true", help="also test on the Android recordings (another person and phone)")
    args = parser.parse_args()
    setup()
    rt = benchmark.rt
    folders = [(f, True) for f in recording_folders()]
    with Pool(args.jobs, setup) as pool:
        records = [r for r in pool.map(benchmark.load, folders, chunksize=1) if r]
    with Pool(args.jobs, setup, (records,)) as pool:
        models = pool.map(fit, range(len(records)), chunksize=1)
        jobs = [(i, models[i], s) for s in STAGES for i in range(len(records))]
        flat = pool.map(run, jobs, chunksize=1)
    preds = {s: [a for a, _ in flat[k * len(records):(k + 1) * len(records)]] for k, s in enumerate(STAGES)}
    floors = {s: [f for _, f in flat[k * len(records):(k + 1) * len(records)]] for k, s in enumerate(STAGES)}
    print(f"Labeled recordings: {len(records)} ({sum(r['android'] for r in records)} Android)")
    seconds = sum((r["rows"][-1][0] - r["rows"][0][0]) / 1e9 for r in records)
    print(f"Front-pocket recording duration: {seconds:.1f} s ({seconds / 60:.1f} min)")
    print("Class order:", ", ".join(rt.OUTPUTS))
    for s in STAGES:
        accuracy, macro, recall, matrix = rt.score(records, preds[s])
        runs = false_stairs(records, preds[s])
        print(f"\n[{s}] accuracy {accuracy:.2%}; macro recall {macro:.2%}")
        print("Recall (%):", (100 * recall).round(2))
        far, _, far_recall, far_matrix = rt.score(records, preds[s], margin=3.0)
        total, wrong = matrix.sum(), matrix.sum() - np.trace(matrix)
        far_wrong = far_matrix.sum() - np.trace(far_matrix)
        print(f"Away from transitions (3 s): accuracy {far:.2%}; recall (%): {(100 * far_recall).round(2)}")
        print(f"Near transitions: {total - far_matrix.sum():.1f} of {total:.1f} s, "
              f"holding {wrong - far_wrong:.1f} of {wrong:.1f} s of errors ({(wrong - far_wrong) / wrong:.1%})")
        for r, f in zip(records, floors[s]):
            if floor_marks(r) is not None:
                agree, seconds, misses, early = floor_check(r, f)
                print(f"Floor agreement {r['name']}: {agree:.2%} over {seconds:.1f} s; "
                      f"{len(early)}/{misses} mismatch runs show the next floor early "
                      f"({early.sum():.1f} s, median {np.median(early):.1f} s, longest {early.max():.1f} s)")
        print("Confusion matrix (seconds):\n", matrix.round(1))
        print(f"False stair runs: {len(runs)}, total {runs.sum():.1f} s, "
              f"median {np.median(runs) if len(runs) else float('nan'):.1f} s, "
              f"longest {runs.max() if len(runs) else float('nan'):.1f} s")
        for label in rt.OUTPUTS:
            d = [x for _, y, x in rt.delays(records, preds[s]) if y == label]
            ok = [x for x in d if np.isfinite(x)]
            print(f"  delay {label}: {np.median(ok) if ok else float('nan'):.2f} s ({len(ok)}/{len(d)})")
        for r, p in zip(records, preds[s]):
            keep = r["truth"] != ""
            print(f"  {r['name']}: accuracy {np.mean(p[keep] == r['truth'][keep]):.2%} over {keep.sum() * rt.HOP:.1f} s")
    if args.android:
        android_test(records, args.jobs)


if __name__ == "__main__":
    main()
