#!/usr/bin/env python3
"""실시간 보행 활동(R1)·현재 층(R2) 판단기. 강의에서 배운 기법으로 짰고, 그 순간까지 들어온 값만 쓴다.

센서 값을 들어온 순서대로 Tracker.feed()에 넣으면 0.2초마다 활동과 층을 돌려준다. 학습과 채점도 같은 Tracker가
만든 특징을 쓰므로, 여기서 잰 점수는 실제로 실시간으로 돌렸을 때의 점수와 같다.

    .venv/bin/python analysis/realtime.py            # 녹화 하나씩 빼고 채점한 뒤 전체로 학습해 모델 저장

단계와 강의 자료
1. 좌표 변환: 폰 기준 가속도·각속도를 중력 방향으로 돌려 수직 성분을 얻는다                    [Lecture02]
2. 주파수 나누기: 버터워스 저역 필터로 엘리베이터의 느린 가속만 남긴다                         [Lecture05]
3. STFT: 한(Hann) 창을 0.2초씩 밀며 걸음 주파수와 대역별 세기를 구한다                        [Lecture08]
4. 수직 추측 항법: 수직 가속도를 적분해 속도를 얻고, 쌓이는 오차는 기압 고도로 고친다.
   (A3처럼 빠르지만 오차가 쌓이는 센서를, 느리지만 쌓이지 않는 센서로 되돌린다)                [Lecture02, 04]
5. 자기장: 자기장 세기의 출렁임. 엘리베이터가 움직이면 주변 철 구조물 때문에 크게 변한다        [Lecture04]
6. 분류: SVM 세 개가 차례로 묻고, 확률이 가장 높은 동작을 고른다                               [Lecture07]
   걷고 있나? → 걷는 중이면 계단인가? / 서 있으면 움직이는 엘리베이터인가?
   탑승 추정: 몇 걸음 걷고 멈췄는데 자기장 세기가 달라졌으면 엘리베이터에 탄 것으로 보고, 움직임을 더 빨리 믿는다 [Lecture04]
   출발·도착: 엘리베이터가 2~3초 동안 한쪽으로 가속하는 모양을 수직 가속도에서 직접 찾아, 늦는 기압보다 먼저 믿는다
7. 평활과 층: 위아래를 나눈 여섯 상태의 확률을 시간에 따라 누적하고, 높이를 208관 층 높이표에 맞춘다 (강의 밖)
"""

import bisect
import csv
import json
import math
from collections import deque
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
MEASUREMENT = ROOT / "estimator" / "measurement"
MODEL_PATH = Path(__file__).resolve().parent / "realtime_model.json"

STATES = ("walk", "stairs", "elevator", "idle")  # 분류기가 구분하는 상태
HIDDEN = ("walk", "stairs_up", "stairs_down", "elevator_up", "elevator_down", "idle")  # 평활에 쓰는 여섯 상태
OUTPUTS = ("walk", "stairs_up", "stairs_down", "elevator", "idle")  # 채점하는 출력 (R1 네 가지 + 정지)
# '걷고 있나'를 묻는 SVM의 특징. 최근 3초를 보는 특징(걸음 수 등)은 걷기 시작을 늦게 알아채게 해서 쓰지 않는다
STEPPING = ("rms_half", "band_stride", "band_step", "band_mid", "band_high")
CLIMBING = ("v_fused", "v2", "v4", "turn", "band_step", "band_mid", "peak_freq")  # 걷는 중 '계단인가'
RIDING = ("v_fused", "v2", "a_low", "mag")  # 서 있는 중 '엘리베이터인가'
FEATURES = tuple(dict.fromkeys(STEPPING + CLIMBING + RIDING))
HOP = 0.2  # 판단 간격(초)
FS = 50.0  # 센서 값을 이 주기로 고르게 맞춘다(Hz). 관심 있는 주파수(20 Hz 이하)의 두 배보다 높다
BANDS = ((0.5, 1.3), (1.3, 3.0), (3.0, 8.0), (8.0, 20.0))  # 두 걸음 주기, 한 걸음 주기, 발 디딤, 잔떨림 (Hz)
MAG_QUIET = 4.0  # 자기장 세기의 2초 표준편차(μT)가 이보다 작으면 걷거나 폰을 돌릴 때도 나오는 변화로 보고 무시한다
BOARD_CHANGE = 10.0  # 몇 걸음 걷고 멈춘 자리의 자기장 세기가 걷기 전과 이만큼(μT) 다르면 엘리베이터에 탄 것으로 추정한다
BOARD_WALK = 12.0  # '몇 걸음'으로 보는 가장 긴 시간(초). 오래 걸으면 자리가 멀어져 자기장이 다른 것이 당연하다
BOARD_HOLD = 30.0  # 탄 것 같은데 이 시간(초) 안에 움직이지 않으면 추정을 거둔다
EXCLUDE = {"20261212-162106-app": (175.5, 243.5)}  # 평소와 다르게 걸어서 학습과 채점에서 빼는 구간 {녹화: (시작 초, 끝 초)}
RIDE_SLACK = 0.15  # 출발·도착을 찾을 때 이보다 작은 수직 가속(m/s²)은 몸의 흔들림이나 센서 편향으로 보고 무시한다
RIDE_START = 0.2  # 무시하고 남은 가속이 이만큼(m/s) 쌓이면 출발이다. 208관 엘리베이터는 0.5 m/s²로 2~3초 가속한다
RIDE_EARLY = 0.05  # 옆으로 흔들리지 않을 때는 이만큼(m/s)만 쌓여도 출발로 본다. 조용히 서 있을 때는 0.025까지 쌓였다
RIDE_SWAY = 0.2  # 최근 1초의 수평 가속도 크기(m/s²)가 이보다 작으면 옆으로 흔들리지 않는 것이다. 사람이 움직이면 옆으로도 흔들린다
RIDE_STOP = 0.4  # 반대쪽 가속이 이만큼(m/s) 쌓이고 나서 잦아들면 도착이다
BIAS_TIME = 20.0  # 가속도 편향을 배우는 시간 상수(초). 걸음(0.5초)이나 엘리베이터 가속(2~3초)보다 훨씬 길어 편향만 남는다
BIAS_LIMIT = 0.3  # 편향으로 인정하는 가장 큰 값(m/s²)
RIDE_SHAKE = 0.9  # 최근 1초의 가속도 크기(m/s²)가 이보다 크면 걷는 중이라 출발을 찾지 않는다
STATIC_TURN = math.radians(15)  # 각속도가 초당 15도보다 작으면 폰이 가만히 있다고 본다 (A3의 기준)
DOOR = 2.0  # 도착한 뒤 문이 열리는 동안으로 보고 엘리베이터에 넣는 시간(초)
LANDING = 5.0  # 같은 방향 계단 사이의 이보다 짧은 걷기 라벨은 계단참으로 보고 계단에 합친다(초)
# 208관 1~6층 높이(m). estimator/building.json의 값
LEVELS = (0.0, 3.6255, 7.0293, 10.5179, 14.0204, 17.7285)
SPACING = 3.5025


