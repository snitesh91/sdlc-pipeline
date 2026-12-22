"""The RTB Epics: which long-lived standing Epic takes a product's backlog work for a milestone,
and its rollover before GitHub's sub-issue cap (references/epics.md, "The 100-sub-issue cap")."""
from __future__ import annotations

import re
from typing import Optional

from .config import LABELS
from .github import GhError, GitHub
from .units import (
    _resolve_doc_roots, has_label, is_bugs_epic, is_epic, is_epic_legacy, is_epic_standing,
    is_release_epic, label_names,
)
from .park import pipeline_owned_label
from .issue_admin import SUB_ISSUE_CAP, cmd_create_issue

# Roll over before the cap: other sessions file into the same Epic at the same time.
RTB_ROLLOVER_AT = 95
DEFAULT_PRODUCT = "default"  # an Epic no `docRoots` entry matches
_CONTINUES = re.compile(r"<!-- sdlc:rtb-continues #(\d+) -->")


def _rtb_rows(gh: GitHub) -> list:
    """Every open parentless standing Epic with a milestone (never a Bugs or Release Epic), minus
    those another listed one continues."""
    epics = [i for i in gh.issue_list()
             if i["state"] == "OPEN" and is_epic(i) and is_epic_standing(i)
             and not is_epic_legacy(i) and not i.get("parent") and i.get("milestone")
             and not is_bugs_epic(i) and not is_release_epic(i)]
    continued = {int(n) for i in epics for n in _CONTINUES.findall(i.get("body") or "")}
    rows = []
    for i in sorted(epics, key=lambda i: i["number"]):
        if i["number"] in continued:
            continue
        total = gh.sub_issue_total(i["number"])
        rows.append({
            "product": _resolve_doc_roots([(i["number"], label_names(i))])["product"]
            or DEFAULT_PRODUCT,
            "milestone": i["milestone"], "hotfix": has_label(i, LABELS["hotfix"]),
            "epic": i["number"], "title": i["title"], "sub_issues": total,
            "free": max(0, SUB_ISSUE_CAP - total)})
    return rows


def cmd_rtb(gh: GitHub, milestone: Optional[str] = None, product: Optional[str] = None,
            hotfix: bool = False) -> dict:
    """The current RTB Epics. With `milestone`, the one `epic` that takes new work there, a
    `hotfix`-labelled one only with `hotfix`; of several, the only one below the rollover point.
    None or several left: `refused`, naming the `candidates`. Read-only."""
    rows = _rtb_rows(gh)
    found = [r for r in rows if product is None or r["product"].lower() == product.lower()]
    if milestone is None:
        return {"rtb": [r for r in found if r["hotfix"] or not hotfix]}
    found = [r for r in found if r["milestone"].lower() == milestone.lower()
             and r["hotfix"] == hotfix]
    if len(found) > 1 and len({r["product"] for r in found}) == 1:
        room = [r for r in found if r["sub_issues"] < RTB_ROLLOVER_AT]
        found = room if len(room) == 1 else found
    if len(found) == 1:
        return found[0]
    what = (f"open {'hotfix ' if hotfix else ''}RTB Epic for milestone {milestone!r}"
            + (f", product {product!r}" if product else ""))
    if found:
        return {"refused": True, "candidates": found,
                "reason": f"several {what}: {', '.join('#%d' % r['epic'] for r in found)} -- "
                          f"narrow with --product, or close the one that is not in use"}
    return {"refused": True, "candidates": rows,
            "reason": f"no {what} (a standing Epic with no parent and that milestone); "
                      f"`candidates` lists every RTB Epic"}


def _next_title(title: str) -> str:
    """`title` with its last `(<n>)` bumped, else ` (2)` appended."""
    counters = list(re.finditer(r"\((\d+)\)", title))
    if not counters:
        return f"{title} (2)"
    m = counters[-1]
    return f"{title[:m.start()]}({int(m.group(1)) + 1}){title[m.end():]}"


def _roll_over(gh: GitHub, epic: int) -> dict:
    """Create the RTB Epic that continues `epic` (same milestone, type and labels but the
    pipeline's own; the body carries over) and link the two. `epic` stays open."""
    # shortcut: two sessions rolling over at the same moment make two successors; `rtb` then
    # refuses and names both. Lock on GitHub if that ever happens.
    old = gh.issue_view(epic)
    scope = re.sub(r"\n*Continues #\d+\.\s*<!-- sdlc:rtb-continues #\d+ -->", "",
                   old.get("body") or "").strip()
    created = cmd_create_issue(
        gh, _next_title(old["title"]),
        f"{scope}\n\nContinues #{epic}. <!-- sdlc:rtb-continues #{epic} -->".lstrip(), None,
        sorted(l for l in label_names(old) if not pipeline_owned_label(l)), "Epic",
        milestone=gh.milestone_number(epic))
    if created.get("ok") is not False:
        gh.issue_comment(epic, f"This RTB Epic is nearly full. New work goes to "
                               f"#{created['issue']}; open items here stay until they finish.")
    return created


def cmd_create_rtb_issue(gh: GitHub, milestone: str, title: str, body: str, labels: list,
                         type_name: str = "Task", priority: Optional[str] = None,
                         effort: Optional[str] = None, blocked_by: Optional[list] = None,
                         product: Optional[str] = None, hotfix: bool = False) -> dict:
    """`create-issue` under the RTB Epic `cmd_rtb` names, after rolling it over when it is
    nearly full (`rolled_over_from`). Creates nothing when `cmd_rtb` refuses."""
    target = cmd_rtb(gh, milestone, product, hotfix)
    if target.get("refused"):
        return target
    parent, rolled = target["epic"], {}
    if target["sub_issues"] >= RTB_ROLLOVER_AT:
        successor = _roll_over(gh, parent)
        if successor.get("ok") is False:
            return {**successor, "rolled_over_from": parent,
                    "reason": f"{successor['reason']} It is the successor of RTB Epic #{parent}: "
                              f"finish it first, then re-run this command; nothing else was filed."}
        rolled, parent = {"rolled_over_from": parent}, successor["issue"]
    return {**cmd_create_issue(gh, title, body, parent, labels, type_name, priority, effort,
                               blocked_by), **rolled}
