"""Offline ablation checks, including parity against archived rule decisions."""
import csv
from pathlib import Path
import os
import unittest

import numpy as np

from ablate_field import ROOT, VARIANTS, fold, replay


class Ablation(unittest.TestCase):
    def test_split(self):
        data = {i: (np.array([[i]]), np.array([i])) for i in range(3)}
        x, y = fold(data, 1)
        self.assertEqual(x.ravel().tolist(), [0, 2])
        self.assertEqual(y.tolist(), [0, 2])

    def test_pause(self):
        samples = [(i*1000, np.zeros(13), i in (1, 2), 5., "0") for i in range(5)]
        fixed = replay("test", "fixed", samples, None)
        paused = replay("test", "fixed_pause", samples, None)
        self.assertEqual(fixed["wire_mbps_mean"], 4)
        self.assertEqual(paused["share_skip"], .4)
        self.assertEqual(paused["wire_mbps_mean"], 2.4)
        self.assertEqual(paused["down_per_min"], 0)

    def test_prediction_and_dwell(self):
        samples = [(i*1000, np.zeros(13), False, 0., "0") for i in range(7)]
        p = [.8] + [.1]*6
        rule = replay("test", "rule", samples, None)
        full = replay("test", "hysteresis", samples, p)
        reduced = replay("test", "no_dwell", samples, p)
        self.assertEqual(rule["share_L0"], 1)
        self.assertLess(full["share_L0"], reduced["share_L0"])
        self.assertLess(reduced["share_L0"], 1)

    def test_archive(self):
        def read(path):
            with (ROOT/"analysis"/path).open(encoding="utf-8-sig") as f:
                return list(csv.DictReader(f))
        old = {r["trace"]: r for r in read("field_1213/replay.csv") if r["policy"] == "rule"}
        out = Path(os.getenv("ABLATION_DIR", ROOT/"analysis/ablation")).resolve()
        rows = read(out/"per_trace.csv")
        totals = read(out/"summary.csv")
        self.assertEqual([r["policy"] for r in totals], list(VARIANTS))
        for total in totals:
            subset = [r for r in rows if r["policy"] == total["policy"]]
            for key in ("hit", "events", "late", "already_low", "missed"):
                self.assertEqual(int(total[key]), sum(int(r[key]) for r in subset))
        self.assertEqual(len(rows), len(old)*len(VARIANTS))
        for name, ref in old.items():
            group = [r for r in rows if Path(r["trace"]).stem[6:].rsplit("_", 2)[0] == name]
            self.assertEqual({r["policy"] for r in group}, set(VARIANTS))
            for r in group:
                for key in ("events", "ticks", "quiet"):
                    self.assertEqual(r[key], ref[key])
                self.assertEqual(sum(int(r[k]) for k in ("hit", "late", "missed", "already_low")), int(r["events"]))
                if r["policy"] == "rule":
                    for key in ("hit", "switch_per_min", "wire_mbps_mean", "false_down", "share_skip"):
                        self.assertEqual(float(r[key]), float(ref[key]), (name, key))


if __name__ == "__main__":
    unittest.main()
