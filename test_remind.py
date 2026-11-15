#!/usr/bin/env python3
"""Self-checks for remind. Run: python3 test_remind.py"""
import json
import os
import subprocess
import sys
import tempfile
import time
from importlib.machinery import SourceFileLoader
from pathlib import Path

HERE = Path(__file__).resolve().parent
os.environ["REMIND_DIR"] = tempfile.mkdtemp()
R = SourceFileLoader("remind", str(HERE / "remind")).load_module()

CTX = {"agent": "claude", "session": "sess-1", "cwd": "/tmp", "pane": "w1:p1", "title": "T"}


def reset():
    for p in sorted(R.SPOOL.rglob("*"), reverse=True):
        p.unlink() if p.is_file() else p.rmdir()


def test_parse_duration():
    assert R.parse_duration("90m") == 5400
    assert R.parse_duration("3h") == 10800
    assert R.parse_duration("1d") == 86400
    assert R.parse_duration("1h30m") == 5400
    for bad in ("0m", "x", "3", "", "h"):
        try:
            R.parse_duration(bad)
        except ValueError:
            continue
        raise AssertionError(f"accepted {bad!r}")


def test_add_and_due():
    reset()
    rem = R.add("check X", 60, CTX, now=1000.0)
    assert rem["due"] == 1060.0 and rem["session"] == "sess-1"
    assert R.due_files(1059.0) == []
    assert [p.name for p in R.due_files(1060.0)] == [f"{rem['id']}.json"]


def test_claim_twice():
    reset()
    rem = R.add("x", 60, CTX, now=0.0)
    p = R.due_files(100.0)[0]
    c = R.claim(p)
    assert c is not None and c.suffix == ".firing"
    assert R.claim(p) is None
    R.release(c, rem)
    assert (R.SPOOL / f"{rem['id']}.json").exists() and not c.exists()


def test_stale_firing_repicked():
    reset()
    rem = R.add("x", 60, CTX, now=0.0)
    c = R.claim(R.due_files(100.0)[0])
    assert R.due_files(time.time()) == []  # fresh .firing: someone is on it
    old = time.time() - 700
    os.utime(c, (old, old))
    assert R.due_files(time.time()) == [c]


def test_cancel():
    reset()
    rem = R.add("x", 60, CTX, now=0.0)
    assert R.cancel(rem["id"]) is True
    assert R.cancel(rem["id"]) is False
    assert list(R.SPOOL.glob("*.json")) == []


def test_ls_all_states():
    reset()
    a = R.add("pending one", 3600, CTX, now=0.0)
    b = R.add("in flight", 60, CTX, now=0.0)
    R.claim(R.SPOOL / f"{b['id']}.json")
    c = R.add("reopened", 120, CTX, now=0.0)
    R._write(R.SPOOL / f"{c['id']}.json", dict(c, reopened_pane="w9:p1"))
    d = R.add("dead\nmultiline", 30, CTX, now=0.0)
    (R.SPOOL / "failed").mkdir()
    os.rename(R.SPOOL / f"{d['id']}.json", R.SPOOL / "failed" / f"{d['id']}.json")
    rs = R.rows()
    assert [r["state"] for r in rs] == ["failed", "firing", "reopened", "pending"]  # by due
    out = R.format_rows(rs, now=0.0, width=80)
    lines = out.splitlines()
    assert lines[0].startswith("ID") and len(lines) == 5
    assert all(len(l) <= 80 for l in lines)
    assert "in 1h0m" in lines[4] and "claude@tmp" in lines[4]
    assert R.format_rows([], 0.0) == "no reminders"
    assert R._rel(90061) == "1d1h" and R._rel(-300) == "5m"


def test_no_herdr_env():
    reset()
    env = {k: v for k, v in os.environ.items() if k != "HERDR_PANE_ID"}
    r = subprocess.run([sys.executable, str(HERE / "remind"), "1h", "x"], env=env,
                       capture_output=True, text=True)
    assert r.returncode == 2, r
    assert "herdr" in r.stderr
    assert list(R.SPOOL.glob("*.json")) == []


# ---- fire-due (Task 2) ----

