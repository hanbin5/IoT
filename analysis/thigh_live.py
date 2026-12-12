#!/usr/bin/env python3
"""허벅지 각도(thigh.py)로 계단을 실시간으로 알아챈다. 지금까지 들어온 값만 보고 0.2초마다 판단한다.

엘리베이터와 층은 기존 판단기(realtime.Tracker)의 답을 그대로 쓰고, 걷기, 정지, 계단은 주머니 속 폰의 움직임으로 다시 정한다.
폰이 주머니에 서 있지 않을 때(손에 들었을 때)는 기존 판단기의 답을 쓴다. 평지 걸음을 READY번 보기 전에는 계단만 기존 답을 쓴다.

- 걷기와 정지: 다리가 흔들리는지(최근 LEG초의 각속도)로 바로 정한다. 폰을 주머니에 넣는 동작은 걷기로 보지 않는다
- 오르기: 허벅지가 평지보다 LIFT도 넘게 들리는 순간 바로 안다
- 내려가기: 허벅지가 뒤로 젖혀졌다가 돌아올 때, 평지보다 BACK도 넘게 덜 젖혀졌으면 안다
- 계단 끝: 평지 걸음이 STAY번 이어지면 끝난 것으로 본다. 그동안 몸이 크게 돌았으면 계단참이므로 기다린다
- 높이가 CHECK초(가속도와 기압을 칼만 필터로 합치는 아이폰은 CHECK_SLOW초)가 지나도 그쪽으로 변하지 않으면 잘못 본 것으로 보고 거둔다. 그 뒤 한동안은 높이도 변해야 믿는다

    .venv/bin/python analysis/thigh_live.py 녹화폴더 ...    # 실시간처럼 흘려 넣고 판단이 바뀐 시각을 출력한다
"""

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import realtime as rt
import thigh
from thigh import FLAT, FS

LIFT, BACK = 10.0, 10.5  # 평지 걸음과 이만큼(도) 넘게 다르면 계단 걸음이다. 한 걸음만 보고 정하므로 thigh.py보다 엄격하다
WINDOW = 180.0  # 이만큼(초)의 최근 값으로 허벅지 축과 평지 각도를 구한다. 가장 긴 계단(89초)보다 길어야 평지가 남는다
READY = 5  # 평지 걸음을 이만큼 봐야 기준을 믿는다
NEAR = 12  # 평지 각도는 최근 평지 걸음 이만큼의 중앙값이다
LATE = 2.5  # 기압이 늦으므로, 이보다 최근(초)의 걸음은 평지인지 아직 모른다
UPRIGHT = 0.8  # 걷는 동안 폰의 긴 축이 중력과 이만큼(코사인)은 나란해야 주머니에 서 있는 것이다. 손에 들면 옆으로 눕는다
STAY = 2  # 평지 걸음이 이만큼 이어지면 계단이 끝난 것이다
TURN = 80.0  # 마지막 계단 걸음 뒤로 몸이 이만큼(도) 넘게 돌았으면 계단참이다. 208관의 계단은 층 사이에서 180도 꺾인다
GIVE_UP = 5.0  # 마지막 계단 걸음에서 이만큼(초) 지나면 계단참이 아니라 끝난 것이다
DOUBT = 1.8  # 계단 걸음을 한 번만 봤으면 이만큼(초)만 기다린다. 문 앞에서 멈칫한 걸음도 한 번은 계단처럼 보인다
CHECK, RISE = 5.0, 0.2  # 계단이라고 한 뒤 CHECK초 안에 높이가 RISE(m)는 변해야 한다. 주머니가 눌려 튀는 값에 속지 않게 중앙값으로 잰다
CHECK_SLOW, RISE_SLOW = 0.7, 0.15  # 기압이 1초에 한 번 오는 아이폰은 칼만 필터의 높이로 더 빨리 확인한다
SPAN = 1.2  # 칼만 필터의 높이로 속도를 재는 시간이자, 높이를 평균 내는 시간(초). 허벅지 한 걸음과 비슷하다
BLOCK = 0.6  # 잘못 본 것을 거둔 뒤 이만큼(초)은 계단이라고 하지 않는다
BARO_LAG = 1.1  # 아이폰의 기압 높이가 실제보다 늦는 시간(초)
NOISE_ACC, NOISE_BIAS, NOISE_BARO = 0.05, 1e-5, 0.01  # 칼만 필터의 잡음: 가속도, 가속도 편향의 변화, 기압 높이(m², 표준편차 10 cm)
STOPPED = 1.0  # 기존 판단기가 정지라고 하고 마지막 계단 걸음에서 이만큼(초) 지났으면 계단에서 멈춰 선 것이다
WARY, WARY_RATE = 60.0, 0.1  # 잘못 본 것을 거둔 뒤 WARY초 동안은, 높이도 그쪽으로 이만큼(m/s) 변할 때만 계단이라고 한다
WIDE = 5.0  # 오르는 걸음은 앞뒤로 흔든 폭도 평지보다 이만큼(도) 넘게 넓다
RHYTHM = 1.3  # 들린 뒤 평지 걸음 주기의 이만큼(배) 안에 젖혀졌다 돌아와야 걸음이다. 더 길면 멈춘 것이다
LEG = 0.8  # 다리가 흔들리는 세기를 재는 시간(초)
LEG_ON, LEG_OFF = 30.0, 15.0  # 주머니 속 폰이 이보다 빨리(도/s) 흔들리면 걷기 시작한 것이고, 이보다 느려지면 멈춘 것이다
LEG_HIT = 0.6  # 걷기 시작하려면 위아래 가속도도 이만큼(m/s²)은 흔들려야 한다
HANDLED = 35.0  # 1초 사이에 폰이 이만큼(도) 넘게 기울면 걷는 것이 아니라 주머니에 넣거나 빼는 중이다
RETURN = 6.0  # 뒤로 젖혀진 허벅지가 이만큼(도) 돌아오면 다 젖혀졌던 것이다


