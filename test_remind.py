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


# ---- recurring ----

from datetime import datetime, timezone  # noqa: E402

LA = "America/Los_Angeles"


def utc(*a):
    return datetime(*a, tzinfo=timezone.utc).timestamp()


def rep(days, at="09:00", tz=LA):
    return {"days": days, "time": at, "tz": tz}


def add_rep(repeat, now, ctx=CTX):
    return R.add_repeat("weekly x", repeat, ctx, now)


def test_parse_schedule():
    assert R.parse_days("mon,thu") == [0, 3]
    assert R.parse_days("thu,mon,mon") == [0, 3]
    assert R.parse_days("weekday") == [0, 1, 2, 3, 4]
    assert R.parse_days("weekend") == [5, 6]
    assert R.parse_days("day") == list(range(7))
    for bad in ("funday", "", "mon,", "Mon"):
        try:
            R.parse_days(bad)
        except ValueError:
            continue
        raise AssertionError(f"accepted days {bad!r}")
    assert R.parse_hhmm("09:00") == "09:00" and R.parse_hhmm("23:59") == "23:59"
    for bad in ("25:00", "9:5", "9:05", "12:60", "noon"):
        try:
            R.parse_hhmm(bad)
        except ValueError:
            continue
        raise AssertionError(f"accepted time {bad!r}")


def test_every_cli_rejects_bad_input():
    reset()
    os.environ["HERDR_PANE_ID"] = "w1:p1"
    R.capture = lambda pane: dict(CTX)
    for argv in (["every", "funday", "09:00", "x"], ["every", "mon", "25:00", "x"],
                 ["every", "mon", "09:00", "--tz", "Mars/Base", "x"], ["every", "mon", "09:00"]):
        assert R.main(argv) == 2, argv
    assert list(R.SPOOL.glob("*.json")) == []


def test_zone_default():
    os.environ.pop("REMIND_TZ", None)
    R.CONFIG = Path(tempfile.mkdtemp()) / "env"
    assert R.default_tz() == ("UTC", True)           # unset -> UTC + warn
    R.CONFIG.write_text("# c\nREMIND_TZ=America/Los_Angeles\n")
    assert R.default_tz() == (LA, False)             # file used when env absent
    os.environ["REMIND_TZ"] = "Europe/London"
    assert R.default_tz() == ("Europe/London", False)  # env wins
    os.environ["REMIND_TZ"] = "Nope/Zone"
    try:
        R.default_tz()
        raise AssertionError("accepted bad zone")
    except ValueError:
        pass
    os.environ.pop("REMIND_TZ")


def test_next_due_monday():
    r = rep([0])  # Mon 09:00 LA = 17:00 UTC in PST
    assert R.next_due(r, utc(2026, 11, 15, 12)) == utc(2026, 11, 16, 17)  # from Sunday
    assert R.next_due(r, utc(2026, 11, 16, 16, 59)) == utc(2026, 11, 16, 17)  # 08:59
    assert R.next_due(r, utc(2026, 11, 16, 17)) == utc(2026, 11, 23, 17)  # exactly 09:00
    assert R.next_due(r, utc(2026, 11, 16, 17, 1)) == utc(2026, 11, 23, 17)  # 09:01


def test_next_due_dst():
    spring = rep([6], "02:30")  # 2027-03-14 02:30 doesn't exist in LA -> 03:30 PDT
    assert R.next_due(spring, utc(2027, 3, 13, 12)) == utc(2027, 3, 14, 10, 30)
    fall = rep([6], "01:30")    # 2026-11-01 01:30 happens twice -> first (PDT) only
    first = R.next_due(fall, utc(2026, 10, 31, 12))
    assert first == utc(2026, 11, 1, 8, 30)
    assert R.next_due(fall, first) == utc(2026, 11, 8, 9, 30)  # next week, not the PST repeat


