"""Unit tests and optional regression on a copy of a field.py run session."""
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from analyze_field import recovery, ratio, summarize, aggregate
from check_field import collect


class AnalysisTests(unittest.TestCase):
    def test_recovery(self):
        labels = [dict(t_ms=i*1000, target_tier=t) for i, t in enumerate(
            ["pause", "pause", "1", "pause", "1", "pause", "0", "pause"])]
        events = recovery(labels, [(1990, 30), (2200, 50), (4990, 20), (6100, 0)], 8000)
        self.assertEqual([e["delay_s"] for e in events], [.25, None, .1, None])

    def test_denominators(self):
        self.assertIsNone(ratio(0, 0))
        self.assertEqual(ratio(0, 1), 0)
        base = dict(quiet=0, decision_s=10, false_down=1, commands=0, ack=0, frames=0,
                    complete=0, pauses=0, recovered=0, lost=0, probes=200, p95_ms=None,
                    recv_mbps_mean=0, switch_per_min=0, share_L3=0, share_skip=0)
        result = aggregate([(dict(base, events=1, hit=1), [2], []),
                            (dict(base, events=9, hit=0), [], [])])
        self.assertEqual(result["hit_rate"], .1)
        self.assertIsNone(result["quiet_false_down_per_min"])
        self.assertIsNone(result["cmd_success"])
        self.assertEqual(result["lead_median_s"], 2)

    @unittest.skipUnless(os.getenv("FIELD_SAMPLE"), "set FIELD_SAMPLE to a session containing 1-3")
    def test_sessions(self):
        src = Path(os.environ["FIELD_SAMPLE"])
        with TemporaryDirectory() as tmp:
            a, b = Path(tmp)/"a", Path(tmp)/"b"
            for dest in (a, b):
                dest.mkdir()
                for name in ("candidate.json", "plan.csv"):
                    shutil.copy(src/name, dest/name)
                for name in ("r1_clean_01", "r1_clean_02", "r1_clean_03"):
                    shutil.copytree(src/name, dest/name)
            meta = a/"r1_clean_03/r1_clean_03_hysteresis.meta.json"
            m = json.loads(meta.read_text(encoding="utf-8"))
            args = SimpleNamespace(sessions=[a, b], start=1, end=3, seconds=m["duration_s"])
            with self.assertRaisesRegex(ValueError, "重复有效"):
                collect(args)
            meta.write_text(json.dumps(dict(m, interrupted=True)), encoding="utf-8")
            args.sessions = [a]
            with self.assertRaisesRegex(ValueError, "缺少有效"):
                collect(args)
            for name in ("r1_clean_01", "r1_clean_02"):
                shutil.rmtree(b/name)
            args.sessions.append(b)
            runs = collect(args)
            self.assertEqual([summarize(r)[0]["id"] for r in runs], [1, 2, 3])
            log = runs[-1]["path"]
            log.write_bytes(b"\n".join(log.read_bytes().splitlines()[:-1]))
            with self.assertRaisesRegex(ValueError, "缺少有效"):
                collect(args)


if __name__ == "__main__":
    unittest.main()