class Height:
    """가속도와 기압을 합친 지금 높이. 상태가 (높이, 속도, 가속도 편향)인 칼만 필터다.

    기압은 BARO_LAG초 전의 높이이므로, 그 시각의 상태를 고친 뒤 지금까지의 가속도를 더해 현재로 가져온다.
    """

    def __init__(self):
        self.x = None
        self.P = np.diag([1.0, 0.1, 0.05])
        self.sums = []  # 상태의 시각부터 지금까지 칸마다 (가속도의 합, 그 합의 합)
        self.first = 0  # sums[0]의 칸 번호

    def add(self, tick, up):
        if not self.sums:
            self.first = tick
            self.sums.append((0.0, 0.0))
            return
        one, two = self.sums[-1]
        one += up / FS
        self.sums.append((one, two + one / FS))

    def _move(self, i):
        """상태를 i칸 뒤로 옮긴 (높이, 속도)."""
        d, (one0, two0), (one, two) = i / FS, self.sums[0], self.sums[i]
        h, v, bias = self.x
        return h + v * d + two - two0 - one0 * d - bias * d * d / 2, v + one - one0 - bias * d

    def fix(self, t, z):
        """시각 t에 온 기압 높이 z로 고친다."""
        if not self.sums:
            return
        if self.x is None:
            self.x = np.array([z, 0.0, 0.0])
        i = min(max(int((t - BARO_LAG) * FS) - self.first, 0), len(self.sums) - 1)
        if i:
            d = i / FS
            self.x[:2] = self._move(i)
            F = np.array([[1, d, -d * d / 2], [0, 1, -d], [0, 0, 1]])
            Q = np.array([[d ** 3 / 3, d * d / 2, 0], [d * d / 2, d, 0], [0, 0, 0]]) * NOISE_ACC
            Q[2, 2] = NOISE_BIAS * d
            self.P = F @ self.P @ F.T + Q
            del self.sums[:i]
            self.first += i
        K = self.P[:, 0] / (self.P[0, 0] + NOISE_BARO)
        self.x = self.x + K * (z - self.x[0])
        self.P = self.P - np.outer(K, self.P[0])

    def now(self):
        return self._move(len(self.sums) - 1)[0] if self.x is not None else 0.0