@dataclass(frozen=True)
class Config:
    """설계에서 고른 값. 노트북에서 하나씩 바꿔 가며 효과를 잰다."""

    slow_baro_ascent: bool = False  # 저주기 기압계 계단 오르기 보정 실험
    stft: float = 2.56  # STFT 창 길이 K(초). 길면 주파수가, 짧으면 시간이 또렷하다
    low_cut: float = 1.0  # 엘리베이터 가속만 남기는 저역 필터의 차단 주파수(Hz)
    fuse: float = 3.0  # 추측 항법을 기압으로 고치는 시간 상수(초)
    opportunistic: bool = False  # A3식 보정: 기압과 가속도의 2초 변화가 비슷할 때만 세게 고치고, 멈춰 있으면 속도를 0으로
    settle: float = 3.0  # 시작 버튼을 누르고 서 있는 시간(초). 이 동안은 속도를 0으로 두고 편향만 배운다
    envelope: bool = True  # 주머니에서 눌려 튀는 기압을 걸러 낸다
    ride: bool = True  # 엘리베이터의 출발·도착 가속을 직접 찾아 판단에 쓴다
    leave: float = DOOR  # 도착한 뒤 문이 열리기를 기다리는 동안도 엘리베이터로 볼 시간(초). 걷기 시작하면 바로 끝낸다
    boarding: float = 10.0  # 탄 것으로 추정하는 동안 정지 → 엘리베이터로 바뀔 확률에 곱하는 값. 1이면 추정만 하고 판단에는 쓰지 않는다


class Filter:
    """들어오는 값을 하나씩 거르는 4차 버터워스 저역 필터 (2차 두 개를 잇는다)."""

    def __init__(self, cut, fs):
        # 4차 버터워스의 극을 이루는 두 구간. Q = 0.541, 1.307
        k = math.tan(math.pi * cut / fs)
        self.parts = []
        for q in (0.54119610, 1.30656296):
            n = 1 / (1 + k / q + k * k)
            self.parts.append([k * k * n, 2 * (k * k - 1) * n, (1 - k / q + k * k) * n, 0.0, 0.0])

    def __call__(self, x):
        for p in self.parts:
            b, a1, a2, z1, z2 = p
            y = b * x + z1
            p[3], p[4] = 2 * b * x - a1 * y + z2, b * x - a2 * y
            x = y
        return x


def floor_height(floor):
    if 1 <= floor <= len(LEVELS):
        return LEVELS[floor - 1]
    return (floor - 1) * SPACING if floor < 1 else LEVELS[-1] + (floor - len(LEVELS)) * SPACING


class Boarding:
    """엘리베이터에 탄 순간을 움직이기 전에 추정한다: 서 있다가 몇 걸음 걷고 멈췄는데 자기장 세기가 달라졌는가.

    엘리베이터는 철로 된 상자라 안에 들어서면 지구 자기장이 일그러진다 [Lecture04의 자력계 왜곡].
    """

    def __init__(self):
        self.log = deque(maxlen=int(3 / HOP))  # (시각, 자기장 세기의 0.6초 평균)
        self.walking = True
        self.since = 0.0  # 지금의 걷기나 정지가 시작된 시각
        self.spot = None  # 마지막으로 1.5초 넘게 서 있던 자리: (떠난 시각, 자기장 세기)
        self.checked = False  # 지금 서 있는 자리를 이미 비교했는지
        self.boarded_at = None  # 탄 것으로 추정한 시각

    def __call__(self, t, stepping, mag, riding):
        """stepping은 걷고 있을 확률, riding은 엘리베이터라고 판단하고 있는지. 탄 것으로 추정하면 True."""
        self.log.append((t, mag))
        if self.walking and stepping < 0.35:
            self.walking, self.since, self.checked = False, t, False
        elif not self.walking and stepping > 0.65:
            if t - self.since >= 1.5:  # 걷다가 잠깐 머뭇거린 곳은 자리로 치지 않는다
                # 걷기 시작을 조금 늦게 알아채므로, 1~2.5초 전의 값을 그 자리의 값으로 쓴다
                self.spot = (t, float(np.median([m for s, m in self.log if t - 2.5 <= s <= t - 1.0])))
            self.walking, self.since, self.boarded_at = True, t, None
        if riding:
            self.spot = self.boarded_at = None  # 움직이면 추정은 끝난다. 내려서 다시 설 때까지는 새로 추정하지 않는다
        elif not self.walking and not self.checked and t - self.since >= 1.0:
            self.checked = True
            here = float(np.median([m for s, m in self.log if s > t - 1.0]))
            if self.spot and self.since - self.spot[0] <= BOARD_WALK and abs(here - self.spot[1]) >= BOARD_CHANGE:
                self.boarded_at = t
        if self.boarded_at is not None and t - self.boarded_at > BOARD_HOLD:
            self.boarded_at = None
        return self.boarded_at is not None


