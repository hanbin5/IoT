#!/usr/bin/env python3
"""Causal walk/idle detector with a 0.20 s decision interval. Python 3.9+.

Replay a recording's motion.csv, a recording directory, or an Android/iOS ZIP:
    python walking_idle.py recording.zip -o walk_idle_predictions.csv
    python walking_idle.py motion.csv -o walk_idle_predictions.csv --confirm 2
    python walking_idle.py motion.csv --low-pass 12 --threshold 0.58 -o tuned.csv

For live use, call WalkIdleDetector.feed(time_ns, acceleration, gravity) with
time-ordered samples. Both vectors use m/s². Acceleration excludes gravity.
The method returns every newly completed decision, using samples available at
each decision timestamp. The first motion sample is the time origin.
"""

import argparse
import csv
import io
import math
import statistics
import sys
import zipfile
from collections import deque
from contextlib import contextmanager
from dataclasses import astuple, dataclass
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile

NS = 1_000_000_000
HOP_NS = 200_000_000
WINDOW_NS = 1_500_000_000
GAP_NS = 500_000_000
HIGH_TAU = 1 / (2 * math.pi * 0.5)
MOTION_FIELDS = tuple(f"{prefix}_{axis}" for prefix in ("acc", "grav") for axis in "xyz")


@dataclass(frozen=True)
class Prediction:
    time: int
    label: str
    elapsed_s: float
    vertical_std_m_s2: float
    candidate: str


class WalkIdleDetector:
    """Feed motion samples in timestamp order; output begins after 1.5 s of data."""

    def __init__(self, threshold=0.60, confirm=3, *, low_pass=8.0):
        if not math.isfinite(threshold) or threshold <= 0:
            raise ValueError("threshold must be positive and finite")
        if not isinstance(confirm, int) or confirm < 1:
            raise ValueError("confirm must be a positive integer")
        if not math.isfinite(low_pass) or low_pass <= 0.5:
            raise ValueError("low-pass cutoff must be finite and greater than the 0.5 Hz high-pass cutoff")
        self.low_tau = 1 / (2 * math.pi * low_pass)
        self.threshold = threshold
        self.confirm = confirm
        self.origin = self.last_time = self.next_tick = None
        self.samples = deque()
        self._reset()

    def _reset(self):
        self.samples.clear()
        self.previous = self.high = self.low = 0.0
        self.label = "idle"
        self.pending = 0

    def _decide(self, tick):
        cutoff = tick - WINDOW_NS
        while self.samples and self.samples[0][0] < cutoff:
            self.samples.popleft()
        if tick - self.segment_start < WINDOW_NS or len(self.samples) < 2:
            return None
        deviation = statistics.pstdev(value for _, value in self.samples)
        candidate = "walk" if deviation >= self.threshold else "idle"
        if candidate == self.label:
            self.pending = 0
        else:
            self.pending += 1
            if self.pending >= self.confirm:
                self.label = candidate
                self.pending = 0
        return Prediction(tick, self.label, (tick - self.origin) / NS, deviation, candidate)

    def feed(self, time_ns, acceleration, gravity):
        """Return a list of Prediction objects. Duplicate timestamps are ignored."""
        if not isinstance(time_ns, int):
            raise ValueError("time must be an integer timestamp in nanoseconds")
        if self.last_time is not None and time_ns <= self.last_time:
            if time_ns == self.last_time:
                return []
            raise ValueError("motion timestamps must be in ascending order")
        if len(acceleration) != 3 or len(gravity) != 3:
            raise ValueError("acceleration and gravity must be 3-axis vectors")
        if not all(math.isfinite(v) for vector in (acceleration, gravity) for v in vector):
            raise ValueError("motion sample contains a non-finite value")
        norm = math.hypot(*gravity)
        if norm <= 1e-9:
            raise ValueError("gravity vector has zero magnitude")
        vertical = sum(a * (g / norm) for a, g in zip(acceleration, gravity))

        if self.origin is None:
            self.origin = self.segment_start = self.next_tick = time_ns

        output = []
        gap = self.last_time is not None and time_ns - self.last_time > GAP_NS
        if gap:
            # Keep the original decision grid. Resume after a fresh analysis window.
            self._reset()
            self.segment_start = time_ns
            steps = (time_ns - self.origin + HOP_NS - 1) // HOP_NS
            self.next_tick = self.origin + steps * HOP_NS
        else:
            # Never use the arriving sample for ticks before its timestamp.
            while self.next_tick < time_ns:
                result = self._decide(self.next_tick)
                if result is not None:
                    output.append(result)
                self.next_tick += HOP_NS

        dt = 0.01 if self.last_time is None or gap else (time_ns - self.last_time) / NS
        self.high = HIGH_TAU / (HIGH_TAU + dt) * (self.high + vertical - self.previous)
        self.low += dt / (self.low_tau + dt) * (self.high - self.low)
        self.previous = vertical
        self.last_time = time_ns
        self.samples.append((time_ns, self.low))

        if self.next_tick == time_ns:
            result = self._decide(self.next_tick)
            if result is not None:
                output.append(result)
            self.next_tick += HOP_NS
        # Bound the buffer even between decisions.
        while self.samples[0][0] < time_ns - WINDOW_NS:
            self.samples.popleft()
        return output


