"""Status board: one live artifact page per Initiative / Epic, plus one index of them.

The control plane builds each page from GitHub (the source of truth) on every publish, so a
parallel session's publish never loses another's update; the orchestrator publishes the `html`
with the claude-artifacts MCP server and records the url with `set-artifact`. Read-only for the operator: answers
still go to the session (references/cloud-mode.md, "Status board")."""
from __future__ import annotations

import html
import re
from datetime import datetime, timedelta
from typing import Optional

from .config import GATE_PENDING_STATUSES, PIPELINE, _NAME, _OWNER, issue_branch
from .github import GhError
from .units import current_stage, is_epic, is_initiative, pipeline_status
from .evidence import _NEEDS_HUMAN_REASON
from .cloud import (_MARKER_ATTR, _descendants, _iso, _parse_ts, _utc_now, latest_cloud_session,
                    own_session_id)

ARTIFACT_MARKER = re.compile(r"<!-- sdlc:artifact ([^>]*?) -->")
_MD_LINK = re.compile(r"\[([^\]]*)\]\((https://[^\s()]+)\)")
_STYLE = ("body{font:15px/1.5 system-ui,sans-serif;max-width:60rem;margin:2rem auto;padding:0 1rem}"
          "table{border-collapse:collapse}td,th{border:1px solid #ccc;padding:.3rem .6rem;"
          "text-align:left}")


def _inline(text: str) -> str:
    """Escape (issue titles and reasons are untrusted), then turn https-only links into anchors."""
    out = _MD_LINK.sub(lambda m: f'<a href="{m.group(2)}">{m.group(1)}</a>',
                       html.escape(text))
    return re.sub(r"^_(.*)_$", r"<em>\1</em>", out)


def to_html(title: str, markdown: str) -> str:
    """The board's markdown subset (headings, bullets, tables, links) as one HTML page."""
    body, rows, items = [], [], []

    def flush():
        if items:
            body.append("<ul>" + "".join(f"<li>{i}</li>" for i in items) + "</ul>")
            items.clear()
        if rows:
            head, *rest = rows
            body.append("<table><tr>" + "".join(f"<th>{c}</th>" for c in head) + "</tr>"
                        + "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>"
                                  for r in rest) + "</table>")
            rows.clear()

    for line in markdown.splitlines():
        if line.startswith("|"):
            if not set(line) <= set("|-"):
                # shortcut: a title holding " | " splits its cell; escape pipes if that happens.
                rows.append([_inline(c.strip()) for c in line.strip("|").split(" | ")])
            continue
        if line.startswith("- "):
            items.append(_inline(line[2:]))
            continue
        flush()
        if line.startswith("## "):
            body.append(f"<h2>{_inline(line[3:])}</h2>")
        elif line.startswith("# "):
            body.append(f"<h1>{_inline(line[2:])}</h1>")
        elif line.strip():
            body.append(f"<p>{_inline(line)}</p>")
    flush()
    return (f"<!DOCTYPE html><html><head><meta charset=\"utf-8\"><title>{html.escape(title)}"
            f"</title><style>{_STYLE}</style></head><body>" + "".join(body) + "</body></html>")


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


def _link(issue: dict) -> str:
    return f"[#{issue['number']}]({_url(issue['number'])}) {issue.get('title') or ''}".rstrip()


def _waiting(gh, issues: list) -> list:
    """Lines for the operator: open gates and needs-human units (with the recorded reason)."""
    lines = []
    for i in issues:
        status = pipeline_status(i)
        if i["state"] != "OPEN":
            continue
        if status in GATE_PENDING_STATUSES:
            lines.append(f"- Gate ({status}): {_link(i)}")
        elif status == "needs-human":
            reason = None
            for c in reversed(gh.issue_view(i["number"]).get("comments", [])):
                m = _NEEDS_HUMAN_REASON.search(c.get("body") or "")
                if m:
                    reason = m.group(1).strip()
                    break
            lines.append(f"- Needs you: {_link(i)}" + (f" — {reason}" if reason else ""))
    return lines


def _task_table(kids: list, prs: dict) -> list:
    rows = ["| Unit | Stage | Status | PR |", "|---|---|---|---|"]
    for k in sorted(kids, key=lambda k: k["number"]):
        pr = prs.get(k["number"])
        rows.append(f"| {_link(k)} | {current_stage(k) or '-'} | "
                    f"{'closed' if k['state'] == 'CLOSED' else pipeline_status(k) or '-'} | "
                    f"{f'[#{pr}](https://github.com/{_OWNER}/{_NAME}/pull/{pr})' if pr else '-'} |")
    return rows