class Ride:
    """엘리베이터가 출발하고 멈추는 순간을 기압을 기다리지 않고 수직 가속도만으로 찾는다.

    엘리베이터는 늘 비슷한 모양으로 움직인다: 2~3초 동안 한쪽으로 가속하고, 일정한 속도로 가다가, 반대쪽으로 가속하며
    멈춘다. 서 있는 사람의 몸은 이렇게 오래 한쪽으로 가속할 수 없다. 작은 값은 버리고 남은 가속을 쌓아서(CUSUM)
    넘치는 순간을 잡는다. (가속도를 속도로 적분하는 것은 Lecture02, CUSUM은 강의 밖)
    """

    def __init__(self):
        self.rise = [0.0, 0.0]  # 위쪽, 아래쪽으로 쌓인 가속(m/s)
        self.recent = deque(maxlen=int(FS))  # 최근 1초의 (위쪽 가속도, 가속도 크기²)
        self.bias = 0.0  # 센서 편향: 엘리베이터를 타지 않을 때의 위쪽 가속도 평균
        self.seen = 0  # 편향을 배운 칸 수
        self.sign = 0  # 움직이는 방향 (+1 위, -1 아래, 0 멈춤)
        self.started = self.stopped = None  # 마지막으로 출발, 도착을 알아챈 시각

    def __call__(self, t, up, square):
        """1/FS초마다 부른다."""
        if not self.sign:
            # 걷든 서 있든 몸이 계속 위나 아래로 가속할 수는 없으므로, 오래 평균하면 센서 편향만 남는다.
            # 쌓인 값(rise)과 상관없이 늘 배운다. 쌓일 때 멈추면, 편향이 커졌을 때 영영 고치지 못하고 계속 잘못 울린다
            self.seen += 1
            self.bias += (max(-8.0, min(8.0, up)) - self.bias) / (FS * min(5.0 + self.seen / FS, BIAS_TIME))
            self.bias = max(-BIAS_LIMIT, min(BIAS_LIMIT, self.bias))
        self.recent.append((up, square))
        n = len(self.recent)
        shake = math.sqrt(sum(q for _, q in self.recent) / n)
        if n < FS:
            return
        if not self.sign:
            if shake > RIDE_SHAKE:
                self.rise = [0.0, 0.0]
                return
        x = max(-1.0, min(1.0, up - self.bias))
        self.rise = [max(0.0, r + (s * x - RIDE_SLACK) / FS) for r, s in zip(self.rise, (1, -1))]
        if not self.sign:
            sway = math.sqrt(max(0.0, sum(q - u * u for u, q in self.recent) / n))
            if max(self.rise) > (RIDE_EARLY if sway < RIDE_SWAY else RIDE_START):
                self.sign = 1 if self.rise[0] > self.rise[1] else -1
                self.started = t  # 쌓은 값은 지우지 않는다. 도착은 반대쪽 값으로 찾으므로 영향이 없다
        elif self.rise[self.sign > 0] > RIDE_STOP:  # 멈추려는 가속이 충분히 쌓였다
            half = list(self.recent)[-int(0.4 * FS):]
            if abs(sum(u for u, _ in half) / len(half) - self.bias) < RIDE_SLACK:
                self.stop(t)

    def stop(self, t):
        # 멈추는 동안 반대쪽에 쌓인 값을 지운다. 남겨 두면 곧바로 반대쪽으로 출발했다고 잘못 알아챈다
        self.sign, self.stopped, self.rise = 0, t, [0.0, 0.0]


