"""Epic #8773: after a container restart, agents' results were not delivered; the orchestrator
parsed transcripts by hand. `agent-result` reads them."""
import json

from sdlc.agent_result import cmd_agent_result


def _write(tmp_path, entries):
    p = tmp_path / "agent-a1.jsonl"
    p.write_text("\n".join(json.dumps(e) for e in entries) + "\nnot json\n")
    return str(p)


def _asst(*blocks):
    return {"type": "assistant", "message": {"role": "assistant", "content": list(blocks)}}


def test_reads_the_last_sdlc_result(tmp_path):
    path = _write(tmp_path, [
        {"type": "user", "message": {"role": "user", "content": "brief"}},
        _asst({"type": "text", "text": 'SDLC-RESULT: {"issue": 5, "stage": "development", "outcome": "blocked"}'}),
        _asst({"type": "text", "text": 'HEAD x\nSDLC-RESULT: {"issue": 5, "stage": "development", "outcome": "done"}'}),
        _asst({"type": "text", "text": "trailing note"}),
    ])
    out = cmd_agent_result(path)
    assert out["result"] == {"issue": 5, "stage": "development", "outcome": "done"}
    assert out["text"].startswith("HEAD x")


def test_reads_a_handback_and_says_none_when_there_is_no_result(tmp_path):
    path = _write(tmp_path, [_asst({"type": "tool_use", "name": "SubagentHandback", "input": {
        "message": 'SDLC-RESULT: {"issue": 7, "stage": "pr-review", "outcome": "clean"}'}})])
    assert cmd_agent_result(path)["result"]["outcome"] == "clean"
    path = _write(tmp_path, [_asst({"type": "text", "text": "still working"})])
    assert cmd_agent_result(path) == {"file": path, "result": None, "text": "still working"}
