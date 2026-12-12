#!/usr/bin/env python3
"""허벅지 각도(thigh.py)로 계단을 실시간으로 알아챈다. 지금까지 들어온 값만 보고 0.2초마다 판단한다.

엘리베이터와 정지는 기존 판단기(realtime.Tracker)의 답을 그대로 쓰고, 계단과 걷기만 허벅지 각도로 다시 정한다.
평지 걸음을 READY번 보기 전이나, 폰이 주머니에 서 있지 않을 때(손에 들었을 때)는 기존 판단기의 답을 쓴다.

- 오르기: 허벅지가 평지보다 LIFT도 넘게 들리는 순간 바로 안다
- 내려가기: 허벅지가 뒤로 젖혀졌다가 돌아올 때, 평지보다 BACK도 넘게 덜 젖혀졌으면 안다
- 계단 끝: 평지 걸음이 STAY번 이어지면 끝난 것으로 본다. 그동안 몸이 크게 돌았으면 계단참이므로 기다린다
- 기압 높이가 CHECK초가 지나도 그쪽으로 변하지 않으면 잘못 본 것으로 보고 거둔다

    .venv/bin/python analysis/thigh_live.py 녹화폴더 ...    # 실시간처럼 흘려 넣고 판단이 바뀐 시각을 출력한다
"""

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import realtime as rt
import thigh
from thigh import BACK, FLAT, FS, LIFT

WINDOW = 180.0  # 이만큼(초)의 최근 값으로 허벅지 축과 평지 각도를 구한다. 가장 긴 계단(89초)보다 길어야 평지가 남는다
READY = 5  # 평지 걸음을 이만큼 봐야 기준을 믿는다
NEAR = 12  # 평지 각도는 최근 평지 걸음 이만큼의 중앙값이다
LATE = 2.5  # 기압이 늦으므로, 이보다 최근(초)의 걸음은 평지인지 아직 모른다
UPRIGHT = 0.8  # 걷는 동안 폰의 긴 축이 중력과 이만큼(코사인)은 나란해야 주머니에 서 있는 것이다. 손에 들면 옆으로 눕는다
STAY = 2  # 평지 걸음이 이만큼 이어지면 계단이 끝난 것이다
TURN = 70.0  # 마지막 계단 걸음 뒤로 몸이 이만큼(도) 넘게 돌았으면 계단참이다. 208관의 계단은 층 사이에서 180도 꺾인다
GIVE_UP = 5.5  # 마지막 계단 걸음에서 이만큼(초) 지나면 계단참이 아니라 끝난 것이다
DOUBT = 1.8  # 계단 걸음을 한 번만 봤으면 이만큼(초)만 기다린다. 문 앞에서 멈칫한 걸음도 한 번은 계단처럼 보인다
CHECK, RISE = 5.0, 0.2  # 계단이라고 한 뒤 CHECK초 안에 높이가 RISE(m)는 변해야 한다. 주머니가 눌려 튀는 값에 속지 않게 중앙값으로 잰다
WIDE = 5.0  # 오르는 걸음은 앞뒤로 흔든 폭도 평지보다 이만큼(도) 넘게 넓다
RHYTHM = 1.3  # 들린 뒤 이 시간(초) 안에 젖혀졌다 돌아와야 걸음이다. 더 길면 멈춘 것이다
RETURN = 6.0  # 뒤로 젖혀진 허벅지가 이만큼(도) 돌아오면 다 젖혀졌던 것이다


