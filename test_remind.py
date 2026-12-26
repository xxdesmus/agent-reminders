#!/usr/bin/env python3
"""Self-checks for remind. Run: python3 test_remind.py"""
import fcntl
import importlib.machinery
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
os.environ["REMIND_DIR"] = tempfile.mkdtemp()
_spec = importlib.util.spec_from_loader("remind", importlib.machinery.SourceFileLoader(
    "remind", str(HERE / "remind")))
R = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(R)

CTX = {"agent": "claude", "session": "sess-1", "cwd": "/tmp", "pane": "w1:p1", "title": "T"}


def reset():
    for p in sorted(R.SPOOL.rglob("*"), reverse=True):
        p.unlink() if p.is_file() else p.rmdir()


def leftovers():
    """Reminder files still in the spool; the tick lock is not a reminder."""
    return sorted(p.name for p in R.SPOOL.iterdir() if p.name != ".lock")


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
        if args[:2] == ("pane", "get"):
            return {"pane": {"pane_id": args[2], "agent_status": "working"}}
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
    assert leftovers() == [] and f.emails == []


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
    assert leftovers() == []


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


# ---- robustness: nothing is lost or mis-handled silently (review pass) ----

def test_corrupt_pending_quarantined_and_listed():
    reset()
    f = Fake([])
    install(f)
    (R.SPOOL / "deadbeef.json").write_text("{not json")
    R.fire_due(10.0)
    assert (R.SPOOL / "failed" / "deadbeef.json").exists()
    assert not (R.SPOOL / "deadbeef.json").exists()
    assert len(f.emails) == 1 and "unreadable" in f.emails[0][0]
    rs = R.rows()
    assert [r["state"] for r in rs] == ["corrupt"]  # visible, not silently dropped
    out = R.format_rows(rs, now=10.0, width=200)
    assert "corrupt" in out and "unreadable" in out
    R.fire_due(20.0)  # already parked: no second email, no loop
    assert len(f.emails) == 1


def test_missing_fields_quarantined():
    reset()
    f = Fake([])
    install(f)
    (R.SPOOL / "cafebabe.json").write_text(json.dumps({"id": "cafebabe", "due": 1.0, "text": "x"}))
    assert R._load(R.SPOOL / "cafebabe.json")[0] is None
    R.fire_due(10.0)
    assert (R.SPOOL / "failed" / "cafebabe.json").exists()
    assert "missing session, agent, cwd, title" in f.emails[0][1]


def test_bad_due_type_does_not_kill_tick():
    reset()
    f = Fake([agent("idle")])
    install(f)
    R.add("good", 0, CTX, now=0.0)
    (R.SPOOL / "0bad0bad.json").write_text(json.dumps(
        {"id": "0bad0bad", "text": "x", "due": "soon", "session": "s", "agent": "claude",
         "cwd": "/tmp", "title": "t"}))
    R.fire_due(10.0)
    assert len(prompts(f)) == 1  # the healthy reminder still went out this tick
    assert (R.SPOOL / "failed" / "0bad0bad.json").exists()


def test_delivered_oneshot_leaves_nothing_and_stray_done_not_resent():
    reset()
    f = Fake([agent("idle")])
    install(f)
    R.add("x", 0, CTX, now=0.0)
    R.fire_due(10.0)
    assert leftovers() == []
    (R.SPOOL / "aabbccdd.done").write_text("{}")  # crashed between rename and unlink
    f2 = Fake([agent("idle")])
    install(f2)
    R.fire_due(20.0)
    assert prompts(f2) == [] and not (R.SPOOL / "aabbccdd.done").exists()


def test_cancel_rejects_traversal_and_clears_failed():
    reset()
    outside = Path(tempfile.mkdtemp()) / "victim.json"
    outside.write_text("keep me")
    assert R.cancel(f"../{outside.parent.name}/victim") is False
    assert R.cancel("../../etc/hosts") is False
    assert outside.exists()
    rem = R.add("x", 0, CTX, now=0.0)
    R._ensure_dir(R.SPOOL / "failed")
    R._write(R.SPOOL / "failed" / f"{rem['id']}.json", rem)
    assert R.cancel(rem["id"]) is True
    assert not (R.SPOOL / "failed" / f"{rem['id']}.json").exists()
    assert R.rows() == []