def test_missed_fires_coalesce():
    reset()
    f = Fake([agent("idle")])
    install(f)
    r = add_rep(rep([0]), now=utc(2026, 10, 1))  # first due Mon 2026-10-05
    now = utc(2026, 11, 15, 12)                    # several Mondays missed
    R.fire_due(now)
    (p,) = prompts(f)
    assert "every mon 09:00 America/Los_Angeles, due 2026-10-05 09:00" in p[3]
    saved = json.loads((R.SPOOL / f"{r['id']}.json").read_text())
    assert saved["due"] == utc(2026, 11, 16, 17)


def test_series_survives_delivery():
    reset()
    f = Fake([agent("idle")])
    install(f)
    r = add_rep(rep([0]), now=utc(2026, 11, 15, 12))
    p = R.SPOOL / f"{r['id']}.json"
    d = json.loads(p.read_text())
    d.update(first_fail=1.0)
    R._write(p, d)
    R.fire_due(utc(2026, 11, 16, 17, 1))
    saved = json.loads(p.read_text())
    assert saved["due"] == utc(2026, 11, 23, 17) and saved["first_fail"] is None
    assert "reopened_pane" not in saved and "tried" not in saved and not list(R.SPOOL.glob("*.firing"))


def test_series_give_up_keeps_series():
    reset()
    f = Fake(down=True)
    install(f)
    r = add_rep(rep([0]), now=utc(2026, 11, 15, 12))
    R.fire_due(utc(2026, 11, 16, 17, 1))   # first attempt fails
    assert not any("gave up" in s.lower() for s, _ in f.emails)
    R.fire_due(utc(2026, 11, 17, 17, 2))   # >24h after first attempt
    assert not (R.SPOOL / "failed").exists()
    saved = json.loads((R.SPOOL / f"{r['id']}.json").read_text())
    assert saved["due"] == utc(2026, 11, 23, 17)
    assert any("gave up" in s.lower() for s, _ in f.emails)


def test_series_pane_gone_starts_fresh_and_adopts():
    reset()
    f = Fake([])
    orig = f.herdr

    def h(*args):
        if args[:2] == ("pane", "get"):
            f.calls.append(args)
            return {"pane": {"pane_id": args[2], "agent_status": "idle",
                             "agent_session": {"value": "sess-NEW"}}}
        return orig(*args)

    R.herdr = h
    R.emailme = f.emailme
    r = add_rep(rep([0]), now=utc(2026, 11, 15, 12))
    R.fire_due(utc(2026, 11, 16, 17, 1))
    assert ("pane", "run", "w9:p1", "claude") in f.calls      # fresh, no --resume
    assert prompts(f) == [] and len(f.emails) == 1
    R.fire_due(utc(2026, 11, 16, 17, 2))
    assert prompts(f)[0][2] == "w9:p1"
    saved = json.loads((R.SPOOL / f"{r['id']}.json").read_text())
    assert saved["session"] == "sess-NEW" and saved["due"] == utc(2026, 11, 23, 17)
    assert len(f.emails) == 1


def test_crash_mid_reschedule_no_redelivery():
    reset()
    f = Fake([agent("idle")])
    install(f)
    r = add_rep(rep([0]), now=utc(2026, 11, 15, 12))
    p = R.SPOOL / f"{r['id']}.json"
    old = json.loads(p.read_text())
    stale = R.SPOOL / f"{r['id']}.firing"
    stale.write_text(json.dumps(old))               # old occurrence, crashed run
    R._write(p, dict(old, due=utc(2026, 11, 23, 17)))  # reschedule had landed
    t = time.time() - 700
    os.utime(stale, (t, t))
    R.fire_due(utc(2026, 11, 20))
    assert prompts(f) == [] and not stale.exists() and p.exists()


def test_ls_shows_rule_and_oneshot_unchanged():
    reset()
    add_rep(rep([0]), now=utc(2026, 11, 15, 12))
    one = R.add("plain", 60, CTX, now=utc(2026, 11, 15, 12))
    assert "repeat" not in one
    out = R.format_rows(R.rows(), now=utc(2026, 11, 15, 12), width=200)
    assert "↻ mon 09:00 weekly x" in out
    assert "  plain" in out and "↻ " not in out.splitlines()[1]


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