class Tracker:
    """센서 값을 시간순으로 받아 HOP초마다 특징과 판단을 낸다."""

    def __init__(self, model=None, start_floor=1, config=None):
        self.model = model
        self.c = config or (model.config if model else Config())
        self.origin = None
        self.next_t = HOP
        self.tick = None  # 다음 고른 간격 시각의 번호
        self.pending = []  # 이번 칸(1/FS초)에 들어온 값들
        n = int(max(4.0, self.c.stft) * FS)
        self.ring = deque(maxlen=n)  # (위쪽 가속도, 가속도 크기², 몸 도는 속도, 각속도 크기, 저역 가속도, 자기장 세기)
        self.low = Filter(self.c.low_cut, FS)
        size = int(round(self.c.stft * FS))
        self.hann = 0.5 - 0.5 * np.cos(2 * np.pi * (np.arange(size) + 0.5) / size)
        self.nfft = 512
        self.freqs = np.fft.rfftfreq(self.nfft, 1 / FS)
        self.baro_raw = deque()  # (t, 고도)
        self.baro = []  # (t, 튐을 없앤 고도)
        self.p0 = None
        self.h = self.v = self.bias = 0.0  # 추측 항법의 높이, 수직 속도, 가속도 편향
        self.h_log = deque(maxlen=int(5 * FS))  # (t, 높이)
        self.belief = None
        self.since_elevator = 99.0  # 마지막으로 엘리베이터라고 판단한 뒤 지난 시간(초)
        self.boarding = Boarding()
        self.ride = Ride()
        self.start_floor = self.floor = self.candidate_floor = start_floor
        self.candidate_since = 0.0
        self.last_rms = None
        self.level0 = None  # 시작 층의 고도
        self.settle_until = -1.0

    # ---------------------------------------------------------- 입력

    def feed(self, rows):
        """rows: [(시각 ns, 'motion', (acc xyz, grav xyz, gyro xyz, mag xyz)) 또는 (시각 ns, 'barometer', 기압 hPa)]

        한 번에 몇 개씩 묶어 넣든 결과는 같다. 새로 나온 판단들의 목록을 돌려준다.
        """
        out = []
        for ns, kind, value in rows:
            if self.origin is None:
                self.origin = ns
            t = (ns - self.origin) / 1e9
            while self.next_t < t:  # 이 시각 전까지의 값만으로 판단한다
                result = self._step(self.next_t)
                if result:
                    out.append(result)
                self.next_t += HOP
            (self._motion if kind == "motion" else self._barometer)(t, value)
        return out

    def _motion(self, t, x):
        ax, ay, az, gx, gy, gz, wx, wy, wz, mx, my, mz = x
        g = math.sqrt(gx * gx + gy * gy + gz * gz) or 1.0
        # 폰 좌표계를 중력 방향으로 돌리면 수직 성분은 중력 단위벡터와의 내적이 된다 (q a q⁻¹의 z 성분).
        # 중력만으로는 동서남북(yaw)을 알 수 없지만 수직 성분에는 필요 없다.
        # iOS와 안드로이드는 가속도와 중력의 부호 약속이 함께 반대라서, 내적은 둘 다 위쪽이 +다
        up = (ax * gx + ay * gy + az * gz) / g
        yaw = (wx * gx + wy * gy + wz * gz) / g
        spin = math.sqrt(wx * wx + wy * wy + wz * wz)
        mag = math.sqrt(mx * mx + my * my + mz * mz)  # 세기는 폰을 돌려도 변하지 않는다
        tick = math.floor(t * FS) + 1
        if self.tick is None:
            self.tick = tick
        while self.tick < tick:
            self._grid(self.tick / FS)
            self.tick += 1
        self.pending.append((up, ax * ax + ay * ay + az * az, yaw, spin, mag))

    def _grid(self, t):
        """1/FS초 칸의 평균을 고른 간격 신호로 쌓고, 추측 항법을 한 걸음 나아간다."""
        if self.pending:
            n = len(self.pending)
            up, sq, yaw, spin, mag = (sum(c) / n for c in zip(*self.pending))
            self.pending.clear()
        elif self.ring:
            up, sq, yaw, spin, _, mag = self.ring[-1]
        else:
            return
        self.ring.append((up, sq, yaw, spin, self.low(up), mag))
        self.ride(t, up, sq)
        if t < self.c.settle:
            self.v = 0.0
        self.v += (max(-8.0, min(8.0, up)) - self.bias) / FS
        self.h += self.v / FS
        self.h_log.append((t, self.h))

    def _barometer(self, t, pressure):
        if self.p0 is None:
            self.p0 = pressure
        alt = 44330.0 * (1.0 - (pressure / self.p0) ** 0.190295)
        last = self.baro_raw[-1][0] if self.baro_raw else t - 1.0
        self.baro_raw.append((t, alt))
        while self.baro_raw[0][0] < t - 1.2:
            self.baro_raw.popleft()
        fast = len(self.baro_raw) >= 5
        if fast:
            # 주머니 속 폰은 발을 디딜 때마다 눌려서 고도가 아래로만 튄다. 최근 1.2초의 위쪽 값(80%)이 실제 높이에 가깝다
            values = [a for _, a in self.baro_raw]
            alt = float(np.quantile(values, 0.8)) if self.c.envelope else sum(values) / len(values)
        self.baro.append((t, alt))
        if len(self.baro) > 400:
            del self.baro[:200]
        lag = 0.5 if fast else 1.1  # 기압 고도가 실제보다 늦는 시간. 아이폰은 OS가 다듬어서 주므로 더 늦다
        if len(self.baro) == 1 or not self.h_log:
            self.h = alt
            self.h_log.clear()
            return
        dt = min(t - last, 1.5)
        past = self._log_at(t - lag)
        error = alt - past
        T = self.c.fuse
        if t < self.c.settle:
            self.h, self.v = alt, 0.0
            self.h_log.clear()
            return
        if self.c.opportunistic and t > self.c.settle + 4:
            trend = (alt - self._altitude(t - 2.0)) - (past - self._log_at(t - lag - 2.0))
            if abs(trend) < 0.25:
                T *= 2 / 3
        dh = min(1.0, 3 / T * dt) * error
        self.h += dh
        self.v += 3 / T**2 * dt * error
        self.bias = max(-0.3, min(0.3, self.bias - dt / T**3 * error))
        self.h_log = deque(((s, h + dh) for s, h in self.h_log), maxlen=self.h_log.maxlen)

    def _log_at(self, t):
        i = int((self.h_log[-1][0] - t) * FS + 0.5)
        return self.h_log[max(0, len(self.h_log) - 1 - max(i, 0))][1]

    # ---------------------------------------------------------- 특징

    def _altitude(self, t):
        """시각 t의 고도. 마지막 기압 값보다 뒤면 마지막 값을 그대로 쓴다."""
        i = bisect.bisect_left(self.baro, (t,))
        if i == 0:
            return self.baro[0][1]
        if i == len(self.baro):
            return self.baro[-1][1]
        (t0, a0), (t1, a1) = self.baro[i - 1], self.baro[i]
        return a0 + (a1 - a0) * (t - t0) / (t1 - t0)

    def _slope(self, width):
        end = self.baro[-1][0]
        start = max(self.baro[0][0], end - width)
        return (self.baro[-1][1] - self._altitude(start)) / max(end - start, width / 2)

    def spectrum(self, x):
        """지금 끝나는 STFT 창 하나의 세기 (m²/s⁴ 단위의 대역별 합을 낼 수 있게 맞춘다)."""
        w = self.hann[-len(x):]
        x = (x[-len(w):] - x.mean()) * w
        return np.abs(np.fft.rfft(x, self.nfft)) ** 2 * 2 / (self.nfft * (w @ w))

    def features(self, t):
        """시각 t까지의 값으로 만든 특징과 움직이는 방향(+1 위, -1 아래). 값이 모자라면 None."""
        if not self.baro or len(self.ring) < FS * 0.8 or t - self.tick / FS > 0.5:
            return None
        up, sq, yaw, spin, low, mag = np.array(self.ring).T

        def last(x, seconds):
            return x[-int(seconds * FS):]

        rms_half = math.sqrt(last(sq, 0.5).mean())
        v2, v4 = self._slope(2.0), self._slope(4.0)
        if self.c.opportunistic and math.sqrt(last(sq, 1.0).mean()) < 0.35 and last(spin, 1.0).mean() < STATIC_TURN \
                and abs(v2) < 0.05 and abs(last(low, 1.0)).max() < 0.15:
            self.v *= 0.8  # 멈춰 있는 것이 확실하다: 쌓인 속도 오차를 지우고, 이때의 평균을 편향으로 배운다
            self.bias += 0.05 * (float(last(up, 1.0).mean()) - self.bias)

        power = self.spectrum(up[-len(self.hann):])
        f = self.freqs
        bands = [float(power[(f >= a) & (f < b)].sum()) for a, b in BANDS]
        gait = (f >= BANDS[0][0]) & (f < BANDS[1][1])
        peak = int(np.argmax(np.where(gait, power, 0)))
        sign = 1.0 if self.v + v2 + v4 >= 0 else -1.0  # 방향을 없앤다: 주로 움직이는 쪽이 +

        def log(x):
            return math.log(math.sqrt(x) + 0.05)

        x = {
            "rms_half": math.log(rms_half + 0.05),
            "band_stride": log(bands[0]), "band_step": log(bands[1]), "band_mid": log(bands[2]), "band_high": log(bands[3]),
            "peak_freq": float(f[peak]),
            "turn": abs(float(last(yaw, 1.5).mean())),
            "a_low": math.log(float(np.abs(last(low, 1.5)).mean()) + 0.05),
            "v_fused": min(sign * self.v, 2.0), "v2": min(sign * v2, 2.0), "v4": min(sign * v4, 2.0),
            "mag": max(0.0, math.log(float(last(mag, 2.0).std()) / MAG_QUIET + 1e-9)),
        }
        return x, sign

    # ---------------------------------------------------------- 판단

    def _step(self, t):
        got = self.features(t)
        if got is None:
            return None
        x, sign = got
        result = {"t": t, "x": [x[k] for k in FEATURES], "sign": sign, "v": self.v, "alt": self.baro[-1][1]}
        if self.model is not None:
            state = self._classify(t, result["x"], sign)
            # 층 추정과 내부 확률에는 원래 상태를 유지한다.
            floor = self._update_floor(t, state)
            state = self._refine_motion(t, state, math.exp(x["rms_half"]) - 0.05)
            result.update(state=state, moving=self.ride.sign, boarded=self.boarding.boarded_at is not None, activity="elevator" if state.startswith("elevator") else state,
                          p=self.belief.tolist(), floor=floor)
        return result

    def _classify(self, t, x, sign):
        q = self.model.predict(np.array([x]))[0]
        riding = self.belief is not None and self.belief.argmax() in (3, 4)
        mag = sum(row[5] for row in list(self.ring)[-int(0.6 * FS):]) / int(0.6 * FS)
        boarded = self.boarding(t, q[0] + q[1], mag, riding)
        speed = sign * sum(x[FEATURES.index(k)] for k in ("v_fused", "v2", "v4")) / 3
        # 느린 기압계에서 두 시간 구간이 모두 상승을 가리키면 보행 확률을 계단 쪽으로 옮긴다.
        if (self.c.slow_baro_ascent and not self.ride.sign and len(self.baro) >= 4
                and self.baro[-1][0] - self.baro[-4][0] > 1.5):
            v2, v4 = self._slope(2.0), self._slope(4.0)
            step = q[0] + q[1]
            if 0.12 < v2 < 0.55 and v4 > 0.07 and step > 0.65:
                q[1] = max(q[1], step * 0.97)
                q[0] = step - q[1]
                speed = max(speed, 0.15)
        if self.c.ride:
            q, speed = self._use_ride(t, q, speed)
        self.belief, self.since_elevator = self.model.smooth(self.belief, q, speed, self.since_elevator,
                                                             self.c.boarding if boarded else 1.0)
        if self.c.ride and self.ride.sign:  # 출발을 찾았으면 확률이 천천히 쌓이기를 기다리지 않는다
            self.belief = np.full(6, 0.01)
            self.belief[3 if self.ride.sign > 0 else 4] = 0.95
            self.since_elevator = 0.0
        return HIDDEN[int(self.belief.argmax())]

    def _use_ride(self, t, q, speed):
        """출발·도착 가속으로 확률을 고친다. 기압은 1~4초 늦으므로, 움직이는 동안과 멈춘 직후에는 가속도를 더 믿는다."""
        ride = self.ride
        if ride.sign:
            late = t - ride.started
            v = ride.sign * self._slope(2.0)
            # 출발한 지 5초가 지났는데 기압이 그쪽으로 움직이지 않으면 잘못 알아챘거나 도착을 놓친 것이다
            if late > 5.0 and v < 0.1:
                ride.sign, ride.rise = 0, [0.0, 0.0]  # 남은 값으로 바로 다시 출발했다고 보지 않게 지운다
                return q, speed
            return np.array([0.02, 0.01, 0.95, 0.02]), ride.sign * 1.0
        if ride.stopped is not None and t - ride.stopped < 5.0:
            # 멈췄는데 늦게 따라오는 기압을 이동이나 계단으로 착각하지 않게, 걷는지 서 있는지만 본다
            walking = q[0] + q[1]
            still = max(1 - walking, 0.01)
            inside = t - ride.stopped < self.c.leave
            return np.array([max(walking, 0.01), 0.01, still if inside else 0.01, 0.01 if inside else still]), speed
        return q, speed

    def _refine_motion(self, t, state, rms):
        """0.5초 RMS가 두 판단 연속 같은 기준을 넘을 때만 출력을 보정한다."""
        previous = self.last_rms
        self.last_rms = (t, rms)
        if previous is None or t - previous[0] > HOP + 1e-6:
            return state
        if state in ("walk", "stairs_up", "stairs_down") and max(previous[1], rms) < 0.65:
            return "idle"
        if state == "idle" and min(previous[1], rms) > 2.5:
            return "walk"
        return state

    def _update_floor(self, t, state):
        """계단·엘리베이터 동안과 끝난 뒤 3초 동안만 층을 바꾼다. 그 밖에는 기압의 느린 변화를 기준 고도에 흡수한다."""
        alt = self._altitude(t)
        moving = state not in ("walk", "idle")
        if self.level0 is None or (t < 5.0 and not moving):  # 시작하고 5초 동안의 높이를 시작 층으로 삼는다
            self.level0 = alt
        if moving:
            self.settle_until = t + 3.0
        height = alt - self.level0 + floor_height(self.start_floor)
        if t <= self.settle_until:
            near = min(range(self.candidate_floor - 12, self.candidate_floor + 13), key=lambda f: abs(floor_height(f) - height))
            # 층 사이 중간(계단참)에서는 바꾸지 않는다: 새 층까지 1.2 m 안으로 들어와야 한다
            if near != self.candidate_floor and abs(floor_height(near) - height) < 1.2:
                self.candidate_floor = near
                self.candidate_since = t
        else:
            drift = height - floor_height(self.candidate_floor)
            if abs(drift) < 1.5:
                self.level0 += max(-0.03, min(0.03, drift * 0.02))
        # 이동 중 잠깐 지나친 층은 표시하지 않는다.
        if t - self.candidate_since >= 3.0 - 1e-6:
            self.floor = self.candidate_floor
        return self.floor


