#!/usr/bin/env python3
"""주머니 속 폰의 기울기로 허벅지 각도를 재서 걷기·계단 오르기·계단 내려가기·엘리베이터·정지를 가른다.

폰을 주머니에 넣으면 폰은 허벅지와 함께 움직인다. 평지를 걸을 때와 비교하면
- 계단을 오를 때: 발을 윗단에 올리느라 허벅지가 앞으로 약 17도 더 들린다 (LIFT)
- 계단을 내려갈 때: 몸이 앞발보다 뒤에 남아 허벅지가 뒤로 약 15도 덜 젖혀진다 (BACK)

학습한 모델이 없고 기준값은 아래 상수뿐이다. 평지 각도는 폰이 주머니에서 조금씩 미끄러지면 달라지므로,
기압 높이가 변하지 않을 때의 걸음에서 그때그때 배운다.

녹화를 끝까지 보고 판단한다(실시간이 아니다). 폰을 손에 들면 쓸 수 없다.

    .venv/bin/python analysis/thigh.py 녹화폴더 ...    # 판단한 구간과 라벨에 맞은 비율을 출력한다. 파일은 만들지 않는다
"""

import sys
from pathlib import Path

import numpy as np
from scipy.signal import butter, filtfilt, find_peaks

sys.path.insert(0, str(Path(__file__).resolve().parent))
import realtime as rt

FS = 50  # 센서 값을 이 주기로 고르게 맞춘다(Hz)
LIFT = 8.5  # 평지보다 이만큼(도) 넘게 더 들리면 오르는 걸음이다. 실제 차이 17도의 절반
BACK = 7.5  # 평지보다 이만큼(도) 넘게 덜 젖혀지면 내려가는 걸음이다. 실제 차이 15도의 절반
FLAT = 0.05  # 높이가 이보다 느리게(m/s) 변하면 평지로 보고 평지 각도를 배운다
NEAR = 12  # 평지 각도는 시간상 가까운 평지 걸음 이만큼의 중앙값이다
LANDING = 7.0  # 같은 방향의 계단 걸음 사이가 이보다 짧으면(초) 계단참으로 보고 잇는다
RISE = 0.15  # 계단 구간의 높이가 그 방향으로 이만큼(m)은 변해야 한다. 계단 한 단이 약 0.17 m다
# 첫 계단 걸음의 이만큼(걸음 주기) 전부터, 마지막 계단 걸음의 이만큼 뒤까지가 계단이다. 폰이 없는 쪽 발이 먼저 시작하거나
# 나중에 끝날 수 있어서다. 오를 때는 발을 올린 뒤 몸까지 올라와야 끝나므로 더 길다
AROUND = {"stairs_up": (0.7, 1.2), "stairs_down": (0.65, 0.85)}
PAUSE = 6.0  # 걸음이 이보다 오래(초) 없으면 정지다
FEW = 3  # 이어진 걸음이 이보다 적으면 걷기가 아니다 (폰을 주머니에 넣는 동작 등)


def read(rows):
    """50 Hz로 맞춘 시각, 위쪽 가속도, 중력 방향, 각속도와 기압 높이."""
    origin = rows[0][0]
    motion = np.array([((n - origin) / 1e9, *x[:9]) for n, kind, x in rows if kind == "motion"])
    baro = np.array([((n - origin) / 1e9, x) for n, kind, x in rows if kind == "barometer"])
    t = np.arange(motion[0, 0], motion[-1, 0], 1 / FS)
    x = np.stack([np.interp(t, motion[:, 0], motion[:, i]) for i in range(1, 10)], 1)
    down = x[:, 3:6] / np.linalg.norm(x[:, 3:6], axis=1, keepdims=True)
    height = 44330 * (1 - (baro[:, 1] / np.median(baro[:5, 1])) ** 0.190295)
    slow = np.median(np.diff(baro[:, 0])) > 0.5  # 아이폰은 1초마다 다듬은 값을 준다
    h = np.interp(t + 0.5, baro[:, 0], height)  # 기압은 약 0.5초 늦게 따라온다
    if not slow:  # 안드로이드는 주머니가 눌릴 때마다 튀므로 중앙값으로 거른다
        pad = np.pad(h, FS, mode="edge")
        h = np.median(np.lib.stride_tricks.sliding_window_view(pad, 2 * FS + 1), axis=1)
        h = mean(h, FS)
    return t, (x[:, :3] * down).sum(1), down, x[:, 6:9], h


