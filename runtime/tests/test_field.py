"""Offline checks for the field plan, threshold budget and shadow exclusion."""
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import ROOT, run_tests
sys.path.insert(0, str(ROOT / "scripts"))
import field
import prepare_field
import eval_episode


def test_order():
    rows = list(field.plan())
    assert len(rows) == len(set(rows)) == 45
    for scene in field.SCENES:
        seq = [policy for _, name, policy in rows if name == scene]
        for i in range(3):
            assert set(seq[i::3]) == set(field.POLICIES)


def test_selection():
    def item(th, fp, recall):
        return dict(threshold=th, quiet_alarms_mean_per_min=fp,
                    quiet_alarms_max_per_min="1", recall=recall, precision="0.8")
    rows = [item("0.4", "0.501", "0.9"), item("0.45", "0.5", "0.8"), item("0.5", "0.3", "0.7")]
    assert prepare_field.choose(rows) == rows[1]
    try:
        prepare_field.choose(rows[:1])
    except SystemExit:
        return
    raise AssertionError("over-budget threshold accepted")


def test_shadow_excluded():
    with tempfile.TemporaryDirectory() as tmp:
        f = Path(tmp) / "shadow.jsonl"
        f.write_text("", encoding="utf-8")
        f.with_suffix(".meta.json").write_text(json.dumps({"mode": "online", "executes": False}))
        with patch.object(eval_episode, "evaluate") as score:
            assert eval_episode.main([str(f)]) == 1
            score.assert_not_called()


if __name__ == "__main__":
    raise SystemExit(run_tests(globals()))