class Live:
    def __init__(self, model, **kw):
        self.base = rt.Tracker(model, **kw)
        self.data = np.zeros((0, 8))  # 50 Hz로 맞춘 (시각, 위쪽 가속도, 중력 방향 3, 각속도 3)
        self.new = []
        self.tick = None
        self.baro = []  # (시각, 기압 높이)
        self.p0 = None
        self.stair = None  # 지금 오르는 중이면 +1, 내려가는 중이면 -1
        self.since = self.last = 0.0  # 계단이 시작된 시각, 마지막 계단 걸음의 시각
        self.start_height = 0.0
        self.count = 0  # 이번 계단에서 본 계단 걸음 수
        self.blocked = 0.0  # 잘못 본 것을 거둔 뒤, 이 시각까지는 계단이라고 하지 않는다

    def feed(self, rows):
        """realtime.Tracker.feed와 같은 입력과 출력. activity만 고쳐서 돌려준다."""
        out = []
        for row in rows:
            for step in self.base.feed([row]):
                step["activity"] = self._decide(step["t"], step["activity"])
                out.append(step)
            self._store(row)
        return out

    def _store(self, row):
        ns, kind, x = row
        t = (ns - self.base.origin) / 1e9
        if kind == "barometer":
            self.p0 = self.p0 or x
            self.baro.append((t, 44330 * (1 - (x / self.p0) ** 0.190295)))
            return
        tick = int(t * FS)
        if self.tick is not None and tick <= self.tick:
            return
        a, g, w = np.array(x[:3]), np.array(x[3:6]), x[6:9]
        g = g / (np.linalg.norm(g) or 1.0)
        for k in range(tick if self.tick is None else max(self.tick + 1, tick - FS), tick + 1):  # 빠진 칸은 같은 값으로 채운다
            self.new.append((k / FS, a @ g, *g, *w))
        self.tick = tick

    def _height(self, t):
        """각 시각의 기압 높이. 기압이 0.5초 늦으므로 당겨 읽고, 아직 오지 않은 값은 마지막 값으로 둔다."""
        b = np.array(self.baro[-int(WINDOW * 30):])
        b = b[b[:, 0] > t[0] - 5]
        if len(b) < 3:
            return np.zeros(len(t))
        h = np.interp(t + 0.5, b[:, 0], b[:, 1])
        if np.median(np.diff(b[:, 0])) < 0.5:
            h = thigh.mean(np.median(np.lib.stride_tricks.sliding_window_view(
                np.pad(h, FS, mode="edge"), 2 * FS + 1), axis=1), FS)
        return h

    def _decide(self, now, base):
        self.data = np.concatenate([self.data, np.array(self.new).reshape(-1, 8)])[-int(WINDOW * FS):]
        self.new = []
        if len(self.data) < 10 * FS or len(self.baro) < 5:
            return base
        t, up, down, gyro = self.data[:, 0], self.data[:, 1], self.data[:, 2:5], self.data[:, 5:8]
        angle, walking = thigh.thigh_angle(up, down, gyro)
        if walking.sum() < 5 * FS or abs(np.median(down[walking, 1])) < UPRIGHT:
            self.stair = None
            return base
        h = self._height(t)
        s = thigh.strides(t, angle, walking, h)
        flat = s[(np.abs(s[:, 4]) < FLAT) & (s[:, 0] < now - LATE)][-NEAR:]
        if len(flat) < READY:
            return base
        lift, back = np.median(flat[:, 1]), np.median(flat[:, 3])

        moving = bool(walking[-FS // 2:].any()) and now - s[-1, 0] < 2.0
        if base == "elevator":
            self.stair = None
            return base
        sign = self._stair_step(now, t, angle, s, lift, back) if moving and now > self.blocked else 0
        if sign:
            if self.stair != sign:
                self.count = 0
                self.stair, self.since, self.start_height = sign, now, np.median(h[(t > now - 5) & (t < now - 1)])
            if not self.count or now - self.last > 0.6:  # 같은 걸음을 두 번 세지 않는다
                self.count += 1
            self.last = now
        elif self.stair:
            calm = [x for x in s if x[0] > self.last + 0.3 and x[1] - lift <= LIFT and x[0] < now - 0.3]
            after = t > self.last - 0.6
            turned = abs(np.degrees((gyro[after] * down[after]).sum() / FS)) > TURN
            stay, wait = (STAY, GIVE_UP) if self.count > 1 else (1, DOUBT)
            if now - self.last > wait or (len(calm) >= stay and not (turned and self.count > 1)):
                self.stair = None
        if self.stair and now - self.since > CHECK and self.stair * (np.median(h[-3 * FS:]) - self.start_height) < RISE:
            self.stair, self.blocked = None, now + 2.0
        if self.stair:
            return "stairs_up" if self.stair > 0 else "stairs_down"
        if base.startswith("stairs"):  # 기압이 늦게 따라와 남은 계단이다
            return "walk"
        return "walk" if moving and base == "idle" and now - s[-1, 0] < 1.5 else base

    def _stair_step(self, now, t, angle, s, lift, back):
        """방금 계단 걸음을 봤으면 그 방향, 아니면 0."""
        recent = angle[-int(0.3 * FS):].max()
        before = angle[(t > now - 0.9) & (t <= now - 0.2)]  # 바로 앞에서 젖혀진 것만 본다
        # 내려갈 때도 무릎이 크게 들릴 수 있지만, 그때는 뒤로 젖혀지지 않아 앞뒤로 흔든 폭이 좁다
        if recent - lift > LIFT and len(before) and recent - before.min() > lift - back + WIDE:
            return 1
        after = angle[t > s[-1, 0]]
        if now - s[-1, 0] < RHYTHM and len(after) and after[-1] - after.min() > RETURN and after.min() - back > BACK:
            if self.stair == 1 and now - self.last < 2.0:
                return 0  # 오르는 중에 한 번 덜 젖혀진 것으로는 방향을 바꾸지 않는다
            return -1
        return 0


def main():
    if len(sys.argv) < 2:
        print(__doc__)
    for folder in map(Path, sys.argv[1:]):
        steps = Live(rt.Model.load()).feed(rt.read_rows(folder))
        print(folder.name)
        last = None
        for x in steps:
            if x["activity"] != last:
                last = x["activity"]
                print(f"  {x['t']:6.1f}초  {last}")


if __name__ == "__main__":
    main()