def test_two_reminders_one_dead_session_share_the_pane():
    reset()
    f = Fake([])
    install(f)
    a = R.add("first", 0, CTX, now=0.0)
    b = R.add("second", 0, CTX, now=0.0)
    R.fire_due(10.0)
    assert len([c for c in f.calls if c[:2] == ("workspace", "create")]) == 1
    assert len(f.emails) == 1  # only the reminder that actually reopened it emails
    for r in (a, b):
        saved = json.loads((R.SPOOL / f"{r['id']}.json").read_text())
        assert saved["reopened_pane"] == "w9:p1"
    assert prompts(f) == []


def test_capture_missing_pane_is_clean_error():
    orig = R.herdr
    R.herdr = lambda *a: {}
    try:
        R.capture("w1:p1")
        raise AssertionError("no error")
    except R.HerdrError as e:
        assert "not found" in str(e)
    finally:
        R.herdr = orig


def test_spool_files_are_private():
    d = Path(tempfile.mkdtemp()) / "spool"  # fresh dir: umask would make it 0755
    orig = R.SPOOL
    R.SPOOL = d
    try:
        rem = R.add("secret text", 60, CTX, now=0.0)
        assert os.stat(d).st_mode & 0o777 == 0o700
        assert os.stat(d / f"{rem['id']}.json").st_mode & 0o777 == 0o600
        R._ensure_dir(d / "failed")
        assert os.stat(d / "failed").st_mode & 0o777 == 0o700
    finally:
        R.SPOOL = orig


def test_tz_must_come_before_the_text():
    reset()
    os.environ["HERDR_PANE_ID"] = "w1:p1"
    orig = R.capture
    R.capture = lambda pane: dict(CTX)
    try:
        assert R.main(["every", "mon", "09:00", "--tz", "Europe/London", "weekly check"]) == 0
        (p,) = R.SPOOL.glob("*.json")
        saved = json.loads(p.read_text())
        assert saved["repeat"]["tz"] == "Europe/London" and saved["text"] == "weekly check"
        # an unquoted stray --tz is a loud error: never a silently-wrong zone, never eaten text
        assert R.main(["every", "mon", "09:00", "review", "the", "--tz", "parser"]) == 2
        assert R.main(["every", "mon", "09:00", "text", "--tz", "Europe/London"]) == 2
        assert len(list(R.SPOOL.glob("*.json"))) == 1
        # text that merely mentions --tz (one quoted argument) stays text
        assert R.main(["every", "mon", "09:00", "review the --tz parser"]) == 0
        assert sorted(json.loads(q.read_text())["text"] for q in R.SPOOL.glob("*.json")) == \
            ["review the --tz parser", "weekly check"]
    finally:
        R.capture = orig


def test_cancel_mid_delivery_does_not_resurrect():
    for outcome in ("retry", "delivered"):
        reset()
        f = Fake([agent("idle")])
        install(f)
        rem = R.add("x", 0, CTX, now=0.0)
        real = R.deliver

        def cancelling(r, now, rid=rem["id"], o=outcome):
            R.cancel(rid)  # the user cancels while this tick is mid-flight
            return o

        R.deliver = cancelling
        try:
            R.fire_due(10.0)
        finally:
            R.deliver = real
        assert leftovers() == [], outcome


def test_claim_never_clobbers_a_live_claim():
    reset()
    rem = R.add("x", 0, CTX, now=0.0)
    p = R.SPOOL / f"{rem['id']}.json"
    mine = R.claim(p)
    assert mine is not None
    # tick A is mid-release: it has written the .json back while its .firing still exists
    R._write(p, rem)
    assert R.claim(p) is None  # tick B must not take that name over
    assert mine.exists()
    mine.unlink()  # A finishes releasing
    assert p.exists() and R.due_files(1.0) == [p]  # reminder survived the overlap


def test_overlapping_tick_skips_instead_of_double_delivering():
    reset()
    f = Fake([agent("idle")])
    install(f)
    R.add("x", 0, CTX, now=0.0)
    fd = os.open(R.SPOOL / ".lock", os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)  # pretend a slow tick is still running
    try:
        R.fire_due(10.0)
        assert prompts(f) == []
        assert len(list(R.SPOOL.glob("*.json"))) == 1
    finally:
        os.close(fd)
    R.fire_due(20.0)  # lock released: delivered once
    assert len(prompts(f)) == 1