class Live:
    def __init__(self, model, **kw):
        self.base = rt.Tracker(model, **kw)
        self.data = np.zeros((0, 8))  # 50 Hz로 맞춘 (시각, 위쪽 가속도, 중력 방향 3, 각속도 3)
        self.new = []
        self.tick = None
        self.baro = []  # (시각, 기압 높이)
        self.p0 = None
        self.height = Height()
        self.track = []  # 최근 판단마다의 (시각, 칼만 필터의 높이)
        self.leg = False  # 다리가 흔들리고 있는지
        self.stair = None  # 지금 오르는 중이면 +1, 내려가는 중이면 -1
        self.since = self.last = 0.0  # 계단이 시작된 시각, 마지막 계단 걸음의 시각
        self.start_height = 0.0
        self.count = 0  # 이번 계단에서 본 계단 걸음 수
        self.blocked = self.wary = 0.0  # 잘못 본 것을 거둔 뒤, blocked까지는 계단이라고 하지 않고 wary까지는 높이도 본다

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
            self.height.fix(*self.baro[-1])
            return
        tick = int(t * FS)
        if self.tick is not None and tick <= self.tick:
            return
        a, g, w = np.array(x[:3]), np.array(x[3:6]), x[6:9]
        g = g / (np.linalg.norm(g) or 1.0)
        for k in range(tick if self.tick is None else max(self.tick + 1, tick - FS), tick + 1):  # 빠진 칸은 같은 값으로 채운다
            self.new.append((k / FS, a @ g, *g, *w))
            self.height.add(k, a @ g)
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
        look = self._look(now)
        self.track = self.track[-30:] + [(now, self.height.now())]
        return self._judge(now, self._walk_or_idle(base, self.data[-2 * FS:]), look)

    def _walk_or_idle(self, base, recent):
        """걷기와 정지는 다리가 흔들리는지로 바로 정한다. 폰이 주머니에 서 있지 않으면 기존 판단기의 답을 쓴다."""
        if len(recent) < 2 * FS:
            return base
        up, down, gyro = recent[:, 1], recent[:, 2:5], recent[:, 5:8]
        if abs(np.median(down[-FS:, 1])) < UPRIGHT:
            self.leg = base == "walk"
            return base
        n = int(LEG * FS)
        side = gyro[-n:] - (gyro[-n:] * down[-n:]).sum(1, keepdims=True) * down[-n:]  # 제자리에서 도는 것은 뺀다
        swing = np.degrees(np.sqrt((side ** 2).sum(1).mean()))
        now, before = down[-FS // 4:].mean(0), down[-FS - FS // 4:-FS].mean(0)
        tilt = np.degrees(np.arccos(np.clip(now @ before / np.linalg.norm(now) / np.linalg.norm(before), -1, 1)))
        self.leg = swing > LEG_OFF if self.leg else swing > LEG_ON and up[-n:].std() > LEG_HIT and tilt < HANDLED
        if base == "elevator" or base.startswith("stairs") and self.leg:
            return base
        return "walk" if self.leg else "idle"

    def _look(self, now):
        """지금까지의 값에서 판단에 쓸 것만 뽑는다. 허벅지 각도를 믿을 수 없으면 None."""
        self.data = np.concatenate([self.data, np.array(self.new).reshape(-1, 8)])[-int(WINDOW * FS):]
        self.new = []
        if len(self.data) < 10 * FS or len(self.baro) < 5:
            return None
        t, up, down, gyro = self.data[:, 0], self.data[:, 1], self.data[:, 2:5], self.data[:, 5:8]
        angle, walking = thigh.thigh_angle(up, down, gyro)
        if walking.sum() < 5 * FS or abs(np.median(down[walking, 1])) < UPRIGHT:
            return None
        h = self._height(t)
        s = thigh.strides(t, angle, walking, h)
        slow = np.median(np.diff([b[0] for b in self.baro[-60:]])) > 0.5
        k = -12 * FS
        return (t[k:], angle[k:], (gyro[k:] * down[k:]).sum(1), h[k:], s, bool(walking[-FS // 2:].any()), slow)

    def _judge(self, now, base, look):
        if look is None:
            self.stair = None
            return base
        t, angle, yaw, h, s, moving, slow = look
        flat = s[(np.abs(s[:, 4]) < FLAT) & (s[:, 0] < now - LATE)][-NEAR:]
        if len(flat) < READY:
            return base
        lift, back = np.median(flat[:, [1, 3]], 0)
        gaps = np.diff(flat[:, 0])
        period = np.median(gaps[gaps < 2.0]) if (gaps < 2.0).any() else 1.2
        moving = moving and now - s[-1, 0] < 2.0
        if base == "elevator":
            self.stair = None
            return base
        speed = self._speed(now) if slow else (h[-1] - h[-2 * FS]) / 2
        sign = self._stair_step(now, t, angle, s, lift, back, period) if moving and now > self.blocked else 0
        if sign and not self.stair and now < self.wary and sign * speed < WARY_RATE:
            sign = 0
        if sign:
            if self.stair != sign:
                self.count = 0
                self.stair, self.since = sign, now
                self.start_height = (np.median([y for x, y in self.track if now - 5 < x < now - 1] or [0.0]) if slow else
                                     np.median(h[(t > now - 5) & (t < now - 1)]))
            if not self.count or now - self.last > 0.6:  # 같은 걸음을 두 번 세지 않는다
                self.count += 1
            self.last = now
        elif self.stair:
            calm = self._calm(now, t, angle, s, lift, back)
            after = t > self.last - 0.6
            turned = abs(np.degrees(yaw[after].sum() / FS)) > TURN
            stay, wait = (STAY, GIVE_UP) if self.count > 1 else (1, DOUBT)
            if base == "idle" and now - self.last > STOPPED:  # 걷지 않고 서 있다
                wait = 0.0
            if now - self.last > wait or (calm >= stay and not (turned and self.count > 1)):
                self.stair = None
        if self.stair:
            height, check, rise = ((np.mean([y for x, y in self.track if x > now - SPAN]), CHECK_SLOW, RISE_SLOW) if slow else
                                   (np.median(h[-3 * FS:]), CHECK, RISE))
            if now - self.since > check and self.stair * (height - self.start_height) < rise:
                self.stair, self.blocked, self.wary = None, now + BLOCK, now + WARY
        if self.stair:
            return "stairs_up" if self.stair > 0 else "stairs_down"
        if base.startswith("stairs"):  # 기압이 늦게 따라와 남은 계단이다
            return "walk"
        return base

    def _speed(self, now):
        """칼만 필터의 높이로 본 최근 SPAN초의 높이 변화 속도. 걸을 때마다 오르내리는 몸은 평균으로 지운다."""
        new = [y for x, y in self.track if x > now - SPAN]
        old = [y for x, y in self.track if now - 2 * SPAN < x <= now - SPAN]
        return (np.mean(new) - np.mean(old)) / SPAN if old else 0.0

    def _calm(self, now, t, angle, s, lift, back):
        """마지막 계단 걸음 뒤로 평지처럼 걸은 걸음 수."""
        new = s[s[:, 0] > self.last + 0.3]
        if self.stair > 0:
            return int(((new[:, 1] - lift <= LIFT) & (new[:, 0] < now - 0.3)).sum())
        # 내려갈 때는 다 젖혀졌다가 돌아온 걸음만 센다. 젖혀지는 중인 걸음은 아직 모른다
        done = [x for x in new if angle[t >= x[2]].max(initial=-1e9) - x[3] > RETURN]
        return sum(x[3] - back <= BACK for x in done)

    def _stair_step(self, now, t, angle, s, lift, back, period):
        """방금 계단 걸음을 봤으면 그 방향, 아니면 0."""
        recent = angle[-int(0.3 * FS):].max()
        before = angle[(t > now - 0.9) & (t <= now - 0.2)]  # 바로 앞에서 젖혀진 것만 본다
        # 내려갈 때도 무릎이 크게 들릴 수 있지만, 그때는 뒤로 젖혀지지 않아 앞뒤로 흔든 폭이 좁다
        if recent - lift > LIFT and len(before) and recent - before.min() > lift - back + WIDE:
            return 1
        after = angle[t > s[-1, 0]]
        if now - s[-1, 0] < RHYTHM * period and len(after) and after[-1] - after.min() > RETURN and after.min() - back > BACK:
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
