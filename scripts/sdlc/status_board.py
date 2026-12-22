"""Status board: one live artifact page per Initiative / Epic, plus one index of them.

The control plane builds each page from GitHub (the source of truth) on every publish, so a
parallel session's publish never loses another's update. The page shows what runs now, what
waits on the operator, and the running units' mockups; the orchestrator publishes its files
with the claude-artifacts MCP server (references/cloud-mode.md, "Status board")."""
from __future__ import annotations

import hashlib
import html
import os
import re
import shutil
import subprocess
from datetime import datetime, timedelta
from typing import Optional

from .config import GATE_PENDING_STATUSES, PIPELINE, _NAME, _OWNER, issue_branch
from .github import GhError
from .units import config_repo_root, current_stage, doc_root_for, is_epic, is_initiative, pipeline_status
from .evidence import _NEEDS_HUMAN_REASON, epic_branch
from .cloud import (_MARKER_ATTR, _descendants, _iso, _parse_ts, _utc_now, latest_cloud_session,
                    own_session_id)

ARTIFACT_MARKER = re.compile(r"<!-- sdlc:artifact ([^>]*?) -->")
STAGE_WORDS = {"product": "Writing requirements", "architecture": "Designing",
               "lld": "Planning the tasks", "development": "Building",
               "pr-review": "In code review", "testing": "Testing"}
GATE_WORDS = {"product": "Approve the requirements", "architecture": "Approve the design",
              "lld": "Approve the task plan"}
MOCKUPS_PER_UNIT, MOCKUPS_TOTAL = 6, 18
_IMAGE = re.compile(r"\.(png|jpe?g|webp|gif)$", re.I)
_STYLE = """
:root{color-scheme:light dark;--bg:light-dark(#fff,#101418);--ink:light-dark(#101418,#e8ecf0);
--soft:light-dark(#5b6470,#9aa4b0);--line:light-dark(#e3e6ea,#2a313a);--card:light-dark(#f6f7f9,#171d24);
--hi:#ffd84a;--run:#2f7d4f;--warn:#b54708}
:root[data-theme=light]{color-scheme:light}:root[data-theme=dark]{color-scheme:dark}
*{box-sizing:border-box;min-width:0}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.55 Manrope,system-ui,sans-serif;overflow-x:clip}
a{color:inherit}.band{padding:clamp(20px,3vw,40px) max(5vw,16px);max-width:1240px;margin:auto}
h1{font-size:clamp(28px,4vw,40px);line-height:1.1;margin:.2em 0;text-wrap:balance}
h2{font-size:20px;margin:1.6em 0 .6em}h3{font-size:17px;margin:0 0 .2em}
.meta,.small{color:var(--soft);font-size:14px}.sum{max-width:70ch;font-size:17px}
.stats{display:flex;flex-wrap:wrap;gap:8px 28px;margin-top:14px}.stats b{font-size:28px;display:block;line-height:1}
.wait{background:var(--hi);color:#101418;border-radius:10px;padding:14px 18px;list-style:none}
.wait li+li{margin-top:6px}.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px;margin:12px 0}
.stage{color:var(--run);font-weight:700;font-size:14px}.blocked{color:var(--warn)}
.shots{display:flex;gap:12px;overflow-x:auto;scroll-snap-type:x mandatory;padding:10px 0}
.shots figure{flex:none;margin:0;scroll-snap-align:start;width:200px}
.shots img{width:100%;border:1px solid var(--line);border-radius:8px;display:block}
figcaption{font-size:13px;color:var(--soft);margin-top:4px}
.frame{width:200px;height:400px;overflow:hidden;border:1px solid var(--line);border-radius:8px;background:#fff}
.frame iframe{width:400px;height:800px;border:0;transform:scale(.5);transform-origin:0 0;pointer-events:none}
table{border-collapse:collapse;width:100%}td,th{border-bottom:1px solid var(--line);padding:6px 8px;text-align:left}
"""


def _e(text) -> str:
    return html.escape(str(text or ""))


def _a(url: str, text: str) -> str:
    """An escaped link; only https urls become anchors (titles and bodies are untrusted)."""
    if not re.fullmatch(r"https://[^\s\"'<>]+", url or ""):
        return _e(text)
    return f'<a href="{_e(url)}">{_e(text)}</a>'


def _artifacts() -> dict:
    return PIPELINE.get("artifacts") or {}


def _disabled() -> Optional[dict]:
    if _artifacts().get("enabled"):
        return None
    return {"enabled": False, "skip": True,
            "reason": "pipeline.artifacts.enabled is off: publish nothing"}


