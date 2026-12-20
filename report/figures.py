"""Draw the report figures that are not in analysis/figures. Writes PNGs to report/figures/."""

import argparse
import sys
from multiprocessing import Pool
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.patches import Patch
import numpy as np

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
OVERVIEW = False  # --overview일 때만 overview.png를 다시 그린다
sys.path.insert(0, str(HERE))
import stages
from stages import benchmark

OUT = HERE / "figures"
ZOOM = (138, 154)  # 아래 확대 그림이 보여 줄 구간(초): 계단 오르기 시작 부근
SHOWN = "20261213-173455-app"  # iPhone in the front pocket with all five activities
COLORS = {"walk": "#b5b5b5", "stairs_up": "#2a7fe0", "stairs_down": "#f07430", "elevator": "#6a4ce0", "idle": "#e4e4e4"}
NAMES = {"walk": "걷기", "stairs_up": "계단 오르기", "stairs_down": "계단 내려가기", "elevator": "엘리베이터", "idle": "정지"}
STAGE_NAMES = {"svm": "SVM", "cusum": "+ 수직 가속 누적", "thigh": "+ 허벅지 각도", "kalman": "+ 칼만 필터"}


def style():
    for f in (HERE / "fonts").glob("*.otf"):
        font_manager.fontManager.addfont(str(f))
    plt.rcParams.update({"font.family": "Pretendard", "font.size": 9, "axes.spines.top": False,
                         "axes.spines.right": False, "axes.unicode_minus": False, "savefig.dpi": 200})


def bar(ax, y, t, labels, height=0.8):
    cut = np.flatnonzero(np.r_[True, labels[1:] != labels[:-1]])
    for i, j in zip(cut, np.r_[cut[1:], len(t)]):
        if labels[i] in COLORS:
            ax.barh(y, t[min(j, len(t) - 1)] - t[i], left=t[i], height=height, color=COLORS[labels[i]], lw=0)


def legend(fig, y=1.0):
    fig.legend([Patch(color=COLORS[k]) for k in COLORS], [NAMES[k] for k in COLORS], loc="upper center",
               ncol=5, frameon=False, bbox_to_anchor=(0.5, y))


def sensor_signals(r):
    rows, origin = r["rows"], r["rows"][0][0]
    motion = np.array([((n - origin) / 1e9, *x) for n, kind, x in rows if kind == "motion"])
    baro = np.array([((n - origin) / 1e9, x) for n, kind, x in rows if kind == "barometer"])
    g = motion[:, 4:7] / np.linalg.norm(motion[:, 4:7], axis=1, keepdims=True)
    up = (motion[:, 1:4] * g).sum(1)
    spin = np.degrees(np.linalg.norm(motion[:, 7:10], axis=1))
    alt = 44330 * (1 - (baro[:, 1] / baro[0, 1]) ** 0.190295)
    return motion[:, 0], up, spin, baro[:, 0], alt


def overview(r):
    """Barometer altitude, vertical acceleration and rotation with the labels behind them, and a zoom on the stair start."""
    t, up, spin, tb, alt = sensor_signals(r)
    fig, axes = plt.subplots(5, 1, figsize=(7.0, 6.9), gridspec_kw={"height_ratios": [3, 3, 3, 0.8, 3]})
    for ax in axes[1:4]:
        ax.sharex(axes[0])
    for ax in axes[:3]:
        ax.tick_params(labelbottom=False)
    for ax, (x, y, title) in zip(axes, ((tb, alt, "① 기압으로 잰 높이 (m)"),
                                        (t, up, "② 수직 가속도 (m/s²)"),
                                        (t, spin, "③ 회전 속도 (°/s)"))):
        for label, a, b in r["segments"]:
            ax.axvspan(a, b, color=COLORS.get(label, "white"), alpha=0.35, lw=0)
        ax.plot(x, y, color="#222", lw=0.6)
        ax.set_title(title, loc="left", fontsize=9)
    bar(axes[3], 0, r["t"], r["truth"])
    axes[3].set_yticks([0], ["라벨"])
    axes[3].spines["left"].set_visible(False)
    axes[3].set_xlabel("녹화를 시작한 뒤 지난 시간 (초)")

    lo, hi = ZOOM
    zoom = axes[4]
    for label, a, b in r["segments"]:
        zoom.axvspan(a, b, color=COLORS.get(label, "white"), alpha=0.35, lw=0)
    keep = (t >= lo) & (t <= hi)
    zoom.plot(t[keep], up[keep], color="#222", lw=0.8)
    zoom.set_xlim(lo, hi)
    zoom.set_title(f"② 확대: 수직 가속도 (m/s²), {lo}–{hi}초", loc="left", fontsize=9)
    zoom.set_xlabel("녹화를 시작한 뒤 지난 시간 (초)")
    bottom, top = axes[1].get_ylim()
    axes[1].add_patch(plt.Rectangle((lo, bottom), hi - lo, top - bottom, fill=False, ec="#a33", lw=1.2, zorder=5))
    legend(fig)
    fig.tight_layout(rect=(0, 0, 1, 0.95))
    fig.savefig(OUT / "overview.png")
    plt.close(fig)


