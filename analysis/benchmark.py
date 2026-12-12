#!/usr/bin/env python3
"""판단기(realtime.py)를 저장소의 모든 녹화로 채점하는 벤치마크. 화면에 출력만 하고 파일은 만들거나 바꾸지 않는다.

    .venv/bin/python analysis/benchmark.py                  # 아래 시험을 모두
    .venv/bin/python analysis/benchmark.py rides stairs     # 골라서
    .venv/bin/python analysis/benchmark.py --tracker 다른/realtime.py    # 고친 사본을 같은 방법으로 채점

시험
- accuracy  라벨 녹화로 전체·동작별 정확도와, 바뀐 동작을 알아채는 시간
- rides     엘리베이터 출발을 알아채는 시간, 놓침, 잘못 울림
- stairs    계단 오르기를 알아채는 시간, 놓침, 잘못 알림 (안드로이드)
- walk      걷기와 정지 구별. 팀원의 규칙(analysis_walk-idle)과 비교한다
- drift     수직 가속도에 일정한 편향을 더했을 때
- long      녹화를 이어 붙여 오래 쓰면서 편향이 서서히 커질 때 (가장 오래 걸린다)

채점 규칙
- 라벨 녹화는 그 녹화를 빼고 학습한 모델로, 라벨 없는 녹화는 라벨 녹화 전체로 학습한 모델로 판단한다.
- '엘리베이터'는 움직이는 동안과 도착 뒤 2초다 (realtime.only_moving). 타서 기다리는 시간은 '정지'다.
- 엘리베이터와 계단의 실제 시각은 녹화를 다 보고 가속도와 기압으로 정한다. 손으로 누른 안드로이드 계단 라벨은 1~2초 늦다.
- 평소와 다르게 걸은 구간(EXCLUDE)은 학습과 채점에서 뺀다.
"""

import argparse
import copy
import importlib.util
import math
import os
import sys
import time
from multiprocessing import Pool
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
EXCLUDE = {"20261212-162106-app": (175.5, 243.5)}  # {녹화: (시작 초, 끝 초)}
SKIP = 5.0  # 녹화의 처음과 끝 이 시간(초) 안에 시작한 계단은 시작을 알 수 없어 빼고 센다
BIASES = (0.0, 0.06, -0.06, 0.15, -0.15)  # drift 시험에서 더하는 편향(m/s²). 녹화에서 추정한 편향은 보통 -0.05, 가장 커도 -0.13이다
WARM = 1200.0  # long 시험에서 편향이 끝까지 커지는 데 걸리는 시간(초)
GROWTH = (0.0, 0.15, -0.15, -0.3)  # long 시험에서 WARM초 동안 커지는 편향(m/s²)
rt = wi = None  # realtime.py와 walking_idle.py. 작업 프로세스마다 setup()이 채운다


def setup(tracker, shared=None):
    global rt, wi, DATA
    sys.dont_write_bytecode = True
    for name, path in (("realtime", tracker), ("walking_idle", HERE.parent / "analysis_walk-idle" / "walking_idle.py")):
        spec = importlib.util.spec_from_file_location(name, path)
        module = sys.modules[name] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    rt, wi = sys.modules["realtime"], sys.modules["walking_idle"]
    # 다른 폴더의 realtime.py를 재더라도 녹화는 이 저장소의 것을 쓴다
    rt.MEASUREMENT = HERE.parent / "estimator" / "measurement"
    DATA = shared


# ---------------------------------------------------------------- 녹화


def unlabeled_folders():
    """라벨 없는 녹화. 같은 녹화가 두 폴더에 있으면 하나만 쓴다."""
    def first(folder):
        with (folder / "motion.csv").open(encoding="utf-8-sig") as f:
            next(f)
            return next(f, "").split(",")[0]

    seen, out = {first(f) for f in rt.labeled_folders()}, []
    for folder in sorted(p.parent for p in rt.MEASUREMENT.rglob("motion.csv")):
        if (key := first(folder)) not in seen:
            seen.add(key)
            out.append(folder)
    return out


def load(job):
    """녹화 하나를 읽고 엘리베이터와 계단의 실제 시각을 정한다."""
    folder, labeled = job
    if labeled:
        r = rt.collect(folder)
        if r["name"] in EXCLUDE:
            a, b = EXCLUDE[r["name"]]
            r["truth"][(r["t"] > a) & (r["t"] < b)] = ""
    else:
        rows = rt.read_rows(folder)
        if len(rows) < 2000 or not any(kind == "barometer" for _, kind, _ in rows):
            return None
        r = {"name": folder.name, "android": not folder.name.endswith("-app"), "rows": rows}
    r.update(labeled=labeled, rides=rt.actual_rides(r["rows"]), climbs=actual_stairs(r["rows"]))
    return r


