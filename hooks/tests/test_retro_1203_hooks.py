"""Retro 2026-12-03: the Bash guard heartbeats this session's live run lock (G2)."""
import json
import os
import time

from test_hooks import guard, sdlc_repo  # noqa: F401


def _state(runs, name, session, age, **extra):
    path = runs / name
    path.write_text(json.dumps({"run_id": "r", "session_id": session, **extra}))
    then = time.time() - age
    os.utime(path, (then, then))
    return path


def test_a_tool_call_refreshes_a_quiet_but_live_run_lock(sdlc_repo, tmp_path):
    runs = tmp_path / "runs"
    runs.mkdir()
    quiet = _state(runs, "epic-1.json", "s1", age=20 * 60)
    guard("ls", sdlc_repo, session="s1", runs=runs)
    assert time.time() - os.path.getmtime(quiet) < 60


def test_the_heartbeat_never_revives_or_touches_what_is_not_its_own(sdlc_repo, tmp_path):
    # Positive controls: released/dead (past the window), other session, closed, fresh.
    runs = tmp_path / "runs"
    runs.mkdir()
    paths = {"released": _state(runs, "epic-1.json", "s1", age=31 * 60),
             "other": _state(runs, "epic-2.json", "s2", age=20 * 60),
             "closed": _state(runs, "epic-3.json", "s1", age=20 * 60, closed=True),
             "fresh": _state(runs, "epic-4.json", "s1", age=2 * 60)}
    before = {k: os.path.getmtime(p) for k, p in paths.items()}
    guard("ls", sdlc_repo, session="s1", runs=runs)
    assert {k: os.path.getmtime(p) for k, p in paths.items()} == before