class Model:
    """차례로 묻는 선형 SVM 세 개. 학습에만 scikit-learn을 쓰고, 판단은 numpy만 있으면 된다.

    각 SVM은 경계에서 떨어진 거리를 시그모이드로 확률로 바꿔 준다. 질문을 나누면 엘리베이터 안에 서 있던 시간도
    '걷지 않음'의 예가 되어, 녹화가 적은 '정지'를 더 잘 배운다.
    """

    QUESTIONS = {"stepping": STEPPING, "climbing": CLIMBING, "riding": RIDING}

    def __init__(self, svms, stay=0.99, trust=0.35, config=None):
        self.svms = svms  # {질문: {"weight": 특징별 가중치, "bias": 상수}}
        self.config = config or Config()
        self.stay, self.trust = stay, trust  # 한 스텝에 동작이 그대로일 확률, 한 스텝의 증거를 믿는 정도
        # 바뀔 때 어디로 가기 쉬운지. 계단과 엘리베이터 사이, 위와 아래 사이를 바로 오가는 일은 드물다
        move = np.array([[0, 1, 1, .5, .5, 1], [1, 0, .3, .1, .1, 1], [1, .3, 0, .1, .1, 1],
                         [.5, .1, .1, 0, .3, 1], [.5, .1, .1, .3, 0, 1], [1, .5, .5, 1, 1, 0]])
        self.move = (1 - stay) * move / move.sum(1, keepdims=True) + stay * np.eye(6)

    def ask(self, question, X):
        """질문에 '그렇다'일 확률."""
        columns = [FEATURES.index(k) for k in self.QUESTIONS[question]]
        z = X[:, columns] @ np.asarray(self.svms[question]["weight"]) + self.svms[question]["bias"]
        return 1 / (1 + np.exp(-np.clip(z, -30, 30)))

    def predict(self, X):
        """STATES 순서의 확률."""
        step, climb, ride = (self.ask(q, X) for q in self.QUESTIONS)
        p = np.stack([step * (1 - climb), step * climb, (1 - step) * ride, (1 - step) * (1 - ride)], 1)
        p = np.clip(p, 1e-3, 1.0)
        return p / p.sum(1, keepdims=True)

    def smooth(self, belief, q, speed, since_elevator, boarding=1.0):
        """확률을 한 스텝 누적한다. q는 STATES 순서의 확률, speed는 수직 속도(m/s), boarding은 탑승 추정의 배수."""
        up = min(max(1 / (1 + math.exp(-max(-5.0, min(5.0, speed)) / 0.07)), 0.02), 0.98)
        evidence = np.array([q[0], 2 * q[1] * up, 2 * q[1] * (1 - up), 2 * q[2] * up, 2 * q[2] * (1 - up), q[3]])
        move = self.move
        if boarding != 1.0:
            move = move.copy()
            move[5, 3:5] *= boarding
            move[5] /= move[5].sum()
        b = (np.full(6, 1 / 6) if belief is None else belief) @ move
        if since_elevator < 4.0:
            b[1:3] *= 0.1  # 엘리베이터에서 내리자마자 계단일 수는 없다. 늦게 따라오는 기압을 계단으로 착각하지 않게 한다
        # 하강 진입 때만 약한 하강 증거를 낮춘다. 계단참에서 기존 하강 상태는 유지한다.
        if belief is not None and belief.argmax() != HIDDEN.index("stairs_down") and speed > -0.15:
            evidence[HIDDEN.index("stairs_down")] *= 0.1
        b = b * evidence ** self.trust
        b /= b.sum()
        return b, (0.0 if b.argmax() in (3, 4) else since_elevator + HOP)

    @classmethod
    def fit(cls, X, y, weight, groups, C=0.1, **kw):
        """y는 STATES의 번호, groups는 녹화 번호."""
        walk, stairs, elevator, idle = (y == k for k in range(4))
        return cls({
            "stepping": fit_svm(X, STEPPING, walk | stairs, walk | stairs | elevator | idle, weight, groups, C),
            "climbing": fit_svm(X, CLIMBING, stairs, walk | stairs, weight, groups, C),
            "riding": fit_svm(X, RIDING, elevator, elevator | idle, weight, groups, C),
        }, **kw)

    def save(self, path=MODEL_PATH):
        svms = {q: {"weight": [round(float(w), 6) for w in v["weight"]], "bias": round(float(v["bias"]), 6)}
                for q, v in self.svms.items()}
        path.write_text(json.dumps({"questions": self.QUESTIONS, "svms": svms, "stay": self.stay, "trust": self.trust,
                                    "config": asdict(self.config)}, indent=1) + "\n")

    @classmethod
    def load(cls, path=MODEL_PATH):
        d = json.loads(Path(path).read_text())
        return cls(d["svms"], d["stay"], d["trust"], Config(**d["config"]))