def test_series_and_oneshot_do_not_share_a_pane():
    reset()
    f = Fake([])
    install(f)
    R.add("one-shot", 0, CTX, now=utc(2026, 11, 16, 17))
    R.add_repeat("series", rep([0]), CTX, now=utc(2026, 11, 15, 12))
    R.fire_due(utc(2026, 11, 16, 17, 1))
    # a resumed session and a fresh agent are not interchangeable
    assert len([c for c in f.calls if c[:2] == ("workspace", "create")]) == 2
    assert len(f.emails) == 2


def test_load_rejects_bad_repeat_and_state():
    reset()
    f = Fake([agent("idle")])
    install(f)
    R.add("good", 0, CTX, now=0.0)
    for name, extra in (("0bad0001", {"repeat": {"days": [], "time": "09:00", "tz": LA}}),
                        ("0bad0002", {"repeat": {"days": [0], "time": "09:00", "tz": "Mars/Base"}}),
                        ("0bad0003", {"repeat": {"days": [0], "time": "9am", "tz": LA}}),
                        ("0bad0004", {"tried": "yesterday"})):
        (R.SPOOL / f"{name}.json").write_text(json.dumps(
            dict(CTX, id=name, due=0.0, text="x", created=0.0, **extra)))
    R.fire_due(10.0)
    assert len(prompts(f)) == 1  # the healthy reminder still went out this tick
    for name in ("0bad0001", "0bad0002", "0bad0003", "0bad0004"):
        assert (R.SPOOL / "failed" / f"{name}.json").exists(), name


def test_clip_is_width_aware():
    assert R._clip("abcdef", 6) == "abcdef"
    assert R._clip("abcdef", 4) == "abc…"
    wide = "日本語"  # 3 chars, 6 columns
    assert R._clip(wide, 6) == wide
    assert R._clip(wide, 5) == "日本…"  # never a half character
    assert R._clip("a\u0301bc", 3) == "a\u0301bc"  # combining mark costs nothing
    rs = [{"id": "abcd1234", "due": 0.0, "state": "pending", "agent": "claude", "cwd": "/tmp",
           "text": "日本語" * 40}]
    line = R.format_rows(rs, now=0.0, width=80).splitlines()[1]
    assert sum(map(R._char_cols, line)) <= 80
    assert all(sum(map(R._char_cols, l)) <= 20
               for l in R.format_rows(rs, now=0.0, width=20).splitlines())  # header too
    assert R._printable("a\tb\x1b[31mc\r") == "a b [31mc "
    evil = dict(rs[0], text="x\x1b]0;pwn\x07", cwd="/tmp/\u65e5\u672c")
    out = R.format_rows([evil], now=0.0, width=60).splitlines()[1]
    assert "\x1b" not in out and "\x07" not in out


# ---- review pass 2: validation gaps, cancel stems, agy, log rotation ----

def test_missing_created_is_quarantined_not_looped():
    reset()
    f = Fake([agent("idle")])
    install(f)
    (R.SPOOL / "0bad0005.json").write_text(json.dumps(
        {"id": "0bad0005", "text": "x", "due": 0.0, "session": "s", "agent": "claude",
         "cwd": "/tmp", "title": "T"}))
    assert R._load(R.SPOOL / "0bad0005.json")[0] is None
    R.fire_due(10.0)
    assert prompts(f) == []
    assert (R.SPOOL / "failed" / "0bad0005.json").exists()
    assert not (R.SPOOL / "0bad0005.json").exists()
    assert len(f.emails) == 1 and "created" in f.emails[0][1]
    R.fire_due(20.0)  # parked: no second email, no loop
    assert len(f.emails) == 1


def test_id_mismatch_is_quarantined_not_leaked():
    reset()
    f = Fake([agent("working")])  # busy: the old bug surfaced on the retry/release path
    install(f)
    (R.SPOOL / "aaaa1111.json").write_text(json.dumps(
        {"id": "bbbb2222", "text": "A", "due": 0.0, "session": "s", "agent": "claude",
         "cwd": "/tmp", "title": "T", "created": 0.0}))
    R.fire_due(10.0)
    assert not (R.SPOOL / "bbbb2222.json").exists()  # never renamed to the other id
    assert (R.SPOOL / "failed" / "aaaa1111.json").exists()
    assert [r["state"] for r in R.rows()] == ["corrupt"]  # still unreadable in failed/


