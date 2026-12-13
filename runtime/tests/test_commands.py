"""Controller acknowledgements without a network or hardware."""
from types import SimpleNamespace
from _common import run_tests
from episode import BoardStream


def test_ack_retry_pause():
    replies = iter([None, {"ok": True, "level": 3}, {"ok": True, "level": 1}, {"ok": True}])
    board = SimpleNamespace(call=lambda *a, **k: next(replies))
    s = BoardStream(board, None, 9001)
    d = SimpleNamespace(tier=1, switched=True)
    s.apply(d)
    assert (s.status, s.acked) == ("timeout", 0)
    d.switched = False
    s.apply(d, link_down=True)
    assert s.status == "idle"
    s.apply(d)
    assert (s.status, s.acked) == ("rejected", 0)
    s.apply(d)
    assert (s.status, s.acked) == ("ack", 1)
    s.apply(d)
    assert s.status == "idle"
    s.apply(SimpleNamespace(tier=None, switched=True))
    assert s.acked is None and s.cmd_ok == 2 and s.cmd_fail == 2


if __name__ == "__main__":
    raise SystemExit(run_tests(globals()))
