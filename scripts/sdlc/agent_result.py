"""`agent-result`: a finished agent's final text and `SDLC-RESULT` from its transcript, for an
agent whose completion notification a container restart dropped."""
from __future__ import annotations

import json
import re

RESULT_RE = re.compile(r"SDLC-RESULT:\s*(\{.*\})")


def _text(content) -> str:
    """The message's text blocks, plus any SubagentHandback message."""
    if isinstance(content, str):
        return content
    parts = []
    for b in content if isinstance(content, list) else []:
        if not isinstance(b, dict):
            continue
        if b.get("type") == "text":
            parts.append(b.get("text", ""))
        elif b.get("type") == "tool_use" and b.get("name") == "SubagentHandback":
            parts.append(str((b.get("input") or {}).get("message") or ""))
    return "\n".join(p for p in parts if p)


def cmd_agent_result(path: str) -> dict:
    """The transcript's last assistant text that carries `SDLC-RESULT`, else its last
    assistant text. `result` is the parsed JSON, or None when the agent sent none."""
    last, found = "", None
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            msg = entry.get("message") if isinstance(entry, dict) else None
            if not isinstance(msg, dict) or (msg.get("role") or entry.get("type")) != "assistant":
                continue
            text = _text(msg.get("content"))
            if text:
                last = text
                if RESULT_RE.search(text):
                    found = text
    text = found or last
    matches = RESULT_RE.findall(text)
    try:
        result = json.loads(matches[-1]) if matches else None
    except ValueError:
        result = None
    return {"file": path, "result": result, "text": text[-1500:]}