def test_bool_day_rejected():
    reset()
    f = Fake([agent("idle")])
    install(f)
    (R.SPOOL / "0bad0006.json").write_text(json.dumps(
        {"id": "0bad0006", "text": "x", "due": 0.0, "session": "s", "agent": "claude",
         "cwd": "/tmp", "title": "T", "created": 0.0,
         "repeat": {"days": [True], "time": "09:00", "tz": LA}}))
    assert R._load(R.SPOOL / "0bad0006.json")[0] is None
    R.fire_due(10.0)
    assert (R.SPOOL / "failed" / "0bad0006.json").exists()


def test_empty_text_rejected_by_cli():
    reset()
    os.environ["HERDR_PANE_ID"] = "w1:p1"
    orig = R.capture
    R.capture = lambda pane: dict(CTX)
    try:
        assert R.main(["3h", ""]) == 2
        assert R.main(["3h", "   "]) == 2
        assert R.main(["every", "mon", "09:00", " "]) == 2
        assert list(R.SPOOL.glob("*.json")) == []
    finally:
        R.capture = orig
        os.environ.pop("HERDR_PANE_ID", None)


def test_cancel_accepts_non_hex_stem_but_not_a_path():
    reset()
    (R.SPOOL / "XYZ-1.json").write_text(json.dumps(
        {"id": "XYZ-1", "text": "t", "session": "s", "agent": "claude", "cwd": "/tmp",
         "title": "T", "due": 0.0, "created": 0.0}))
    assert [r["id"] for r in R.rows()] == ["XYZ-1"]
    assert R.cancel("XYZ-1") is True
    assert not (R.SPOOL / "XYZ-1.json").exists()
    assert R.cancel("../../etc/hosts") is False
    assert R.cancel("..") is False
    assert R.cancel("a/b") is False


def test_agy_capture_and_reopen():
    reset()
    def h(*args):
        if args[:2] == ("pane", "get"):
            return {"pane": {"agent": "agy", "agent_session": {"value": "agy-sess-1"},
                             "cwd": "/tmp/proj",
                             "terminal_title_stripped": "Agy title"}}
        return {}
    orig = R.herdr
    R.herdr = h
    try:
        ctx = R.capture("w5X:p1")
    finally:
        R.herdr = orig
    assert ctx["agent"] == "agy" and ctx["session"] == "agy-sess-1"
    R.add("x", 0, ctx, now=0.0)
    f = Fake([])
    install(f)
    R.fire_due(10.0)
    assert ("pane", "run", "w9:p1", "agy --resume agy-sess-1") in f.calls
    assert len(f.emails) == 1


def test_log_rotation_keeps_one_old_file():
    reset()
    log = R.SPOOL / "remind.log"
    log.write_text("x" * (R.LOG_MAX + 1))
    f = Fake([agent("idle")])
    install(f)
    R.fire_due(10.0)
    assert (R.SPOOL / "remind.log.1").exists() and not log.exists()
    log.write_text("small")
    R.fire_due(20.0)
    assert log.exists() and (R.SPOOL / "remind.log.1").read_text() == "x" * (R.LOG_MAX + 1)


# ---- tmux backend ----

def tmux_ctx(**kw):
    return {"agent": "claude", "session": "sess-1", "cwd": "/tmp", "pane": "%1",
            "title": "T", "backend": "tmux", "tmux_session": "work"}


def fake_tmux(panes, calls, agents=None, reopen_pane="%9"):
    """Stand in for the tmux binary: panes is {pane_id: pane_dict}; agents is the
    (agent, session, status, cwd, title) tuple per pane_id."""
    agents = agents or {}

    def tm(*args, stdin=None):
        calls.append((args, stdin))
        if args[:1] == ("list-panes",):
            return "\n".join(f"{k}\t{v['pid']}\tbash\t/tmp\tT" for k, v in panes.items())
        if args[:1] == ("list-sessions",):
            return "work\n"
        if args[:1] == ("display-message",):
            target = args[args.index("-t") + 1]
            p = panes.get(target)
            if p is None:
                raise R.HerdrError(f"tmux pane {target} not found")
            if "#{session_name}" in args[-1]:
                return "work\n"
            return f"{target}\t{p['pid']}\t{p['title']}"
        if args[:1] == ("new-window",):
            return reopen_pane + "\n"
        return ""
    return tm