def stair_signals(records):
    r, start = next((r, a) for r in records
                    for a, _, direction, _ in r["climbs"] if direction > 0 and a >= 5)
    t, up, spin, tb, alt = sensor_signals(r)
    fig, axes = plt.subplots(3, 1, figsize=(3.4, 3.5), sharex=True)
    for ax, (x, y, title) in zip(axes, (
            (tb, alt - np.interp(start, tb, alt), "기압 높이 변화 (m)"),
            (t, up, "수직 가속도 (m/s²)"), (t, spin, "회전 속도 (°/s)"))):
        keep = (x >= start - 5) & (x <= start + 13)
        ax.plot(x[keep] - start, y[keep], lw=0.7, color=COLORS["stairs_up"])
        ax.axvline(0, color="k", ls=":", lw=0.7)
        ax.set_title(title, loc="left", fontsize=9)
    axes[-1].set_xlabel("신호로 추정한 계단 시작부터 지난 시간 (초)")
    fig.tight_layout()
    fig.savefig(OUT / "pocket_stairs.png")
    plt.close(fig)
    print(f"Stair signal example: {r['name']}, start {start:.1f} s")


def ride_overlay(records):
    import thigh
    grids = (np.arange(-3, 5.01, 0.1), np.arange(-5, 3.01, 0.1))
    aligned = ([], [])
    for r in records:
        t, up, _, _, _ = sensor_signals(r)
        grid = np.arange(t[0], t[-1], 1 / thigh.FS)
        slow = thigh.low(np.interp(grid, t, up), 0.8)
        for start, stop, direction in r["rides"]:
            bias = np.median(slow[(grid >= start - 3) & (grid < start - 1)])
            for i, event in enumerate((start, stop)):
                x = grids[i] + event
                if x[0] >= grid[0] and x[-1] <= grid[-1]:
                    aligned[i].append(direction * (np.interp(x, grid, slow) - bias))
    fig, axes = plt.subplots(1, 2, figsize=(3.4, 2.5), sharey=True)
    for ax, x, curves, name in zip(axes, grids, aligned, ("출발", "도착")):
        if not curves:
            raise ValueError(f"No complete elevator windows for {name}")
        ax.plot(x, np.array(curves).T, lw=0.6, color=COLORS["elevator"], alpha=0.3)
        ax.plot(x, np.median(curves, axis=0), lw=1.5, color="#222")
        ax.axvline(0, color="k", ls=":", lw=0.7)
        ax.axhline(0, color="#aaa", lw=0.5)
        ax.set_title(f"{name} ({len(curves)}회)", fontsize=9)
        ax.set_xlabel(f"{name}부터 지난 시간 (초)")
    axes[0].set_ylabel("이동 방향 가속도 (m/s²)")
    fig.tight_layout()
    fig.savefig(OUT / "pocket_rides.png")
    plt.close(fig)
    print(f"Elevator signal windows: {len(aligned[0])} departures, {len(aligned[1])} arrivals")


