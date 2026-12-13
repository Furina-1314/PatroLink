"""Exercise archive and local candidate selection without hardware."""
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
from evidence import load_evidence


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "candidate"
        shutil.copytree(ROOT / "analysis" / "field_1213", self.path)
        (self.path / "model.joblib").write_bytes(b"fixture")
        self.config = dict(threshold=0.45, sha256=hashlib.sha256(b"fixture").hexdigest())

    def test_archive(self):
        _, replay, _, point = load_evidence(self.path)
        self.assertEqual(len(replay), 36)
        self.assertEqual((point.threshold, point.lead_median_s, point.events_hit), (0.45, 4.2, 89))

    def test_local_candidate(self):
        cfg = self.path / "candidate.json"
        cfg.write_text(json.dumps(self.config))
        self.assertEqual(load_evidence(self.path)[3].quiet_alarms_mean_per_min, 0.481)
        for change in ({"threshold": 0.50}, {"sha256": "bad"}):
            cfg.write_text(json.dumps({**self.config, **change}))
            with self.assertRaises(ValueError):
                load_evidence(self.path)

    def test_missing_run(self):
        path = self.path / "replay.csv"
        path.write_bytes(b"".join(path.read_bytes().splitlines(keepends=True)[:-1]))
        with self.assertRaises(ValueError):
            load_evidence(self.path)


if __name__ == "__main__":
    unittest.main()