def install_tmux(monkeypatch, panes, agents=None, calls=None):
    """Patch the tmux binary + the /proc walk so tests need no tmux server."""
    calls = calls if calls is not None else []
    orig = (R.tmux, R._tmux_agent)
    R.tmux = fake_tmux(panes, calls, agents)
    R._tmux_agent = lambda pid: agents.get(panes_pid(panes, pid))
    return calls, orig


def panes_pid(panes, pid):
    for k, v in panes.items():
        if v.get("pid") == pid:
            return k
    return None


def test_tmux_capture_and_deliver():
    reset()
    panes = {"%1": {"pane_id": "%1", "pid": 11, "title": "claude: yes", "cwd": "/tmp"}}
    agents = {"%1": ("claude", "sess-1", "idle", "/tmp", "claude: yes")}
    calls = []
    orig = (R.tmux, R._tmux_agent)
    R.tmux = fake_tmux(panes, calls)
    R._tmux_agent = lambda pid: agents.get(panes_pid(panes, pid))
    try:
        ctx = R._tmux_capture("%1")
        assert ctx["agent"] == "claude" and ctx["session"] == "sess-1"
        assert ctx["backend"] == "tmux" and ctx["tmux_session"] == "work"
        R.add("hello tmux", 0, ctx, now=0.0)
        f = Fake([])
        R.emailme = f.emailme
        R.fire_due(10.0)
        assert leftovers() == [] and f.emails == []
        loads = [c for c in calls if c[0][:1] == ("load-buffer",)]
        assert loads and loads[0][1].startswith("⏰ Reminder (set 1970-01-01 00:00 UTC): hello tmux")
        assert any(c[0][:1] == ("paste-buffer",) and c[0][c[0].index("-t") + 1] == "%1"
                   for c in calls)
        assert any(c[0][:1] == ("send-keys",) and c[0][-1] == "Enter" for c in calls)
    finally:
        R.tmux, R._tmux_agent = orig


def test_tmux_busy_waits_then_delivers():
    reset()
    panes = {"%1": {"pane_id": "%1", "pid": 11, "title": "t", "cwd": "/tmp"}}
    agents = {"%1": ("claude", "sess-1", "busy", "/tmp", "t")}
    calls = []
    orig = (R.tmux, R._tmux_agent)
    R.tmux = fake_tmux(panes, calls)
    R._tmux_agent = lambda pid: agents.get(panes_pid(panes, pid))
    try:
        R.add("x", 0, tmux_ctx(), now=0.0)
        f = Fake([])
        R.emailme = f.emailme
        R.fire_due(10.0)
        assert not any(c[0][:1] == ("paste-buffer",) for c in calls)
        assert len(list(R.SPOOL.glob("*.json"))) == 1
        agents["%1"] = ("claude", "sess-1", "idle", "/tmp", "t")
        R.fire_due(70.0)
        assert any(c[0][:1] == ("paste-buffer",) for c in calls)
        assert leftovers() == []
    finally:
        R.tmux, R._tmux_agent = orig


def test_tmux_pane_gone_reopens_in_new_window():
    reset()
    panes = {}
    calls = []
    orig = (R.tmux, R._tmux_agent)
    R.tmux = fake_tmux(panes, calls)
    R._tmux_agent = lambda pid: None
    try:
        R.add("x", 0, tmux_ctx(), now=0.0)
        f = Fake([])
        R.emailme = f.emailme
        R.fire_due(10.0)
        neww = [c for c in calls if c[0][:1] == ("new-window",)]
        assert len(neww) == 1
        assert neww[0][0][-1] == "claude --resume sess-1"
        assert neww[0][0][neww[0][0].index("-t") + 1] == "work"
        assert len(f.emails) == 1
        saved = json.loads(list(R.SPOOL.glob("*.json"))[0].read_text())
        assert saved["reopened_pane"] == "%9"
    finally:
        R.tmux, R._tmux_agent = orig


