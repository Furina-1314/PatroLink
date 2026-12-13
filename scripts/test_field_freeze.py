"""Check the archived field contract without connecting to hardware."""
import sys
import unittest

import field_freeze as freeze
from field import plan

sys.path.insert(0, str(freeze.ROOT/"runtime"))
from episode import build_parser
from policies import TIER_MBPS, GOOD_TICKS, LOW_RISK


class FreezeTests(unittest.TestCase):
    def setUp(self):
        self.spec = freeze.profile()
        self.cfg = dict(self.spec, selection={"threshold": "0.45"})

    def test_reference(self):
        freeze.verify(self.cfg, 120, self.spec)
        self.assertIn(self.cfg["sha256"], (freeze.ROOT/"analysis/field_1213/README.md").read_text(encoding="utf-8"))
        self.assertEqual((TIER_MBPS, GOOD_TICKS, LOW_RISK), ((4, 3, 2, 1), 2, .4))
        self.assertEqual(len(set(plan())), 45)
        args = build_parser().parse_args(freeze.runtime_args(self.spec))
        self.assertEqual((args.tick, args.min_dwell, args.link_down_after), (1, 5, 3))

    def test_mismatch(self):
        for key, val in (("sha256", "a"*64), ("threshold", .5), ("numpy", "other")):
            with self.assertRaises(ValueError):
                freeze.verify(dict(self.cfg, **{key:val}), 120, self.spec)
        with self.assertRaises(ValueError):
            freeze.verify(self.cfg, 30, self.spec)
        with self.assertRaises(ValueError):
            freeze.verify(self.cfg, 120, dict(self.spec, sources={"scripts/field.py":"different"}))

    def test_meta(self):
        freeze.verify_meta(self.spec["runtime"], self.spec)
        for key in self.spec["runtime"]:
            with self.assertRaises(ValueError):
                freeze.verify_meta(dict(self.spec["runtime"], **{key:-1}), self.spec)


if __name__ == "__main__":
    unittest.main()