def mean(x, n):
    return np.convolve(np.pad(x, (n // 2, n - 1 - n // 2), mode="edge"), np.ones(n) / n, "valid")


def low(x, cut):
    return filtfilt(*butter(2, cut / (FS / 2)), x, axis=0)


def thigh_angle(up, down, gyro):
    """허벅지 각도(도, 앞으로 들리면 +)와 걷는 중인지."""
    walking = np.sqrt(mean((up - up.mean()) ** 2, 2 * FS)) > 1.0
    if walking.sum() < 5 * FS:
        return np.zeros(len(up)), walking
    # 걷는 동안 폰이 가장 많이 도는 축이 허벅지가 흔들리는 축이다
    turn = low(gyro, 4)
    turn -= (turn * down).sum(1, keepdims=True) * down
    axis = np.linalg.eigh(np.cov(turn[walking].T))[1][:, -1]
    front = np.median(down[walking], 0)
    front -= axis * (front @ axis)
    front /= np.linalg.norm(front)
    side = np.cross(axis, front)
    angle = low(np.degrees(np.unwrap(np.arctan2(down @ side, down @ front))), 5)
    # 폰을 어느 쪽으로 넣었는지 모르므로 부호를 정한다. 폰을 넣은 다리는 앞으로 들린 쪽에서 땅을 디뎌 충격이 크다
    hit = np.abs(filtfilt(*butter(2, [8 / (FS / 2), 20 / (FS / 2)], "band"), up))
    swing = angle - mean(angle, 3 * FS)
    top, bottom = np.percentile(swing[walking], (75, 25))
    if hit[walking & (swing > top)].mean() < hit[walking & (swing < bottom)].mean():
        angle = -angle
    return angle, walking


def strides(t, angle, walking, h):
    """폰을 넣은 다리의 걸음마다 (들린 시각, 들린 각도, 젖혀진 시각, 젖혀진 각도, 높이 변화 속도)."""
    tops = find_peaks(angle, distance=int(0.6 * FS), prominence=10)[0]
    tops = [i for i in tops if walking[i]]
    out = []
    for k, i in enumerate(tops):
        end = tops[k + 1] if k + 1 < len(tops) and tops[k + 1] - i < 2 * FS else min(i + int(1.2 * FS), len(t) - 1)
        j = i + int(np.argmin(angle[i:end + 1]))
        a, b = max(0, i - int(1.2 * FS)), min(len(t) - 1, i + int(1.2 * FS))
        out.append((t[i], angle[i], t[j], angle[j], (h[b] - h[a]) / (t[b] - t[a])))
    return np.array(out).reshape(-1, 5)


def flat_level(s, column):
    """걸음마다, 시간상 가까운 평지 걸음의 각도."""
    flat = np.abs(s[:, 4]) < FLAT
    if flat.sum() < 3:  # 평지 걸음이 없으면 높이가 가장 느리게 변한 걸음으로 대신한다
        flat = np.abs(s[:, 4]) <= np.sort(np.abs(s[:, 4]))[min(2, len(s) - 1)]
    times, values = s[flat, 0], s[flat, column]
    return np.array([np.median(values[np.argsort(np.abs(times - x))[:NEAR]]) for x in s[:, 0]])


def climbs(s, t, h):
    """계단 구간 [(동작, 시작, 끝)]."""
    period = np.median(np.diff(s[:, 0]))
    found = []
    for name, sign, when, on in (
            ("stairs_up", 1, 0, s[:, 1] - flat_level(s, 1) > LIFT),
            ("stairs_down", -1, 2, s[:, 3] - flat_level(s, 3) > BACK)):
        runs = []
        for x in s[on & (sign * s[:, 4] > 0), when]:
            if runs and x - runs[-1][1] <= LANDING:
                runs[-1][1] = x
            else:
                runs.append([x, x])
        for a, b in runs:
            a, b = a - AROUND[name][0] * period, b + AROUND[name][1] * period
            if sign * (np.interp(b + 1, t, h) - np.interp(a - 1, t, h)) >= RISE and b - a > 1.5 * period:
                found.append([name, a, b])
    found.sort(key=lambda x: x[1])
    for one, two in zip(found, found[1:]):
        if two[1] < one[2] + 2 * period:  # 사이가 두 걸음도 안 되면 걷지 않고 바로 이어 간 것이다
            one[2] = two[1] = (one[2] + two[1]) / 2
    return found


def decide(rows):
    """녹화 하나의 동작 구간 [(동작, 시작, 끝)]."""
    t, up, down, gyro, h = read(rows)
    angle, walking = thigh_angle(up, down, gyro)
    s = strides(t, angle, walking, h)
    if len(s) < 3:
        s = np.empty((0, 5))
    label = np.full(len(t), "idle", dtype="<U12")
    gaps = np.flatnonzero(np.diff(s[:, 0]) > PAUSE)
    for a, b in zip(np.r_[0, gaps + 1], np.r_[gaps, len(s) - 1]):
        if b - a + 1 >= FEW:
            label[(t >= s[a, 0] - 1.0) & (t <= s[b, 2] + 1.0)] = "walk"
    if len(s):
        for name, a, b in climbs(s, t, h):
            label[(t >= a) & (t < b)] = name
    for a, b, _ in rt.actual_rides(rows):
        label[(t >= a) & (t < b + rt.DOOR)] = "elevator"
    cut = np.flatnonzero(np.r_[True, label[1:] != label[:-1]])
    return [(str(label[i]), float(t[i]), float(t[j - 1] + 1 / FS)) for i, j in zip(cut, np.r_[cut[1:], len(t)])]


def main():
    folders = [Path(p) for p in sys.argv[1:]]
    if not folders:
        print(__doc__)
        return
    for folder in folders:
        rows = rt.read_rows(folder)
        found = decide(rows)
        print(folder.name)
        for name, a, b in found:
            print(f"  {a:6.1f} ~ {b:6.1f}초  {name}")
        if not (folder / "label.csv").exists():
            continue
        r = rt.collect(folder)
        pred = rt.truth_at(found, r["t"])
        print(f"  라벨과 비교: 정확도 {rt.score([r], [pred])[0] * 100:.1f}%, "
              f"라벨을 누른 순간의 앞뒤 1초를 빼면 {rt.score([r], [pred], 1.0)[0] * 100:.1f}%")


if __name__ == "__main__":
    main()