def test_tmux_series_reopens_fresh_without_resume():
    reset()
    panes = {}
    calls = []
    orig = (R.tmux, R._tmux_agent)
    R.tmux = fake_tmux(panes, calls)
    R._tmux_agent = lambda pid: None
    try:
        R.add_repeat("weekly x", rep([0]), tmux_ctx(), now=utc(2026, 11, 15, 12))
        f = Fake([])
        R.emailme = f.emailme
        R.fire_due(utc(2026, 11, 16, 17, 1))
        neww = [c for c in calls if c[0][:1] == ("new-window",)]
        assert neww[0][0][-1] == "claude"  # a series starts fresh, no --resume
    finally:
        R.tmux, R._tmux_agent = orig


def test_tmux_prompt_text_with_dashes_and_quotes():
    reset()
    calls = []
    orig = R.tmux
    R.tmux = fake_tmux({}, calls)
    try:
        R._tmux_prompt("%1", "-n 'quoted' $(x) \"y\"")
        load = [c for c in calls if c[0][:1] == ("load-buffer",)][0]
        assert load[1] == "-n 'quoted' $(x) \"y\""  # stdin, never argv: no shell, no option parse
        assert all("quoted" not in " ".join(c[0]) for c in calls)
    finally:
        R.tmux = orig


def test_omp_status_reads_session_tail(tmp_path=None):
    d = Path(tempfile.mkdtemp())
    p = d / "s.jsonl"
    p.write_text(json.dumps({"type": "message", "message": {"role": "assistant", "stopReason": "stop"}}) + "\n")
    assert R._omp_status(str(p)) == "idle"
    p.write_text(json.dumps({"type": "message", "message": {"role": "assistant", "stopReason": "toolUse"}}) + "\n")
    assert R._omp_status(str(p)) == "working"
    p.write_text(json.dumps({"type": "custom", "customType": "session_exit"}) + "\n")
    assert R._omp_status(str(p)) == "idle"
    assert R._omp_status(str(d / "missing.jsonl")) is None


def test_tmux_cli_uses_TMUX_PANE_when_no_herdr():
    reset()
    os.environ.pop("HERDR_PANE_ID", None)
    os.environ["TMUX_PANE"] = "%1"
    orig, orig_h = R._tmux_capture, R.herdr

    def no_herdr(*a):
        raise AssertionError("herdr must not be called in tmux mode")

    R._tmux_capture = lambda pane: tmux_ctx(pane=pane)
    R.herdr = no_herdr
    try:
        assert R.main(["1h", "from tmux"]) == 0
    finally:
        R._tmux_capture, R.herdr = orig, orig_h
        os.environ.pop("TMUX_PANE", None)
    (p,) = list(R.SPOOL.glob("*.json"))
    saved = json.loads(p.read_text())
    assert saved["backend"] == "tmux" and saved["pane"] == "%1" and saved["text"] == "from tmux"


def test_herdr_wins_over_tmux():
    reset()
    os.environ["HERDR_PANE_ID"] = "w1:p1"
    os.environ["TMUX_PANE"] = "%9"
    orig = R.capture
    R.capture = lambda pane: dict(CTX, pane=pane)
    try:
        assert R.main(["1h", "from herdr"]) == 0
    finally:
        R.capture = orig
        os.environ.pop("HERDR_PANE_ID", None)
        os.environ.pop("TMUX_PANE", None)
    (p,) = list(R.SPOOL.glob("*.json"))
    saved = json.loads(p.read_text())
    assert "backend" not in saved and saved["pane"] == "w1:p1"


# ---- red-team fixes ----

def test_load_rejects_nonfinite_and_unknown_agent_backend():
    reset()
    base = dict(CTX, id="aaaa0001", due=0.0, text="x", created=0.0)
    for val in ("NaN", "Infinity", "-Infinity"):
        p = R.SPOOL / "aaaa0001.json"
        p.write_text(json.dumps(base).replace('"due": 0.0', f'"due": {val}'))
        assert R._load(p)[0] is None, val
        p.write_text(json.dumps(base).replace('"created": 0.0', f'"created": {val}'))
        assert R._load(p)[0] is None, val
    p.write_text(json.dumps(dict(base, agent="bash")))
    assert R._load(p)[0] is None
    p.write_text(json.dumps(dict(base, backend="nope")))
    assert R._load(p)[0] is None
    p.write_text(json.dumps(dict(base, repeat=rep([0]), tried=None)))
    assert R._load(p)[0] is None  # tried:null used to wedge the tick forever