def fit_svm(X, names, positive, use, weight, groups, C):
    """use인 행으로 (positive / 나머지)를 가르는 선형 SVM을 배우고, 특징 원래 단위의 가중치로 돌려준다.

    확률로 바꾸는 시그모이드는 그 녹화를 빼고 배운 SVM의 거리로 맞춘다. 배운 녹화의 거리는 실제보다 자신만만하다.
    """
    from sklearn.linear_model import LogisticRegression
    from sklearn.svm import LinearSVC
    X, target, groups = X[use][:, [FEATURES.index(k) for k in names]], positive[use].astype(int), groups[use]
    w = weight[use].copy()
    for c in (0, 1):
        w[target == c] /= w[target == c].sum()  # '그렇다'와 '아니다'의 무게를 같게
    w /= w.mean()
    mean, scale = X.mean(0), X.std(0) + 1e-6
    Z = (X - mean) / scale

    def svm(rows):
        return LinearSVC(C=C, max_iter=20000, random_state=0).fit(Z[rows], target[rows], sample_weight=w[rows])

    full = svm(np.ones(len(target), bool))
    distance = full.decision_function(Z)
    for g in np.unique(groups):
        rest = groups != g
        if 0 < target[rest].sum() < rest.sum():
            distance[~rest] = svm(rest).decision_function(Z[~rest])
    sigmoid = LogisticRegression(alpha=0.01).fit(distance[:, None], target, sample_weight=w)
    a, b = float(sigmoid.coef_[0, 0]), float(sigmoid.intercept_[0])
    coef = a * full.coef_[0] / scale
    return {"weight": coef, "bias": float(a * full.intercept_[0] + b - coef @ mean)}


# ---------------------------------------------------------------- 녹화 읽기