def artifact_marker(body: Optional[str]) -> Optional[dict]:
    """The `<!-- sdlc:artifact url=.. updated=.. session=.. -->` attrs in an issue body."""
    m = ARTIFACT_MARKER.search(body or "")
    return dict(_MARKER_ATTR.findall(m.group(1))) if m else None


def _local_time(value) -> str:
    dt = _parse_ts(value) if isinstance(value, str) else value
    if dt is None:
        return "unknown"
    minutes = int(_artifacts().get("utcOffsetMinutes", 0))
    sign = "+" if minutes >= 0 else "-"
    return (dt + timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M") + \
        f" UTC{sign}{abs(minutes) // 60:02d}:{abs(minutes) % 60:02d}"


def _url(n: int) -> str:
    return f"https://github.com/{_OWNER}/{_NAME}/issues/{n}"


def _pr_url(n: int) -> str:
    return f"https://github.com/{_OWNER}/{_NAME}/pull/{n}"


def _link(issue: dict) -> str:
    return _a(_url(issue["number"]), f"#{issue['number']} {issue.get('title') or ''}".rstrip())


def summary(body: Optional[str], limit: int = 280) -> str:
    """The body's `## Goal` (else first) prose paragraph, plain and shortened: the unit in one
    human line."""
    text = re.sub(r"<!--.*?-->", "", body or "", flags=re.S)
    goal = re.search(r"^## (?:Goal|Summary)\s*$(.*?)(?=^## |\Z)", text, re.M | re.S)
    for para in re.split(r"\n\s*\n", goal.group(1) if goal else text):
        para = " ".join(re.sub(r"^\s*[-*] ", "", para, flags=re.M).split())
        if para and not para.startswith(("#", "---", "_Generated", "|", "<", "```")):
            para = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", para).replace("**", "")
            return para if len(para) <= limit else para[:limit].rsplit(" ", 1)[0] + "…"
    return ""


def _waiting(gh, issues: list, prs: dict) -> list:
    """`<li>`s for the operator: open gates and needs-human units (with the recorded reason)."""
    lines = []
    for i in issues:
        status = pipeline_status(i)
        if i["state"] != "OPEN":
            continue
        if status in GATE_PENDING_STATUSES:
            pr = prs.get(i["number"])
            ask = GATE_WORDS.get(current_stage(i) or "", "Review and approve the PR")
            lines.append(f"<li><b>{_e(ask)}</b>: {_link(i)}"
                         + (f" ({_a(_pr_url(pr), f'PR #{pr}')})" if pr else "") + "</li>")
        elif status == "needs-human":
            reason = None
            for c in reversed(gh.issue_view(i["number"]).get("comments", [])):
                m = _NEEDS_HUMAN_REASON.search(c.get("body") or "")
                if m:
                    reason = m.group(1).strip()
                    break
            lines.append(f"<li><b>Needs your answer</b>: {_link(i)}"
                         + (f" — {_e(summary(reason, 140))}" if reason else "") + "</li>")
    return lines


def _git(*args: str, text: bool = True):
    try:
        out = subprocess.run(["git", "-C", config_repo_root(), *args], capture_output=True,
                             text=text, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout if out.returncode == 0 else None


def mockup_files(gh, issue: dict) -> tuple:
    """`(ref, [paths])` of a unit's committed mockups, else its parent's: the first of its own
    branch, its Epic branch or HEAD that holds `<docRoot>/issue-<n>/mockups/`. Best effort."""
    parent = (issue.get("parent") or {}).get("number")
    for n in [issue["number"], *([parent] if parent else [])]:
        d = f"{doc_root_for(n, gh)}/issue-{n}/mockups/"
        for ref in (f"origin/{issue_branch(n)}", f"origin/{epic_branch(n)}", "HEAD"):
            names = [p for p in (_git("ls-tree", "--name-only", ref, "--", d) or "").split("\n")
                     if _IMAGE.search(p) or p.endswith(".html")]
            if names:
                return ref, sorted(names)
    return None, []


def _mockup_set(names: list, room: int) -> tuple:
    """`(shown, copied)`: images when the set has any, else its HTML pages, which need every
    sibling file (their css, scripts, images) beside them."""
    imgs = [p for p in names if _IMAGE.search(p)]
    if imgs:
        return imgs[:room], imgs[:room]
    pages = [p for p in names if p.endswith(".html") and not p.endswith("/demo.html")] or names
    return pages[:room], None


def _running_card(gh, issue: dict, prs: dict, shots: list) -> str:
    """One running unit: what it is, what it is doing now, its PR and its mockups. Appends
    `(as, ref, path)` to `shots` for every file its mockups need."""
    n, stage = issue["number"], current_stage(issue)
    pr = prs.get(n)
    doing = STAGE_WORDS.get(stage or "", "In progress")
    out = [f'<article class="card"><h3>{_link(issue)}</h3><p class="stage">{_e(doing)}'
           + (f" · {_a(_pr_url(pr), f'PR #{pr}')}" if pr else "") + "</p>"]
    if summary(issue.get("body")):
        out.append(f'<p class="small">{_e(summary(issue.get("body")))}</p>')
    shown_count = sum(1 for s in shots if s[3])
    ref, names = mockup_files(gh, issue) if shown_count < MOCKUPS_TOTAL else (None, [])
    if names:
        shown, copied = _mockup_set(names, min(MOCKUPS_PER_UNIT, MOCKUPS_TOTAL - shown_count))
        d = os.path.dirname(names[0])
        if copied is None:  # HTML pages: the shown ones plus their css, scripts and images
            copied = shown + [p for p in (_git("ls-tree", "--name-only", ref, "--", d + "/") or "")
                              .split("\n") if re.search(r"\.(css|m?js|json|png|jpe?g|webp|gif|svg)$", p)]
        for p in copied:
            shots.append((f"mockups/{n}/{os.path.basename(p)}", ref, p, p in shown))
        figs = []
        for p in shown:
            src, label = f"mockups/{n}/{os.path.basename(p)}", os.path.splitext(os.path.basename(p))[0]
            view = (f'<img src="{_e(src)}" alt="{_e(label)}" loading="lazy">' if _IMAGE.search(p)
                    else f'<div class="frame"><iframe src="{_e(src)}" loading="lazy" title="{_e(label)}"'
                         ' tabindex="-1"></iframe></div>')
            figs.append(f'<figure>{view}<figcaption><a href="{_e(src)}">{_e(label)}</a>'
                        "</figcaption></figure>")
        sha = (_git("rev-parse", ref) or "").strip()
        more = (f'<p class="small">{_a(f"https://github.com/{_OWNER}/{_NAME}/tree/{sha}/{d}", f"All {len(names)} mockups")}</p>'
                if sha else "")
        out.append(f'<div class="shots">{"".join(figs)}</div>{more}')
    return "".join(out) + "</article>"


def _page(title: str, body: str) -> str:
    return ('<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>{_e(title)}</title>"
            '<meta name="claude:search" content="A read-only live status board for a software '
            "delivery pipeline. It shows what is running now, what waits on the operator, and "
            'mockups of the screens being built.">'
            '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Manrope:wght@400;700&display=swap">'
            f"<style>{_STYLE}</style></head><body>{body}</body></html>")


def _write(out_dir: str, page: str, shots: list) -> list:
    """Write `index.html` and the mockups into a fresh `out_dir`; the publish_files list."""
    shutil.rmtree(out_dir, ignore_errors=True)
    os.makedirs(out_dir, exist_ok=True)
    files = [{"as": "index.html", "path": os.path.join(out_dir, "index.html")}]
    with open(files[0]["path"], "w") as f:
        f.write(page)
    for name, ref, path, _ in shots:
        data = _git("show", f"{ref}:{path}", text=False)
        if data:
            os.makedirs(os.path.dirname(os.path.join(out_dir, name)), exist_ok=True)
            with open(os.path.join(out_dir, name), "wb") as f:
                f.write(data)
            files.append({"as": name, "path": os.path.join(out_dir, name)})
    return files


def board_dir(name: str) -> str:
    """`<git common dir>/sdlc-board/<name>`: inside the repo's folder, never committed."""
    common = (_git("rev-parse", "--git-common-dir") or ".git").strip()
    return os.path.join(os.path.abspath(os.path.join(config_repo_root(), common)), "sdlc-board", name)


def cmd_status_board(gh, number: Optional[int] = None, index: bool = False,
                     now: Optional[datetime] = None, out_dir: Optional[str] = None) -> dict:
    """An Initiative's or Epic's board (or with `index` the index of every open unit with a
    published board). With `out_dir`, writes the page and its mockups there and returns the
    publish_files list as `files`; else returns `html`. Never mutates GitHub."""
    off = _disabled()
    if off:
        return off
    now = now or _utc_now()
    if index:
        return _index(gh, now, out_dir)
    if number is None:
        raise GhError("status-board needs an Initiative or Epic number, or --index")
    all_issues = gh.issue_list()
    issue = next((i for i in all_issues if i["number"] == number), None)
    if issue is None or not (is_epic(issue) or is_initiative(issue)):
        raise GhError(f"#{number} is not an Epic or Initiative")
    kind = "initiative" if is_initiative(issue) else "epic"
    kids = [i for i in all_issues if (i.get("parent") or {}).get("number") == number]
    tree = _descendants(all_issues, number)
    heads = {}
    for k in [issue, *tree]:
        heads[issue_branch(k["number"])] = heads[epic_branch(k["number"])] = k["number"]
    prs = {heads[p["headRefName"]]: p["number"] for p in gh.open_prs()
           if p.get("headRefName") in heads}
    waiting = _waiting(gh, [issue, *tree], prs)
    running = [i for i in tree if i["state"] == "OPEN" and pipeline_status(i) == "in-progress"]
    blocked = [i for i in tree if i["state"] == "OPEN" and pipeline_status(i) == "blocked"]
    done = sum(1 for k in kids if k["state"] == "CLOSED")
    noun = "Epics" if kind == "initiative" else "Tasks"
    queued = sum(1 for k in kids if k["state"] == "OPEN" and pipeline_status(k) in (None, "todo"))

    # Group running units by the Epic they belong to (an Epic board is one group).
    groups = {}
    if kind == "initiative":
        epic_of = {}
        for e in (k for k in kids if is_epic(k)):
            for d in _descendants(all_issues, e["number"]):
                epic_of[d["number"]] = e
        for r in running:
            groups.setdefault(epic_of.get(r["number"], issue)["number"], []).append(r)
    else:
        groups[number] = running
    shots: list = []
    sections = []
    for g, units in groups.items():
        head = "" if g == number else \
            f"<h3>{_link(next(k for k in kids if k['number'] == g))}</h3>"
        sections.append(head + "".join(_running_card(gh, u, prs, shots) for u in units))

    stat = lambda v, label: f"<div><b>{v}</b>{_e(label)}</div>"
    body = [f'<header class="band"><p class="meta">{kind.capitalize()} · updated '
            f"{_e(_local_time(now))} · read-only, answer in the session</p>"
            f"<h1>{_link(issue)}</h1>",
            f'<p class="sum">{_e(summary(issue.get("body")))}</p>' if summary(issue.get("body")) else "",
            '<div class="stats">' + stat(f"{done}/{len(kids)}", f"{noun} done")
            + stat(len(running), "running now") + stat(len(waiting), "waiting on you")
            + stat(queued, "queued") + "</div></header><main class=\"band\">"]
    if waiting:
        body.append('<h2>Waiting on you</h2><ul class="wait">' + "".join(waiting) + "</ul>")
    body.append("<h2>Running now</h2>" + ("".join(sections) if running
                                          else '<p class="small">Nothing is running.</p>'))
    if blocked:
        body.append('<h2 class="blocked">Blocked</h2><ul>'
                    + "".join(f"<li>{_link(b)}</li>" for b in blocked) + "</ul>")
    foot = [f"<li>{line}</li>" for line in _session_lines(issue, gh.issue_view(number).get("comments", []))]
    if kind == "initiative" and _artifacts().get("indexUrl"):
        foot.append(f"<li>{_a(_artifacts()['indexUrl'], 'All running boards')}</li>")
    body.append('<h2>Session</h2><ul class="small">' + "".join(foot) + "</ul></main>")

    marker = artifact_marker(issue.get("body")) or {}
    title = f"{kind.capitalize()} #{number} {issue.get('title') or ''}".rstrip()
    page = _page(title, "".join(body))
    out = {"enabled": True, "number": number, "kind": kind, "title": title,
           "artifact_url": marker.get("url"), "waiting": len(waiting), "running": len(running)}
    if out_dir:
        return {**out, "files": _write(out_dir, page, shots)}
    return {**out, "html": page, "mockups": [s[0] for s in shots]}


def _session_lines(issue: dict, comments: list) -> list:
    lines = []
    cloud = latest_cloud_session(comments)
    if cloud and not cloud["ended"]:
        where = cloud.get("url") or cloud.get("id")
        lines.append(f"Cloud session {_a(where, where) if where else ''} (state "
                     f"{_e(cloud.get('state') or 'working')}, last heartbeat "
                     f"{_e(_local_time(cloud.get('heartbeat') or cloud.get('launched')))})")
    marker = artifact_marker(issue.get("body"))
    if marker and marker.get("updated"):
        lines.append(f"Board last published {_e(_local_time(marker['updated']))} by "
                     f"{_e(marker.get('session') or 'a local session')}")
    return lines or ["No live session on record."]


def _index(gh, now: datetime, out_dir: Optional[str]) -> dict:
    rows = []
    for i in gh.issue_list():
        marker = artifact_marker(i.get("body"))
        if i["state"] == "OPEN" and marker and marker.get("url") \
                and (is_epic(i) or is_initiative(i)):
            rows.append({"number": i["number"], "title": i.get("title"),
                         "kind": "initiative" if is_initiative(i) else "epic",
                         "url": marker["url"], "updated": marker.get("updated"),
                         "session": marker.get("session")})
    rows.sort(key=lambda r: r.get("updated") or "", reverse=True)
    trs = "".join(f"<tr><td>{r['kind'].capitalize()} {_a(_url(r['number']), '#%d %s' % (r['number'], r['title'] or ''))}"
                  f"</td><td>{_a(r['url'], 'board')}</td><td>{_e(r.get('session') or 'local')}</td>"
                  f"<td>{_e(_local_time(r.get('updated')))}</td></tr>" for r in rows) \
        or "<tr><td>None</td><td></td><td></td><td></td></tr>"
    title = "Running Initiatives and Epics"
    page = _page(title, f'<header class="band"><p class="meta">Updated {_e(_local_time(now))}</p>'
                        f"<h1>{title}</h1></header><main class=\"band\"><table><tr><th>Unit</th>"
                        f"<th>Board</th><th>Session</th><th>Last update</th></tr>{trs}</table></main>")
    out = {"enabled": True, "index": True, "title": title,
           "artifact_url": _artifacts().get("indexUrl"), "units": rows}
    if out_dir:
        return {**out, "files": _write(out_dir, page, [])}
    return {**out, "html": page}


def board_state(all_issues: list, number: int) -> str:
    """A short hash of the unit's tree (state, status, stage): it changes when a unit moves."""
    tree = [i for i in all_issues if i["number"] == number] + _descendants(all_issues, number)
    sig = sorted((i["number"], i.get("state"), pipeline_status(i), current_stage(i)) for i in tree)
    return hashlib.sha1(repr(sig).encode()).hexdigest()[:10]


def board_due(issue: Optional[dict], run_id: Optional[str],
              all_issues: Optional[list] = None) -> dict:
    """`{"board_due": {...}}` when the unit's board needs a publish: none yet, none recorded
    under `run_id` (set-artifact's `run=`), or, given `all_issues`, a unit moved since the
    recorded `state=`. `{}` when artifacts are off."""
    if _disabled() or not issue:
        return {}
    n = issue["number"]
    marker = artifact_marker(issue.get("body"))
    if not marker:
        why = "no board yet"
    elif run_id and marker.get("run") != run_id:
        why = "first publish of this run"
    elif all_issues and marker.get("state") and marker["state"] != board_state(all_issues, n):
        why = "a unit changed stage or status since the last publish"
    else:
        return {}
    return {"board_due": {
        "number": n, "why": why,
        "commands": [f"status-board {n} --out <scratchpad>/sdlc-board/{n}",
                     "status-board --index --out <scratchpad>/sdlc-board/index",
                     f"set-artifact {n} --url <url>" + (f" --run-id {run_id}" if run_id else "")],
        "see": "references/cloud-mode.md, \"Status board\""}}


def cmd_set_artifact(gh, number: int, url: str, now: Optional[datetime] = None,
                     run_id: Optional[str] = None) -> dict:
    """Record the board's url (and this publish's time, session and run) in the issue's body
    marker, replacing any earlier one."""
    if not re.fullmatch(r"https://[^\s\"'<>]+", url or ""):
        raise GhError(f"--url must be an https url without spaces, got {url!r}")
    unit = gh.issue_epic_info(number)
    if not (is_epic(unit) or is_initiative(unit)):
        raise GhError(f"#{number} is not an Epic or Initiative")
    session = own_session_id() or "local"
    run = f" run={run_id}" if run_id else ""
    state = board_state(gh.issue_list(), number)
    marker = (f"<!-- sdlc:artifact url={url} updated={_iso(now or _utc_now())} "
              f"session={session}{run} state={state} -->")
    body = gh.issue_view(number).get("body") or ""
    body = ARTIFACT_MARKER.sub(lambda _: marker, body, count=1) if ARTIFACT_MARKER.search(body) \
        else body.rstrip() + "\n\n" + marker
    gh.issue_set_body(number, body)
    return {"number": number, "recorded": True, "url": url, "session": session}