def _session_lines(issue: dict, comments: list) -> list:
    lines = []
    cloud = latest_cloud_session(comments)
    if cloud and not cloud["ended"]:
        lines.append(f"- Cloud session: {cloud.get('url') or cloud.get('id')} "
                     f"(state {cloud.get('state') or 'working'}, last heartbeat "
                     f"{_local_time(cloud.get('heartbeat') or cloud.get('launched'))})")
    marker = artifact_marker(issue.get("body"))
    if marker and marker.get("updated"):
        lines.append(f"- Board last published {_local_time(marker['updated'])} by "
                     f"{marker.get('session') or 'a local session'}")
    return lines or ["- No live session on record."]


def cmd_status_board(gh, number: Optional[int] = None, index: bool = False,
                     now: Optional[datetime] = None) -> dict:
    """The page source (markdown) for an Initiative's or Epic's board, or with `index` the
    index of every open Initiative/Epic with a published board. Never mutates."""
    off = _disabled()
    if off:
        return off
    now = now or _utc_now()
    if index:
        return _index(gh, now)
    if number is None:
        raise GhError("status-board needs an Initiative or Epic number, or --index")
    all_issues = gh.issue_list()
    issue = next((i for i in all_issues if i["number"] == number), None)
    if issue is None or not (is_epic(issue) or is_initiative(issue)):
        raise GhError(f"#{number} is not an Epic or Initiative")
    kind = "initiative" if is_initiative(issue) else "epic"
    kids = sorted((i for i in all_issues if (i.get("parent") or {}).get("number") == number),
                  key=lambda i: i["number"])
    tree = _descendants(all_issues, number)
    heads = {issue_branch(k["number"]): k["number"] for k in tree}
    prs = {heads[p["headRefName"]]: p["number"] for p in gh.open_prs()
           if p.get("headRefName") in heads}
    waiting = _waiting(gh, [issue, *tree])
    blocked = [f"- {_link(i)}" for i in tree
               if i["state"] == "OPEN" and pipeline_status(i) == "blocked"]
    closed = sum(1 for k in kids if k["state"] == "CLOSED")
    noun = "Epics" if kind == "initiative" else "Tasks"
    page = [f"# {kind.capitalize()} {_link(issue)}",
            f"_Rebuilt from GitHub {_local_time(now)}. Answer in the session, not here._", "",
            "## Waiting on me", *(waiting or ["Nothing."]), "",
            "## Progress", f"{closed} of {len(kids)} {noun} closed.", "",
            *_task_table(kids, prs), "",
            "## Blockers", *(blocked or ["None."]), "",
            "## Sessions", *_session_lines(issue, gh.issue_view(number).get("comments", [])), "",
            "## Links", f"- Issue: {_url(number)}"]
    if kind == "initiative" and _artifacts().get("indexUrl"):
        page.append(f"- All running boards: {_artifacts()['indexUrl']}")
    marker = artifact_marker(issue.get("body")) or {}
    title = f"{kind.capitalize()} #{number} {issue.get('title') or ''}".rstrip()
    return {"enabled": True, "number": number, "kind": kind, "title": title,
            "artifact_url": marker.get("url"), "waiting": len(waiting),
            "html": to_html(title, "\n".join(page))}


def _index(gh, now: datetime) -> dict:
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
    page = ["# Running Initiatives and Epics",
            f"_Rebuilt from GitHub {_local_time(now)}._", "",
            "| Unit | Board | Session | Last update |", "|---|---|---|---|"]
    page += [f"| {r['kind'].capitalize()} [#{r['number']}]({_url(r['number'])}) {r['title'] or ''} "
             f"| [board]({r['url']}) | {r.get('session') or 'local'} "
             f"| {_local_time(r.get('updated'))} |" for r in rows]
    if not rows:
        page.append("| None | | | |")
    title = "Running Initiatives and Epics"
    return {"enabled": True, "index": True, "title": title,
            "artifact_url": _artifacts().get("indexUrl"), "units": rows,
            "html": to_html(title, "\n".join(page))}


def board_due(issue: Optional[dict], run_id: Optional[str]) -> dict:
    """`{"board_due": {...}}` when the unit's board needs a publish this run: none yet, or
    none recorded under `run_id` (set-artifact's `run=`). `{}` when artifacts are off. The
    prose trigger alone was skipped (retro 2026-12-10), so `next-action` carries this."""
    if _disabled() or not issue:
        return {}
    marker = artifact_marker(issue.get("body"))
    if marker and (not run_id or marker.get("run") == run_id):
        return {}
    n = issue["number"]
    return {"board_due": {
        "number": n, "why": "no board yet" if not marker else "first publish of this run",
        "commands": [f"status-board {n}", "status-board --index",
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
    marker = (f"<!-- sdlc:artifact url={url} updated={_iso(now or _utc_now())} "
              f"session={session}{run} -->")
    body = gh.issue_view(number).get("body") or ""
    body = ARTIFACT_MARKER.sub(lambda _: marker, body, count=1) if ARTIFACT_MARKER.search(body) \
        else body.rstrip() + "\n\n" + marker
    gh.issue_set_body(number, body)
    return {"number": number, "recorded": True, "url": url, "session": session}