def read_rows(folder):
    """녹화 폴더를 실시간에 들어오는 순서의 센서 값 목록으로 읽는다."""
    def table(name):
        with (folder / name).open(encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f))

    keys = [f"{s}_{a}" for s in ("acc", "grav", "gyro", "mag") for a in "xyz"]
    rows = [(int(r["time"]), "motion", tuple(float(r[k] or 0) for k in keys)) for r in table("motion.csv")]
    rows += [(int(r["time"]), "barometer", float(r["pressure_hpa"])) for r in table("barometer.csv")]
    return sorted(rows, key=lambda r: r[0])


def aligned_annotations(folder, origin):
    """행동, 이벤트, 층의 (값, 초) 목록. 23:19 녹화의 연속 입력만 묶는다."""
    def load(key):
        path = folder / (key + ".csv")
        if key != "label" and not path.exists():
            return []
        with path.open(encoding="utf-8-sig", newline="") as f:
            return [[r[key], (int(r["time"]) - origin) / 1e9] for r in csv.DictReader(f)]

    labels, events, floors = map(load, ("label", "event", "floor"))
    if folder.name == "2026-12-12_23-19-37_441_+0900_0ca7d358":
        # main의 CSV에는 이미 -8500ms가 반영되어 있다.
        meta = json.loads((folder / "annotation_meta.json").read_text(encoding="utf-8-sig"))
        correction = (-8500 - meta.get("csv_shift_ms", 0)) / 1000
        for row in labels + events + floors:
            row[1] += correction
        for event in events:
            kind, t = event
            if kind not in ("stair_entry", "stair_exit", "exited"):
                continue
            group = [event]
            if kind != "stair_entry":
                group.extend(row for row in floors if abs(row[1] - t) <= 5)
            for before, current in zip([("", 0)] + labels, labels):
                if abs(current[1] - t) > 5:
                    continue
                if ((kind == "stair_entry" and current[0].startswith("stairs")) or
                    (kind == "stair_exit" and before[0].startswith("stairs") and current[0] in ("idle", "walk")) or
                    (kind == "exited" and before[0].startswith("elevator"))):
                    group.append(current)
            first = min(row[1] for row in group)
            for row in group:
                row[1] = first
    return labels, events, floors


def read_truth(folder, origin, end, merge_landings=True):
    """라벨 구간 [(라벨, 시작 초, 끝 초)]. 엘리베이터 방향은 합치고, 계단참은 계단에 합친다."""
    marks, _, _ = aligned_annotations(folder, origin)
    seg = [[("elevator" if l.startswith("elevator") else l), a, marks[i + 1][1] if i + 1 < len(marks) else end]
           for i, (l, a) in enumerate(marks)]
    if merge_landings:
        for before, here, after in zip(seg, seg[1:], seg[2:]):
            if here[0] == "walk" and here[2] - here[1] <= LANDING and before[0] == after[0] \
                    and before[0].startswith("stairs"):
                here[0] = before[0]
    joined = []
    for s in seg:
        if joined and joined[-1][0] == s[0]:
            joined[-1][2] = s[2]
        else:
            joined.append(list(s))
    return [tuple(s) for s in joined]


def actual_rides(rows):
    """녹화를 다 보고 정한 엘리베이터의 실제 이동 [(출발 초, 도착 초, 방향)]. 정답과 채점에만 쓰고, 판단에는 쓰지 않는다.

    기압으로 이동을 찾고, 앞뒤 끝은 수직 가속도가 시작되고 끝난 곳에 맞춘다.
    """
    from scipy.signal import butter, sosfiltfilt

    def smooth(x, cut):
        return sosfiltfilt(butter(2, cut, fs=FS, output="sos"), x)

    origin = rows[0][0]
    motion = np.array([((ns - origin) / 1e9, *x[:6]) for ns, kind, x in rows if kind == "motion"])
    baro = np.array([((ns - origin) / 1e9, x) for ns, kind, x in rows if kind == "barometer"])
    tm, gravity = motion[:, 0], motion[:, 4:7]
    up = (motion[:, 1:4] * gravity).sum(1) / np.linalg.norm(gravity, axis=1)
    g = np.arange(0, tm[-1], 1 / FS)
    slow = smooth(np.interp(g, tm, up), 0.8)
    lag = 1.1 if np.median(np.diff(baro[:, 0])) > 0.5 else 0.3
    alt = np.interp(g + lag, baro[:, 0], 44330 * (1 - (baro[:, 1] / baro[0, 1]) ** 0.190295))
    speed, steady = np.gradient(smooth(alt, 0.25)) * FS, smooth(alt, 0.4)
    edges = np.flatnonzero(np.diff(np.r_[0, (np.abs(speed) > 0.6).astype(int), 0]))
    out = []
    for i, j in zip(edges[::2], edges[1::2] - 1):
        s = np.sign(speed[i:j + 1].mean())
        first, last = max(0, i - 250), max(0, j - 100)
        go, halt = s * slow[first:i + 100], -s * slow[last:j + 250]
        k, e = int(np.argmax(go)), int(np.argmax(halt))
        while k > 0 and go[k] > 0.06:
            k -= 1
        while e < len(halt) - 1 and halt[e] > 0.06:
            e += 1
        a, b = first + k, last + e
        height = abs(steady[min(len(g) - 1, b + 50)] - steady[max(0, a - 25)])
        shake = np.median([up[(tm >= u) & (tm < u + 1)].std() for u in np.arange(g[a], g[b], 1)]) if b > a else 9
        # 주머니에서 눌려 튄 기압은 뺀다: 엘리베이터는 가속 크기가 일정하고, 한 층 넘게, 6초 넘게, 걷지 않고 움직인다
        if shake < 1 and 0.4 < go.max() < 0.62 and height > 2.5 and g[b] - g[a] > 6 and g[a] > 3:
            out.append((float(g[a]), float(g[b]), int(s)))
    return out


def only_moving(segments, rides):
    """'엘리베이터'를 움직이는 동안과 도착 뒤 문이 열리는 DOOR초로 통일한다.

    라벨은 어떤 때는 타자마자, 어떤 때는 출발할 때 눌려서 기준이 섞여 있다. 타서 기다리는 시간은 '정지'로 바꾼다.
    """
    cuts = sorted({x for _, a, b in segments for x in (a, b)} | {x for a, b, _ in rides for x in (a, b, b + DOOR)})
    out = []
    for a, b in zip(cuts, cuts[1:]):
        middle = (a + b) / 2
        label = next((l for l, u, v in segments if u <= middle < v), None)
        if label is None:
            continue
        if any(u <= middle < v for u, v, _ in rides):
            label = "elevator"
        elif label == "elevator" and not any(v <= middle < v + DOOR for _, v, _ in rides):
            label = "idle"
        if out and out[-1][0] == label and out[-1][2] == a:
            out[-1][2] = b
        else:
            out.append([label, a, b])
    return [tuple(x) for x in out]