def thigh_scatter(records):
    """Per stride, how much higher and how much less far back the thigh goes than on flat ground."""
    import thigh
    fig, ax = plt.subplots(figsize=(3.4, 3.0))
    shown = set()
    for r in records:
        t, up, down, gyro, h = thigh.read(r["rows"])
        angle, walking = thigh.thigh_angle(up, down, gyro)
        if walking.sum() < 5 * thigh.FS or abs(np.median(down[walking, 1])) < 0.8:
            continue  # not standing upright in a pocket
        s = thigh.strides(t, angle, walking, h)
        if len(s) < 5:
            continue
        lift, back = s[:, 1] - thigh.flat_level(s, 1), s[:, 3] - thigh.flat_level(s, 3)
        truth = benchmark.rt.truth_at(r["segments"], s[:, 0])
        for label in ("walk", "stairs_down", "stairs_up"):
            k = truth == label
            ax.scatter(back[k], lift[k], s=5, color=COLORS[label] if label != "walk" else "#777", alpha=0.6, lw=0,
                       label=None if label in shown else NAMES[label])
            shown.add(label)
    import thigh_live
    ax.axhline(thigh_live.LIFT, color="k", ls="--", lw=0.7)
    ax.axvline(thigh_live.BACK, color="k", ls="--", lw=0.7)
    ax.set_xlim(-30, 40), ax.set_ylim(-30, 40)
    ax.set_xlabel("평지보다 덜 젖혀진 각도 (°)")
    ax.set_ylabel("평지보다 더 들린 각도 (°)")
    ax.legend(frameon=False, fontsize=8, markerscale=2.5, loc="upper right")
    fig.tight_layout()
    fig.savefig(OUT / "thigh_angle.png")
    plt.close(fig)


def kalman_trace(job):
    """Kalman height and barometer height on one recording, with the stair calls with and without the filter."""
    i, model = job
    import thigh_live
    r = stages.DATA[i]
    live = thigh_live.Live(model)
    trace = []
    decide = live._decide

    def recorded(now, base):
        out = decide(now, base)
        trace.append((now, live.height.now()))
        return out

    live._decide = recorded
    live.feed(r["rows"])
    origin = r["rows"][0][0]
    baro = np.array([((n - origin) / 1e9, x) for n, kind, x in r["rows"] if kind == "barometer"])
    return np.array(trace), baro


