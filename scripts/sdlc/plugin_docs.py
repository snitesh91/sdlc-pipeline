"""`ref`: one section of the plugin's own docs, so no session shells out to read them (a shell
read under the plugin directory prompts in a cloud session)."""
from __future__ import annotations

import os
import re
from typing import Optional

from .github import GhError

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
DOC_DIRS = ("references", "agents", "skills")
_HEADING = re.compile(r"(#{1,6})\s+(.*?)\s*$")


def _headings(lines: list) -> list:
    """`(line index, level, title)` of every heading outside a code fence."""
    out, fence = [], None
    for i, line in enumerate(lines):
        mark = line.lstrip()[:3]
        if mark in ("```", "~~~") and fence in (None, mark):
            fence = None if fence else mark
        m = _HEADING.match(line) if fence is None else None
        if m:
            out.append((i, len(m.group(1)), m.group(2)))
    return out


def cmd_ref(name: str, heading: Optional[str] = None) -> dict:
    """Print `heading`'s section (matched without case, exactly or else as the only heading
    that contains it), or with none the file's headings. `name` is a file of `references/`, or
    a `references/`, `agents/` or `skills/` path; `.md` is optional."""
    rel = name if name.endswith(".md") else name + ".md"
    rel = rel if "/" in rel else f"references/{rel}"
    path = os.path.realpath(os.path.join(PLUGIN_ROOT, rel))
    if not any(path.startswith(os.path.join(PLUGIN_ROOT, d) + os.sep) for d in DOC_DIRS):
        raise GhError(f"ref reads only the plugin's {', '.join(DOC_DIRS)} docs, not {name!r}")
    if not os.path.isfile(path):
        raise GhError(f"no plugin doc {rel}")
    with open(path, encoding="utf-8") as f:
        lines = f.read().splitlines()
    found = _headings(lines)
    if heading is None:
        print("\n".join(lines[i] for i, _, _ in found))
        return {"ok": True, "file": rel}
    want = heading.lstrip("# ").strip().lower()
    hits = [h for h in found if h[2].lower() == want] or [h for h in found if want in h[2].lower()]
    if not want or len(hits) != 1:
        raise GhError(f"{'no' if not hits else len(hits)} heading of {rel} matches {heading!r}; "
                      f"headings: {'; '.join(t for _, _, t in found)}")
    start, level, title = hits[0]
    end = next((i for i, lv, _ in found if i > start and lv <= level), len(lines))
    print("\n".join(lines[start:end]).rstrip())
    return {"ok": True, "file": rel, "heading": title}