def truth_at(segments, t):
    y = np.full(len(t), "", dtype="<U12")
    for label, a, b in segments:
        y[(t >= a) & (t <= b)] = label
    return y


def labeled_folders():
    return sorted(p.parent for p in MEASUREMENT.glob("*/label.csv"))


# ---------------------------------------------------------------- 학습과 채점


def collect(folder, config=None):
    """녹화 하나를 실시간처럼 흘려 넣어 특징을 모으고 정답을 붙인다."""
    rows = read_rows(folder)
    steps = Tracker(config=config).feed(rows)
    t = np.array([s["t"] for s in steps])
    pressed = read_truth(folder, rows[0][0], (rows[-1][0] - rows[0][0]) / 1e9)
    segments = only_moving(pressed, actual_rides(rows))
    truth = truth_at(segments, t)
    if folder.name in EXCLUDE:
        a, b = EXCLUDE[folder.name]
        truth[(t > a) & (t < b)] = ""
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8-sig"))
    return {"name": folder.name, "android": "android" in meta.get("source", ""), "rows": rows, "t": t, "pressed": pressed,
            "X": np.array([s["x"] for s in steps]), "segments": segments, "truth": truth}


def train(recordings, config=None):
    """녹화들로 분류기를 학습한다. 동작·기종별로 녹화 시간이 크게 달라서, 시간 차이를 제곱근만큼 줄여 반영한다."""
    X, y, w, groups = [], [], [], []
    for android in (True, False):
        group = [r for r in recordings if r["android"] == android]
        if not group:
            continue
        gx = np.concatenate([r["X"][r["truth"] != ""] for r in group])
        names = np.concatenate([r["truth"][r["truth"] != ""] for r in group])
        gy = np.array([STATES.index("stairs" if n.startswith("stairs") else n) for n in names])
        counts = np.bincount(gy, minlength=len(STATES))
        X.append(gx), y.append(gy), w.append(1 / np.sqrt(counts[gy]))
        groups += [np.full(np.sum(r["truth"] != ""), id(r)) for r in group]
    w = np.concatenate(w)
    return Model.fit(np.concatenate(X), np.concatenate(y), w / w.mean(), np.concatenate(groups), config=config)


def play(recording, model, **kw):
    """녹화를 처음부터 실시간으로 판단한다. (판단 목록, 활동 배열)."""
    steps = Tracker(model, **kw).feed(recording["rows"])
    return steps, np.array([s["activity"] for s in steps])


def leave_one_out(recordings, config=None):
    """녹화 하나를 빼고 나머지로 학습해서, 뺀 녹화를 실시간으로 판단한다."""
    return [play(r, train([o for o in recordings if o is not r], config))[1] for r in recordings]


def score(recordings, preds, margin=0.0):
    """(정확도, 동작별 재현율 평균, 동작별 재현율, 혼동 행렬(초)). margin초보다 라벨 경계에 가까운 시간은 뺀다."""
    truth, pred = [], []
    for r, p in zip(recordings, preds):
        keep = r["truth"] != ""
        for _, start, _ in r["segments"][1:]:
            keep &= np.abs(r["t"] - start) >= margin
        truth.append(r["truth"][keep]), pred.append(p[keep])
    truth, pred = np.concatenate(truth), np.concatenate(pred)
    mat = np.array([[np.sum((truth == a) & (pred == b)) for b in OUTPUTS] for a in OUTPUTS]) * HOP
    with np.errstate(invalid="ignore"):
        recall = np.diag(mat) / mat.sum(1)
    return float(np.mean(truth == pred)), float(np.nanmean(recall)), recall, mat


def delays(recordings, preds, hold=1.0):
    """동작이 바뀐 뒤 새 동작을 hold초 이상 이어서 맞히기 시작할 때까지 걸린 시간들. 못 맞히면 NaN."""
    out = []
    for r, p in zip(recordings, preds):
        for label, start, stop in r["segments"][1:]:
            if stop - start < 3:
                continue
            k = np.flatnonzero((r["t"] >= start - 1) & (r["t"] <= stop))
            n = int(round(hold / HOP))
            good = [r["t"][k[i]] for i in range(len(k) - n + 1) if (p[k[i:i + n]] == label).all()]
            out.append((r["name"], label, max(0.0, good[0] - start) if good else float("nan")))
    return out


def main():
    recordings = [collect(f) for f in labeled_folders()]
    preds = leave_one_out(recordings)
    print("처음 보는 녹화로 채점 (녹화 하나씩 빼고 학습, 실시간 판단)")
    for r, p in zip(recordings, preds):
        ok = r["truth"] != ""
        print(f"  {r['name'][:24]:<26}{'안드로이드' if r['android'] else '아이폰'}  {np.mean(p[ok] == r['truth'][ok]):.0%}")
    for name, pick in (("전체", (True, False)), ("안드로이드", (True,)), ("아이폰", (False,))):
        pairs = [(r, p) for r, p in zip(recordings, preds) if r["android"] in pick]
        acc, balanced, recall, _ = score(*zip(*pairs))
        far = score(*zip(*pairs), margin=3.0)[0]
        print(f"{name}: 정확도 {acc:.1%}, 동작별 평균 {balanced:.1%}, 바뀌는 순간 앞뒤 3초 빼면 {far:.1%} | "
              + ", ".join(f"{o} {x:.0%}" for o, x in zip(OUTPUTS, recall)))
    late = np.array([d for _, _, d in delays(recordings, preds)])
    print(f"바뀐 동작을 알아채는 데 걸린 시간: 중앙값 {np.nanmedian(late):.1f}초, 90%는 {np.nanquantile(late, .9):.1f}초 안, "
          f"못 알아챈 것 {np.isnan(late).sum()}/{len(late)}번")
    train(recordings).save()
    print(f"전체 녹화로 학습한 모델 저장: {MODEL_PATH.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