def figures(records, models, preds, jobs):
    rt = benchmark.rt
    i = next(k for k, r in enumerate(records) if r["name"] == SHOWN)
    r = records[i]
    # overview.png는 임재형이 손으로 다듬은 그림(f77f4f1)을 쓴다. 다시 그리면 덮어쓰므로 --overview일 때만 그린다.
    if OVERVIEW:
        overview(r)
    stair_signals(records)
    ride_overlay(records)
    thigh_scatter(records)

    fig, ax = plt.subplots(figsize=(7.0, 1.9))
    rows = [("정답", r["truth"])] + [(STAGE_NAMES[s], preds[s][i]) for s in stages.STAGES]
    print(f"Timeline example: {r['name']}")
    for y, (name, labels) in enumerate(rows[::-1]):
        bar(ax, y, r["t"], labels)
        acc = np.mean(labels[r["truth"] != ""] == r["truth"][r["truth"] != ""])
        ax.text(r["t"][-1] + 3, y, "" if name == "정답" else f"{acc:.1%}", va="center", fontsize=8)
        if name != "정답":
            print(f"  {name}: {acc:.2%}")
    ax.set_yticks(range(len(rows)), [n for n, _ in rows[::-1]])
    ax.spines["left"].set_visible(False)
    ax.set_xlabel("녹화를 시작한 뒤 지난 시간 (초)")
    legend(fig, 1.05)
    fig.tight_layout(rect=(0, 0, 0.97, 0.9))
    fig.savefig(OUT / "stages_timeline.png")
    plt.close(fig)

    # Pick the wrong stair call on an iPhone that the Kalman filter shortened the most
    best = None
    for k, rec in enumerate(records):
        if rec["android"]:
            continue
        on = np.char.startswith(preds["thigh"][k].astype(str), "stairs")
        edges = np.flatnonzero(np.diff(np.r_[0, on.astype(int), 0]))
        for a, b in zip(edges[::2], edges[1::2]):
            truth = rec["truth"][a:b]
            if (truth != "").all() and not np.char.startswith(truth.astype(str), "stairs").any():
                after = np.char.startswith(preds["kalman"][k][a:b].astype(str), "stairs").sum()
                gain = (b - a) - after
                if best is None or gain > best[0]:
                    best = (gain, k, a, b)
    _, k, a, b = best
    rec = records[k]
    with Pool(1, stages.setup, (records,)) as pool:
        trace, baro = pool.map(kalman_trace, [(k, models[k])])[0]
    lo, hi = rec["t"][a] - 8, rec["t"][b - 1] + 8
    fig, (top, low) = plt.subplots(2, 1, figsize=(3.4, 3.0), sharex=True, gridspec_kw={"height_ratios": [3, 1.4]})
    alt = 44330 * (1 - (baro[:, 1] / baro[0, 1]) ** 0.190295)
    w = (baro[:, 0] > lo) & (baro[:, 0] < hi)
    v = (trace[:, 0] > lo) & (trace[:, 0] < hi)
    base = np.median(alt[w])
    import thigh_live
    span = int(round(thigh_live.SPAN / rt.HOP))
    smooth = np.convolve(trace[:, 1], np.ones(span) / span)[:len(trace)]  # the trailing mean the stair check uses
    top.plot(baro[w, 0], alt[w] - base, "o-", ms=3, lw=0.8, color="#888", label="기압 높이 (1초마다)")
    top.plot(trace[v, 0], smooth[v] - base, lw=1.2, color="#d62a6c", label="칼만 필터 높이 (1.2초 평균)")
    for x in (rec["t"][a], rec["t"][a] + np.char.startswith(preds["kalman"][k][a:b].astype(str), "stairs").sum() * rt.HOP):
        for ax in (top, low):
            ax.axvline(x, color="k", lw=0.6, ls=":")
    top.set_ylabel("높이 (m)")
    top.legend(frameon=False, fontsize=7, loc="lower left", bbox_to_anchor=(0, 1.0), ncol=1)
    m = (rec["t"] > lo) & (rec["t"] < hi)
    for y, (name, labels) in enumerate([("칼만 필터", preds["kalman"][k]), ("기압만", preds["thigh"][k]),
                                        ("정답", rec["truth"])]):
        bar(low, y, rec["t"][m], labels[m])
    low.set_yticks(range(3), ["칼만", "기압만", "정답"])
    low.spines["left"].set_visible(False)
    low.set_xlabel("녹화를 시작한 뒤 지난 시간 (초)")
    fig.tight_layout()
    fig.savefig(OUT / "kalman_withdraw.png")
    plt.close(fig)
    print(f"Kalman example: {rec['name']} {rec['t'][a]:.1f}-{rec['t'][b - 1]:.1f} s, "
          f"barometer-only run {(b - a) * rt.HOP:.1f} s, with Kalman "
          f"{np.char.startswith(preds['kalman'][k][a:b].astype(str), 'stairs').sum() * rt.HOP:.1f} s")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, default=3)
    parser.add_argument("--overview", action="store_true",
                        help="overview.png도 다시 그린다 (임재형이 다듬은 그림을 덮어쓴다)")
    args = parser.parse_args()
    global OVERVIEW
    OVERVIEW = args.overview
    style()
    OUT.mkdir(exist_ok=True)
    stages.setup()
    folders = [(f, True) for f in stages.recording_folders()]
    with Pool(args.jobs, stages.setup) as pool:
        records = [r for r in pool.map(benchmark.load, folders, chunksize=1) if r]
    with Pool(args.jobs, stages.setup, (records,)) as pool:
        models = pool.map(stages.fit, range(len(records)), chunksize=1)
        jobs = [(i, models[i], s) for s in stages.STAGES for i in range(len(records))]
        flat = pool.map(stages.run, jobs, chunksize=1)
    preds = {s: [a for a, _ in flat[k * len(records):(k + 1) * len(records)]] for k, s in enumerate(stages.STAGES)}
    figures(records, models, preds, args.jobs)


if __name__ == "__main__":
    main()