def biased(rows, bias):
    """위쪽 가속도에 bias(t) m/s²를 더한다. t는 녹화를 시작하고 지난 시간(초)."""
    origin, out = rows[0][0], []
    for ns, kind, x in rows:
        if kind == "motion":
            g = x[3:6]
            size = math.sqrt(sum(a * a for a in g)) or 1.0
            b = bias((ns - origin) / 1e9) / size
            x = (x[0] + b * g[0], x[1] + b * g[1], x[2] + b * g[2]) + x[3:]
        out.append((ns, kind, x))
    return out


def joined(parts):
    """녹화들을 시각과 기압이 끊기지 않게 잇는다. (센서 값 목록, 녹화마다 시작한 초)."""
    out, starts, offset, last = [], [], 0, None
    for rows in parts:
        origin = rows[0][0]
        first = next(x for _, kind, x in rows if kind == "barometer")
        scale = 1.0 if last is None else last / first
        starts.append(offset / 1e9)
        for ns, kind, x in rows:
            if kind == "barometer":
                x = last = x * scale
            out.append((offset + ns - origin, kind, x))
        offset = out[-1][0] + 10_000_000
    return out, starts


# ---------------------------------------------------------------- 계단의 실제 시각 (기압, 녹화 전체를 본다)


def actual_stairs(rows, rate=0.12, rise=1.2, gap=8.0):
    """계단 구간 [(시작 초, 끝 초, 방향, 높이 m)]. 정답과 채점에만 쓴다.

    걸으면서 높이가 초당 rate m 넘게 변하는 곳을 찾고, 시작과 끝은 꺾인 직선을 맞춰 정한다.
    """
    from numpy.lib.stride_tricks import sliding_window_view
    fs = int(rt.FS)

    def wide(x, n):
        return sliding_window_view(np.pad(x, (n // 2, n - 1 - n // 2), mode="edge"), n)

    origin = rows[0][0]
    motion = np.array([((ns - origin) / 1e9, *x[:6]) for ns, kind, x in rows if kind == "motion"])
    baro = np.array([((ns - origin) / 1e9, x) for ns, kind, x in rows if kind == "barometer"])
    t, gravity = np.arange(0, motion[-1, 0], 1 / fs), motion[:, 4:7]
    up = np.interp(t, motion[:, 0], (motion[:, 1:4] * gravity).sum(1) / np.linalg.norm(gravity, axis=1))
    slow = np.median(np.diff(baro[:, 0])) > 0.5
    height = 44330 * (1 - (baro[:, 1] / np.median(baro[:10, 1])) ** 0.190295)
    height = np.interp(t + (1.1 if slow else 0.5), baro[:, 0], height)
    if not slow:  # 주머니에서 눌려 튄 기압을 없앤다
        height = np.median(wide(height, 2 * fs), axis=1)
    height = wide(height, fs).mean(1)
    shake = np.sqrt(wide((up - wide(up, fs).mean(1)) ** 2, 2 * fs).mean(1))
    speed = np.zeros_like(height)
    speed[2 * fs:-2 * fs] = (height[4 * fs:] - height[:-4 * fs]) / 4

    def corner(lo, hi, start):
        """lo~hi에서 평평하다가 기울기 시작하는(또는 기울다가 평평해지는) 시각"""
        k = (t >= lo) & (t <= hi)
        x, y, best = t[k][::5], height[k][::5], (np.inf, lo)
        for c in np.arange(lo + 1, hi - 1, 0.1):
            A = np.stack([np.ones_like(x), np.maximum(x - c, 0) if start else np.minimum(x - c, 0)], 1)
            error = ((A @ np.linalg.lstsq(A, y, rcond=None)[0] - y) ** 2).sum()
            best = min(best, (error, c))
        return float(best[1])

    found = []
    for sign in (1, -1):
        on = (sign * speed > rate) & (sign * speed < 0.6) & (shake > 0.5)
        flights = []
        for i, j in spans(on):
            if flights and t[i] - flights[-1][1] <= rt.LANDING:
                flights[-1][1] = t[j - 1]
            else:
                flights.append([t[i], t[j - 1]])
        for a, b in flights:
            climbed = sign * (np.interp(b + 1, t, height) - np.interp(a - 1, t, height))
            if climbed >= rise and b - a >= 3:
                start = corner(max(0, a - 5), min(a + 4, b), True) if a > 3 else a
                stop = corner(max(b - 4, a), min(t[-1], b + 5), False) if t[-1] - b > 3 else b
                found.append((float(start), float(stop), sign, float(climbed)))
    out = []
    for a, b, sign, climbed in sorted(found):  # 계단참에서 잠깐 걸은 것은 한 번의 계단으로 잇는다
        if out and out[-1][2] == sign and a - out[-1][1] <= gap:
            out[-1] = (out[-1][0], b, sign, out[-1][3] + climbed)
        else:
            out.append((a, b, sign, climbed))
    return out


def spans(on):
    """참인 구간 [(시작 번호, 끝 번호+1)]"""
    edges = np.flatnonzero(np.diff(np.r_[0, on.astype(int), 0]))
    return list(zip(edges[::2], edges[1::2]))


# ---------------------------------------------------------------- 판단


def watch(rows, model, rule=None):
    """실시간처럼 판단한다. {t, activity, starts: 출발을 찾은 [(초, 방향)], quiet: 걷지 않아서 출발을 찾던 시각들}"""
    starts, quiet = [], []

    class Ride(rt.Ride):
        def __call__(self, t, up, square):
            before = self.sign
            super().__call__(t, up, square)
            if self.sign and not before:
                starts.append((t, self.sign))
            if not before and len(self.recent) >= rt.FS \
                    and sum(q for _, q in self.recent) / len(self.recent) <= rt.RIDE_SHAKE ** 2:
                quiet.append(t)

    if rule is not None:  # 걷고 있을 확률을 팀원의 규칙이 낸 답으로 바꾼다
        base, model = model, copy.copy(model)

        def predict(X):
            p = base.predict(X).copy()
            std = rule["std"][np.clip(np.searchsorted(rule["t"], tracker.next_t - 1e-6), 0, len(rule["t"]) - 1)]
            walking = 1 / (1 + math.exp(-6 * (math.log(std + 0.05) - math.log(0.65))))
            p[0, :2] *= walking / p[0, :2].sum()
            p[0, 2:] *= (1 - walking) / p[0, 2:].sum()
            return p

        model.predict = predict
    tracker = rt.Tracker(model)
    tracker.ride = Ride()
    steps = tracker.feed(rows)
    return {"t": np.array([s["t"] for s in steps]), "activity": np.array([s["activity"] for s in steps]),
            "starts": starts, "quiet": np.array(quiet)}


def stepping(names):
    """'걷고 있나'를 묻는 특징을 바꾼다."""
    rt.STEPPING = names
    rt.Model.QUESTIONS = {**rt.Model.QUESTIONS, "stepping": names}


def fit(job):
    """번호 i인 녹화를 빼고 학습한다. None이면 라벨 녹화를 모두 쓴다."""
    i, names = job
    stepping(names)
    return rt.train([r for j, r in enumerate(DATA) if r["labeled"] and j != i])


def judge(job):
    i, model, names, bias, rule = job
    stepping(names)
    r = DATA[i]
    rows = biased(r["rows"], lambda t: bias) if bias else r["rows"]
    return watch(rows, model, team(r) if rule else None)


class Bench:
    def __init__(self, tracker, jobs, slow_baro_ascent=False):
        self.slow_baro_ascent = slow_baro_ascent
        setup(tracker)
        self.tracker, self.jobs, self.models, self.cache = tracker, jobs, {}, {}
        folders = [(f, True) for f in rt.labeled_folders()] + [(f, False) for f in unlabeled_folders()]
        with Pool(jobs, setup, (tracker,)) as pool:
            self.data = [r for r in pool.map(load, folders, chunksize=1) if r]
        self.labeled = [i for i, r in enumerate(self.data) if r["labeled"]]
        self.names = rt.STEPPING
        self.pool = Pool(jobs, setup, (tracker, self.data))

    def play(self, names=None, bias=0.0, rule=False, only=None):
        """녹화마다 watch()의 결과. 같은 조건은 한 번만 계산한다."""
        names = names or self.names
        if names not in self.models:
            jobs = self.labeled + [None]
            self.models[names] = dict(zip(jobs, self.pool.map(fit, [(i, names) for i in jobs], chunksize=1)))
            if self.slow_baro_ascent:
                from dataclasses import replace
                for model in self.models[names].values():
                    model.config = replace(model.config, slow_baro_ascent=True)
        models, which = self.models[names], self.labeled if only == "labeled" else range(len(self.data))
        todo = [i for i in which if (names, bias, rule, i) not in self.cache]
        jobs = [(i, models.get(i, models[None]), names, bias, rule) for i in todo]
        for i, played in zip(todo, self.pool.map(judge, jobs, chunksize=1)):
            self.cache[names, bias, rule, i] = played
        return [self.cache[names, bias, rule, i] for i in which]

    def scored(self, **kw):
        records = [self.data[i] for i in self.labeled]
        return records, [p["activity"] for p in self.play(only="labeled", **kw)]


# ---------------------------------------------------------------- 시험


def middle(x, digits=1):
    x = np.array(x, float)
    return "-" if np.isnan(x).all() else f"{np.nanmedian(x):.{digits}f}초"


def accuracy(bench):
    records, preds = bench.scored()
    for name, pick in (("전체", (True, False)), ("안드로이드", (True,)), ("아이폰", (False,))):
        pairs = [(r, p) for r, p in zip(records, preds) if r["android"] in pick]
        acc, balanced, recall, _ = rt.score(*zip(*pairs))
        print(f"  {name} {len(pairs)}개: 정확도 {acc:.1%}, 동작별 평균 {balanced:.1%} | "
              + ", ".join(f"{o} {x:.0%}" for o, x in zip(rt.OUTPUTS, recall)))
    late = np.array([d for _, _, d in rt.delays(records, preds)])
    print(f"  바뀐 동작을 알아채는 시간: 중앙값 {middle(late)}, 못 알아챈 것 {np.isnan(late).sum()}/{len(late)}번")


def ride_marks(rides, played):
    """(검출기가 찾은 시간들, 화면에 나온 시간들, 반대 방향으로 울린 횟수, 잘못 울린 횟수, 이동 없이 찾던 초)"""
    t, riding = played["t"], played["activity"] == "elevator"
    found, shown, wrong = [], [], 0
    for a, b, sign in rides:
        near = [(x, s) for x, s in played["starts"] if a - 1 < x < b + 3]
        found.append(next((x - a for x, s in near if s == sign and x < b), np.nan))
        shown.append(next(iter(t[(t > a - 1) & (t < b) & riding] - a), np.nan))
        wrong += sum(s != sign for _, s in near)
    false = sum(not any(a - 1 < x < b + 3 for a, b, _ in rides) for x, _ in played["starts"])
    quiet = played["quiet"]
    for a, b, _ in rides:
        quiet = quiet[(quiet < a - 1) | (quiet > b + 3)]
    return found, shown, wrong, false, len(quiet) / rt.FS


def rides(bench):
    for name, pick in (("전체", (True, False)), ("안드로이드", (True,)), ("아이폰", (False,))):
        pairs = [(r, p) for r, p in zip(bench.data, bench.play()) if r["android"] in pick]
        found, shown, wrong, false, quiet = zip(*(ride_marks(r["rides"], p) for r, p in pairs))
        found, shown = np.concatenate(found), np.concatenate(shown)
        print(f"  {name} 녹화 {len(pairs)}개({sum(p['t'][-1] for _, p in pairs) / 60:.0f}분): 가속도로 찾은 출발 "
              f"{np.sum(~np.isnan(found))}/{len(found)}번, 중앙값 {middle(found)} | 화면에 나올 때까지 {middle(shown)} | "
              f"반대 방향 {sum(wrong)}번, 잘못 울림 {sum(false)}번 (이동 없이 걷지 않던 {sum(quiet) / 60:.1f}분 동안)")


def stairs(bench):
    late, ends, false, wrong, flat = [], [], 0, 0.0, 0.0
    for r, p in zip(bench.data, bench.play()):
        if not r["android"]:
            continue  # 주머니에 넣고 계단을 오른 아이폰 녹화가 아직 없다
        t, up = p["t"], p["activity"] == "stairs_up"
        climbs = [(a, b) for a, b, sign, _ in r["climbs"] if sign > 0]
        for a, b, sign, height in r["climbs"]:
            if sign > 0 and height >= 2.5 and a >= SKIP:  # 한 층 가까이 오른 것만
                late.append(lasting(t, up, a - 2, b) - a)
                if t[-1] - b > 6:
                    ends.append(lasting(t, ~up, b - 3, b + 15) - b)
        for i, j in spans(up):
            false += SKIP <= t[i] < t[-1] - SKIP and not any(a - 2 <= t[i] <= b + 3 for a, b in climbs)
        level = (t >= SKIP) & (t < t[-1] - SKIP)
        for a, b, *_ in r["climbs"]:
            level &= (t < a) | (t > b + 3)
        for a, b, _ in r["rides"]:
            level &= (t < a) | (t > b + rt.DOOR)
        flat += level.sum() * rt.HOP
        wrong += (level & (p["activity"] == "stairs_down")).sum() * rt.HOP
    print(f"  안드로이드에서 오른 {len(late)}번: 알아채는 시간 중앙값 {middle(late)}, 놓침 {np.isnan(late).sum()}번, "
          f"끝난 것을 알아채는 시간 {middle(ends)}")
    print(f"  오르지 않는데 '계단 오르기'라고 한 횟수 {false}번 | 평지 {flat:.0f}초 가운데 '계단 내려가기'라고 한 시간 {wrong:.0f}초")


def lasting(t, on, lo, hi, hold=5):
    """lo~hi에서 on이 hold칸(1초) 이어지기 시작하는 시각"""
    k = np.flatnonzero((t >= lo) & (t <= hi))
    return next((t[k[i]] for i in range(len(k) - hold + 1) if on[k[i:i + hold]].all()), np.nan)


def team(r):
    """팀원의 걷기·정지 규칙을 우리 판단 시각에 맞춰 돌린다. {t, label, std}"""
    detector, out, last = wi.WalkIdleDetector(), [], None
    for ns, kind, x in r["rows"]:
        if kind == "motion" and (last is None or ns > last):
            out += detector.feed(ns, x[:3], x[3:6])
            last = ns
    at = np.array([(p.time - r["rows"][0][0]) / 1e9 for p in out])
    k = np.searchsorted(at, r["t"] + 1e-6) - 1  # 그때까지 나온 마지막 답. 첫 1.5초는 답이 없어 정지로 본다
    label = np.array([p.label for p in out])[np.maximum(k, 0)]
    std = np.array([p.vertical_std_m_s2 for p in out])[np.maximum(k, 0)]
    return {"t": r["t"], "label": np.where(k < 0, "idle", label), "std": np.where(k < 0, 0.0, std)}


def walk(bench):
    records, now = bench.scored()
    rule = [team(r)["label"] for r in records]
    truth = np.concatenate([r["truth"] for r in records])
    for name, preds in (("우리 판단기", now), ("팀원의 규칙", rule)):
        p = np.concatenate(preds)
        print(f"  {name}: 걷기를 '정지'라고 하지 않은 비율 {np.mean(p[truth == 'walk'] != 'idle'):.0%}, "
              f"정지를 맞힌 비율 {np.mean(p[truth == 'idle'] == 'idle'):.0%}")
    print("  걷기 판단을 바꾸면:")
    for name, kw in ((f"지금 (특징 {len(bench.names)}개)", {}), ("팀원의 규칙으로 대신함", {"rule": True})):
        records, preds = bench.scored(**kw)
        acc, balanced, recall, mat = rt.score(records, preds)
        starts = sum(np.sum((r["truth"] == "walk") & (p == "idle") & (r["t"] >= a) & (r["t"] < a + 5)) * rt.HOP
                     for r, p in zip(records, preds) for label, a, _ in r["segments"] if label == "walk")
        print(f"    {name}: 정확도 {acc:.1%}, 동작별 평균 {balanced:.1%} | 걷기 {recall[0]:.0%}, 정지 {recall[4]:.0%} | "
              f"걷기를 '정지'라고 한 {mat[0, 4]:.0f}초 중 걷기 시작하고 5초 안이 {starts:.0f}초")


def drift(bench):
    for bias in BIASES:
        marks = [ride_marks(r["rides"], p) for r, p in zip(bench.data, bench.play(bias=bias))]
        found = np.concatenate([m[0] for m in marks])
        acc = rt.score(*bench.scored(bias=bias))[0]
        print(f"  편향 {bias:+.2f}: 찾은 출발 {np.sum(~np.isnan(found))}/{len(found)}번, 중앙값 {middle(found)}, "
              f"반대 방향 {sum(m[2] for m in marks)}번, 잘못 울림 {sum(m[3] for m in marks)}번 | 정확도 {acc:.1%}")


def marathon(job):
    """한 기종의 녹화를 모두 이어 붙여 한 번에 판단한다."""
    android, seed, growth, model = job
    records = [r for r in DATA if r["android"] == android]
    minutes = sum(r["rows"][-1][0] - r["rows"][0][0] for r in records) / 6e10
    records = records * math.ceil(25 / minutes)  # 짧으면 되풀이해 25분을 넘긴다
    records = [records[i] for i in np.random.default_rng(seed).permutation(len(records))]
    rows, starts = joined([r["rows"] for r in records])
    real = [(s + a, s + b, sign) for s, r in zip(starts, records) for a, b, sign in r["rides"]]
    return ride_marks(real, watch(biased(rows, lambda t: growth * min(1.0, t / WARM)), model)), rows[-1][0] / 6e10


def tired(job):
    """같은 기종의 다른 녹화를 WARM초 동안 들려준 뒤 이 녹화를 판단한다."""
    i, growth, model = job
    here = DATA[i]
    others = [r for j, r in enumerate(DATA) if j != i and r["android"] == here["android"]]
    order, parts, seconds = np.random.default_rng(i).permutation(len(others)), [], 0.0
    while seconds < WARM:
        rows = others[order[len(parts) % len(order)]]["rows"]
        parts.append(rows)
        seconds += (rows[-1][0] - rows[0][0]) / 1e9
    rows, starts = joined(parts + [here["rows"]])
    played = watch(biased(rows, lambda t: growth * min(1.0, t / WARM)), model)
    k = np.searchsorted(played["t"], starts[-1] + here["t"] - 1e-6)
    return played["activity"][np.minimum(k, len(played["t"]) - 1)]


def long(bench):
    bench.play(only="labeled")
    models = bench.models[bench.names]
    records = [bench.data[i] for i in bench.labeled]
    for growth in GROWTH:
        print(f"  {WARM / 60:.0f}분 동안 {growth:+.2f}까지 커지는 편향")
        for name, android in (("안드로이드", True), ("아이폰", False)):
            # 이어 붙인 녹화에는 라벨 녹화도 있으므로, 출발 검출만 보고 정확도는 아래에서 따로 잰다
            runs = bench.pool.map(marathon, [(android, seed, growth, models[None]) for seed in range(4)], chunksize=1)
            found = np.concatenate([m[0] for m, _ in runs])
            print(f"    {name} {runs[0][1]:.0f}분을 순서를 바꿔 4번: 찾은 출발 {np.mean(~np.isnan(found)):.0%}, "
                  f"잘못 울림 한 번에 평균 {np.mean([m[3] for m, _ in runs]):.0f}번")
        preds = bench.pool.map(tired, [(i, growth, models[i]) for i in bench.labeled], chunksize=1)
        print(f"    {WARM / 60:.0f}분 쓴 뒤의 정확도 {rt.score(records, preds)[0]:.1%}")


TESTS = {"accuracy": ("정확도", accuracy), "rides": ("엘리베이터", rides), "stairs": ("계단 오르기", stairs),
         "walk": ("걷기와 정지", walk), "drift": ("일정한 편향", drift), "long": ("오래 쓸 때", long)}


def main():
    parser = argparse.ArgumentParser(description="판단기를 저장소의 모든 녹화로 채점한다.")
    parser.add_argument("tests", nargs="*", metavar="시험", help=f"{', '.join(TESTS)} (기본: 모두)")
    parser.add_argument("--tracker", type=Path, default=HERE / "realtime.py", help="채점할 realtime.py")
    parser.add_argument("--jobs", type=int, default=os.cpu_count(), help="한꺼번에 쓸 프로세스 수")
    parser.add_argument("--slow-baro-ascent", action="store_true", help="저주기 기압계 상승 보정 실험")
    args = parser.parse_args()
    if unknown := [t for t in args.tests if t not in TESTS]:
        parser.error(f"모르는 시험: {', '.join(unknown)}")
    bench = Bench(args.tracker.resolve(), args.jobs, args.slow_baro_ascent)
    if args.slow_baro_ascent:
        print("저주기 기압계 상승 보정 사용")
    print(f"녹화 {len(bench.data)}개 (라벨 {len(bench.labeled)}개), {args.tracker}")
    for name in args.tests or TESTS:
        title, test = TESTS[name]
        begin = time.time()
        print(f"\n[{name}] {title}", flush=True)
        test(bench)
        print(f"  ({time.time() - begin:.0f}초 걸림)", flush=True)
    bench.pool.close()


if __name__ == "__main__":
    main()