def test_remind_ls_survives_nonfinite_due():
    reset()
    f = Fake([agent("idle")])
    install(f)
    (R.SPOOL / "aaaa0002.json").write_text(
        '{"id":"aaaa0002","due":NaN,"text":"x","session":"s","agent":"claude","cwd":"/tmp",'
        '"title":"T","created":0}')
    assert R.format_rows(R.rows(), now=0.0)  # listing never crashes
    R.fire_due(10.0)
    assert (R.SPOOL / "failed" / "aaaa0002.json").exists()


def test_duration_cap():
    for bad in ("9" * 400 + "d", f"{R.MAX_DURATION // 86400 + 1}d"):
        try:
            R.parse_duration(bad)
        except ValueError:
            continue
        raise AssertionError(bad)


def test_tmux_cwd_and_title_formats_are_escaped():
    reset()
    panes = {}
    calls = []
    orig = (R.tmux, R._tmux_agent)
    R.tmux = fake_tmux(panes, calls)
    R._tmux_agent = lambda pid: None
    try:
        evil = dict(tmux_ctx(), cwd="/tmp/evil#(touch /tmp/PWN)", title="t#{pane_id}#(id)")
        R.add("x", 0, evil, now=0.0)
        f = Fake([])
        R.emailme = f.emailme
        R.fire_due(10.0)
        neww = [c for c in calls if c[0][:1] == ("new-window",)][0][0]
        assert neww[neww.index("-c") + 1] == "/tmp/evil##(touch /tmp/PWN)"
        assert "##{pane_id}" in neww[neww.index("-n") + 1]
        assert "##(id)" in neww[neww.index("-n") + 1]
    finally:
        R.tmux, R._tmux_agent = orig


def test_tmux_prompt_strips_paste_delimiters():
    reset()
    calls = []
    orig = R.tmux
    R.tmux = fake_tmux({}, calls)
    try:
        R._tmux_prompt("%1", "a\x1b[201~touch /tmp/x\n\x1b[200~b")
        buf = [c for c in calls if c[0][:1] == ("load-buffer",)][0][1]
        assert buf == "atouch /tmp/x\nb"
    finally:
        R.tmux = orig


def test_tmux_unknown_status_waits():
    for status in (None, "weird", "working"):
        reset()
        panes = {"%1": {"pane_id": "%1", "pid": 11, "title": "t", "cwd": "/tmp"}}
        agents = {"%1": ("claude", "sess-1", status, "/tmp", "t")}
        calls = []
        orig = (R.tmux, R._tmux_agent)
        R.tmux = fake_tmux(panes, calls)
        R._tmux_agent = lambda pid: agents.get("%1")
        try:
            R.add("x", 0, tmux_ctx(), now=0.0)
            f = Fake([])
            R.emailme = f.emailme
            R.fire_due(10.0)
            assert not any(c[0][:1] == ("paste-buffer",) for c in calls), status
            assert len(list(R.SPOOL.glob("*.json"))) == 1
        finally:
            R.tmux, R._tmux_agent = orig


def test_tmux_reopened_pane_without_agent_does_not_reopen_again():
    reset()
    panes = {"%9": {"pane_id": "%9", "pid": 9, "title": "t", "cwd": "/tmp"}}
    calls = []
    orig = (R.tmux, R._tmux_agent)
    R.tmux = fake_tmux(panes, calls)
    R._tmux_agent = lambda pid: None  # pane exists, agent not detected yet
    try:
        R.add("x", 0, dict(tmux_ctx(), reopened_pane="%9"), now=0.0)
        f = Fake([])
        R.emailme = f.emailme
        for t in (10.0, 70.0, 130.0):
            R.fire_due(t)
        assert not any(c[0][:1] == ("new-window",) for c in calls)
        assert f.emails == []
    finally:
        R.tmux, R._tmux_agent = orig