@contextmanager
def open_motion(source, member):
    if source.is_dir():
        source = source / "motion.csv"
    if source.suffix.lower() != ".zip":
        if member is not None:
            raise ValueError("--member is only valid for ZIP inputs")
        with source.open(encoding="utf-8-sig", newline="") as stream:
            yield stream
        return
    with zipfile.ZipFile(source) as archive:
        candidates = [n for n in archive.namelist() if PurePosixPath(n).name == "motion.csv"]
        if member is not None:
            if member not in candidates:
                raise ValueError(f"motion.csv member not found: {member}")
        elif len(candidates) == 1:
            member = candidates[0]
        elif candidates:
            raise ValueError("ZIP has multiple recordings. Specify --member with one of: "
                             + ", ".join(candidates))
        else:
            raise ValueError("ZIP does not contain motion.csv")
        with archive.open(member) as raw, io.TextIOWrapper(raw, encoding="utf-8-sig", newline="") as stream:
            yield stream


def replay(stream, detector):
    reader = csv.DictReader(stream)
    missing = set(("time", *MOTION_FIELDS)) - set(reader.fieldnames or ())
    if missing:
        raise ValueError("missing motion.csv columns: " + ", ".join(sorted(missing)))
    for row in reader:
        try:
            values = [float(row[key]) for key in MOTION_FIELDS]
            results = detector.feed(int(row["time"]), values[:3], values[3:])
        except (ValueError, TypeError) as exc:
            raise ValueError(f"motion.csv line {reader.line_num}: {exc}") from exc
        yield from results


def write_predictions(stream, predictions):
    writer = csv.writer(stream)
    writer.writerow(Prediction.__dataclass_fields__)
    for decision in predictions:
        writer.writerow(astuple(decision))


def main():
    parser = argparse.ArgumentParser(description="Replay smartphone motion as walk/idle at 0.20 s intervals.")
    parser.add_argument("source", type=Path, help="motion.csv, recording directory, or ZIP")
    parser.add_argument("-o", "--output", type=Path, help="output CSV path; defaults to stdout")
    parser.add_argument("--member", help="path to motion.csv inside a multi-recording ZIP")
    parser.add_argument("--threshold", type=float, default=0.60, help="walking threshold in m/s² (default: 0.60)")
    parser.add_argument("--low-pass", type=float, default=8.0, help="low-pass cutoff in Hz (default: 8)")
    parser.add_argument("--confirm", type=int, default=3, help="consecutive decisions required (default: 3)")
    args = parser.parse_args()
    temp_path = None
    try:
        input_path = args.source / "motion.csv" if args.source.is_dir() else args.source
        if args.output is not None and args.output.resolve() == input_path.resolve():
            raise ValueError("output and input must be different files")
        detector = WalkIdleDetector(args.threshold, args.confirm, low_pass=args.low_pass)
        with open_motion(args.source, args.member) as stream:
            predictions = replay(stream, detector)
            if args.output is None:
                write_predictions(sys.stdout, predictions)
            else:
                with NamedTemporaryFile(mode="w", encoding="utf-8", newline="",
                                        dir=args.output.parent, delete=False) as output:
                    temp_path = Path(output.name)
                    write_predictions(output, predictions)
                temp_path.replace(args.output)
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        parser.exit(2, f"walking_idle: {exc}\n")
    finally:
        if temp_path is not None and temp_path.exists():
            temp_path.unlink()


if __name__ == "__main__":
    main()
