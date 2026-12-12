"""허벅지 검출의 하강 후보를 확인하고 정지 판정을 보호하는 실험용 판단기.

python analysis/thigh_guarded.py estimator/measurement/20261212-220554-app
기존 thigh_live.Live와 같은 입력을 받는다. activity만 수정한다.
"""
import sys
from pathlib import Path

import realtime as rt
import thigh_live


class Live(thigh_live.Live):
    def __init__(self, model, **kw):
        super().__init__(model, **kw)
        self.pending_peak = None

    def _decide(self, now, base):
        if base == "elevator" or (self.pending_peak is not None and now - self.pending_peak > 3.0):
            self.pending_peak = None
        result = super()._decide(now, base)
        if base == "idle" and result == "walk":
            return base
        return result

    def _stair_step(self, now, t, angle, s, lift, back):
        sign = super()._stair_step(now, t, angle, s, lift, back)
        if sign > 0:
            self.pending_peak = None
        if sign != -1 or self.stair == -1:
            return sign
        # 0.2초마다 같은 걸음을 다시 보므로 프레임 수 대신 서로 다른 피크를 센다.
        # 저주기 센서의 최근 두 간격에서 하강이 이미 보이면 짧은 계단도 즉시 잡는다.
        if len(self.baro) >= 3:
            t0, h0 = self.baro[-3]
            t1, h1 = self.baro[-1]
            if 1.0 < t1 - t0 < 3.0 and now - t1 < 1.5 and h1 - h0 <= -0.10:
                self.pending_peak = None
                return -1
        peak = s[-1, 0]
        if self.pending_peak is not None:
            gap = peak - self.pending_peak
            if gap < 0.55:
                return 0
            if gap <= 1.8:
                self.pending_peak = None
                return -1
        self.pending_peak = peak
        return 0


if __name__ == "__main__":
    for folder in map(Path, sys.argv[1:]):
        last = None
        print(folder.name)
        for step in Live(rt.Model.load()).feed(rt.read_rows(folder)):
            if step["activity"] != last:
                last = step["activity"]
                print(f"  {step['t']:6.1f}초  {last}")