def test_dead_sibling_pane_is_not_adopted():
    reset()
    a = R.add("first", 0, CTX, now=0.0)
    b = R.add("second", 0, CTX, now=0.0)
    R._write(R.SPOOL / f"{a['id']}.json", dict(a, reopened_pane="dead:p1"))
    R._write(R.SPOOL / f"{b['id']}.json", dict(b, reopened_pane="dead:p1"))
    f = Fake([])  # agent list empty; dead:p1 is gone, a freshly opened pane is live
    orig = f.herdr

    def h(*args):
        if args[:2] == ("pane", "get"):
            if args[2] == "dead:p1":
                raise R.HerdrError("no such pane")
            return {"pane": {"pane_id": args[2], "agent_status": "working"}}
        return orig(*args)

    R.herdr, R.emailme = h, f.emailme
    # a dead sibling pane is never adopted
    assert R.sibling_pane(dict(b, reopened_pane=None)) is None
    R.fire_due(10.0)
    # A reopens; B adopts A's fresh live pane instead of reopening a second time
    assert len([c for c in f.calls if c[:2] == ("workspace", "create")]) == 1
    assert len(f.emails) == 1


def test_sibling_in_firing_state_is_seen():
    reset()
    a = R.add("first", 0, CTX, now=0.0)
    b = R.add("second", 0, CTX, now=0.0)
    R._write(R.SPOOL / f"{a['id']}.json", dict(a, reopened_pane="w9:p1"))
    R.claim(R.SPOOL / f"{b['id']}.json")
    f = Fake([agent("idle", session="other")])
    orig = f.herdr

    def h(*args):
        if args[:2] == ("pane", "get"):
            f.calls.append(args)
            return {"pane": {"pane_id": args[2], "agent_status": "working"}}
        return orig(*args)

    R.herdr, R.emailme = h, f.emailme
    rem = dict(b, reopened_pane=None)
    assert R.sibling_pane(rem) == "w9:p1"


def test_quarantine_never_overwrites_previous():
    reset()
    R._ensure_dir(R.SPOOL / "failed")
    (R.SPOOL / "aaaa0003.json").write_text("not json 1")
    (R.SPOOL / "aaaa0003.firing").write_text("not json 2")
    old = time.time() - R.STALE_FIRING - 60
    os.utime(R.SPOOL / "aaaa0003.firing", (old, old))  # stale: re-picked by the tick
    f = Fake([])
    install(f)
    R.fire_due(10.0)
    got = sorted(p.name for p in (R.SPOOL / "failed").iterdir())
    assert got == ["aaaa0003.firing.json", "aaaa0003.json"], got
    assert len(f.emails) == 2


def test_write_does_not_follow_planted_tmp_symlink():
    reset()
    victim = R.SPOOL / "victim.txt"
    victim.write_text("keep")
    rem = {"id": "aaaa0004", "created": 0.0, "due": 0.0, "text": "x", "session": "s",
           "agent": "claude", "cwd": "/tmp", "title": "T"}
    (R.SPOOL / "aaaa0004.tmp").symlink_to(victim)
    R._write(R.SPOOL / "aaaa0004.json", rem)
    assert victim.read_text() == "keep"
    assert json.loads((R.SPOOL / "aaaa0004.json").read_text())["text"] == "x"
    assert not (R.SPOOL / "aaaa0004.tmp").is_symlink()


def test_omp_sidecar_jsonl_ignored(monkeypatch=None):
    d = Path(tempfile.mkdtemp())
    main = d / "2026-12-26T01-00-00-000Z_01a2b07c-05ee-729e-a242-2cd05502d92d.jsonl"
    main.write_text(json.dumps({"type": "message",
                                "message": {"role": "assistant", "stopReason": "stop"}}) + "\n")
    side = d / "Detection.jsonl"
    side.write_text("")
    for f in (side, main):
        assert bool(re.search(r"_[0-9a-f-]{36}\.jsonl$", str(f))) == (f == main)
    assert R._omp_status(str(main)) == "idle"


def test_omp_status_ignores_non_dict_lines():
    d = Path(tempfile.mkdtemp())
    p = d / "s.jsonl"
    p.write_text("123\n[]\n" + json.dumps(
        {"type": "message", "message": {"role": "assistant", "stopReason": "stop"}}) + "\n")
    assert R._omp_status(str(p)) == "idle"


def test_proc_tree_without_proc_raises_clean_error():
    orig = os.listdir
    os.listdir = lambda p: (_ for _ in ()).throw(FileNotFoundError("/proc"))
    try:
        R._proc_tree(1)
        raise AssertionError("expected HerdrError")
    except R.HerdrError as e:
        assert "/proc" in str(e)
    finally:
        os.listdir = orig


def test_printable_strips_bidi_and_format_chars():
    assert R._printable("a\u202eb\u2066c\u200bd\x1b[31m") == "a b c d [31m"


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