class Fake:
    """Stands in for herdr + emailme. agents: list of agent dicts herdr reports."""

    def __init__(self, agents=None, down=False):
        self.agents = agents or []
        self.down = down
        self.calls = []
        self.emails = []

    def herdr(self, *args):
        self.calls.append(args)
        if self.down:
            raise R.HerdrError("socket gone")
        if args[:2] == ("agent", "list"):
            return {"agents": self.agents}
        if args[:2] == ("workspace", "create"):
            return {"workspace": {"workspace_id": "w9"}, "root_pane": {"pane_id": "w9:p1"}}
        return {}

    def emailme(self, subject, body):
        self.emails.append((subject, body))


def install(fake):
    R.herdr = fake.herdr
    R.emailme = fake.emailme


def agent(status, session="sess-1", pane="w1:p1"):
    return {"agent": "claude", "agent_status": status, "pane_id": pane,
            "agent_session": {"value": session}}


def prompts(fake):
    return [c for c in fake.calls if c[:2] == ("agent", "prompt")]


def test_deliver_idle_verbatim():
    reset()
    text = 'it\'s "x" $(rm -rf /)\nline2'
    R.add(text, 0, CTX, now=0.0)
    f = Fake([agent("idle")])
    install(f)
    R.fire_due(10.0)
    (p,) = prompts(f)
    assert p[2] == "w1:p1"
    assert p[3].startswith("⏰ Reminder (set 1970-01-01 00:00 UTC): ")
    assert p[3].endswith(text)
    assert list(R.SPOOL.glob("*.*")) == [] and f.emails == []


def test_busy_retries():
    for status in ("working", "blocked"):
        reset()
        R.add("x", 0, CTX, now=0.0)
        f = Fake([agent(status)])
        install(f)
        R.fire_due(10.0)
        assert prompts(f) == [] and f.emails == []
        assert len(list(R.SPOOL.glob("*.json"))) == 1


def test_pane_gone_reopens():
    reset()
    R.add("x", 0, CTX, now=0.0)
    f = Fake([agent("idle", session="other")])
    orig = f.herdr
    status = {"v": "blocked"}  # e.g. trust prompt, then user answers it

    def h(*args):
        if args[:2] == ("pane", "get"):
            f.calls.append(args)
            return {"pane": {"pane_id": args[2], "agent_status": status["v"]}}
        return orig(*args)

    R.herdr = h
    R.emailme = f.emailme
    R.fire_due(10.0)
    assert ("pane", "run", "w9:p1", "claude --resume sess-1") in f.calls
    assert prompts(f) == [] and len(f.emails) == 1
    R.fire_due(70.0)  # still blocked: wait, no new workspace, no new email
    assert prompts(f) == [] and len(f.emails) == 1
    status["v"] = "idle"
    R.fire_due(130.0)
    assert prompts(f)[0][2] == "w9:p1"
    assert len([c for c in f.calls if c[:2] == ("workspace", "create")]) == 1
    assert len(f.emails) == 1
    assert list(R.SPOOL.glob("*.*")) == []


def test_omp_reopen_uses_omp():
    reset()
    R.add("x", 0, dict(CTX, agent="omp", session="/r/s.jsonl"), now=0.0)
    f = Fake([])
    install(f)
    R.fire_due(10.0)
    assert ("pane", "run", "w9:p1", "omp --resume /r/s.jsonl") in f.calls


def test_herdr_down_emails_once():
    reset()
    R.add("x", 0, CTX, now=0.0)
    f = Fake(down=True)
    install(f)
    R.fire_due(10.0)
    R.fire_due(70.0)
    assert len(f.emails) == 1
    assert len(list(R.SPOOL.glob("*.json"))) == 1


def test_give_up_after_24h():
    reset()
    rem = R.add("x", 0, CTX, now=0.0)
    f = Fake(down=True)
    install(f)
    R.fire_due(86401.0)
    assert (R.SPOOL / "failed" / f"{rem['id']}.json").exists()
    assert list(R.SPOOL.glob("*.json")) == []
    assert any("gave up" in s.lower() for s, _ in f.emails)


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for t in tests:
        try:
            t()
            print("ok  ", t.__name__)
        except Exception as e:  # noqa: BLE001
            failed += 1
            print("FAIL", t.__name__, repr(e))
    sys.exit(1 if failed else 0)
