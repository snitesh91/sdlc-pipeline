"""Shared helpers for the sdlc plugin hooks. Stdlib only."""
import json
import os
import re
import sys
import time

CONFIG_NAME = "sdlc-pipeline.config.json"
CONFIG_DIRS = ("", ".config", ".claude")  # same lookup places as sdlc_next.py
HEADER_RE = re.compile(r"\b([A-Z]+):\s*(\S+)")
# A SendMessage resume reaches the agent as "The coordinator sent a message while you were
# working:\n<brief>", which pushes the brief's header off the first line.
RESUME_WRAPPER_RE = re.compile(r"\A[^\n]*sent a message while you were working:[ \t]*\n")
OUTCOMES = ("done", "done-with-concerns", "clean", "rework", "blocked", "needs-human", "failed")
# `done-with-concerns` (development) carries a one-line `"concern"` pr-review checks first.
CONCERN_CAP = 200
RESULT_PREFIX = "SDLC-RESULT:"
RESULT_FORMAT = (RESULT_PREFIX + ' {"issue": <n>, "stage": "<stage>", "outcome": "'
                 + "|".join(OUTCOMES) + '"}')
# A standing child's flow; an optional `"next"` recommends one of these with a `"why"` of at
# most WHY_CAP chars.
STANDING_FLOW = ("product", "product-review", "architecture", "arch-review", "development",
                 "pr-review")
NEXT_STAGES = STANDING_FLOW
WHY_CAP = 120


def read_input() -> dict:
    try:
        data = json.load(sys.stdin)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def repo_config(cwd: str):
    """The driven repo's config, found as sdlc_next.py's `_find_config` finds it
    ($SDLC_CONFIG, else walking up from cwd), or None outside an sdlc repo."""
    cwd = os.path.abspath(cwd or os.getcwd())
    env = os.environ.get("SDLC_CONFIG")
    if env:
        path = os.path.join(cwd, os.path.expanduser(env))
        return path if os.path.isfile(path) else None
    while True:
        for sub in CONFIG_DIRS:
            path = os.path.join(cwd, sub, CONFIG_NAME)
            if os.path.isfile(path):
                return path
        parent = os.path.dirname(cwd)
        if parent == cwd:
            return None
        cwd = parent


def load_json(path: str) -> dict:
    """The JSON object at `path`, or {} when it is missing, unreadable or not an object."""
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def runs_dir(config: dict) -> str:
    """The control plane's run-state directory, as sdlc_next.py's `_run_state_dir` finds it."""
    worktrees = ((config.get("pipeline") or {}).get("worktrees") or {})
    return os.environ.get("SDLC_RUNS_DIR") or os.path.join(worktrees.get("root", "/tmp"),
                                                           ".sdlc-runs")


def run_states(config: dict, session_id: str, max_age: float = None) -> list:
    """This session's control-plane run states, newest first; the directory is found as
    sdlc_next.py's `_run_state_dir` finds it. With `max_age` (seconds), only files written
    that recently: nothing deletes a state file when its run ends."""
    root = runs_dir(config)
    try:
        paths = sorted((os.path.join(root, n) for n in os.listdir(root) if n.endswith(".json")),
                       key=os.path.getmtime, reverse=True)
        if max_age is not None:
            now = time.time()
            paths = [p for p in paths if now - os.path.getmtime(p) <= max_age]
    except OSError:
        return []
    states = [load_json(p) for p in paths]
    return [s for s in states if session_id and s.get("session_id") == session_id]


HEARTBEAT_SECONDS = 600


def heartbeat(config: dict, session_id: str) -> None:
    """Re-stamp this session's live run-state files: a long stage writes no state, and the run
    lock (`liveWindowMinutes` from the last write) must not lapse while the run still acts.
    A file past the window (a released or dead run) is never revived."""
    if not session_id:
        return
    try:
        window = float(((config.get("pipeline") or {}).get("resume") or {})
                       .get("liveWindowMinutes", 30)) * 60
        root = runs_dir(config)
        now = time.time()
        for name in os.listdir(root):
            path = os.path.join(root, name)
            if not name.endswith(".json") or \
                    not HEARTBEAT_SECONDS <= now - os.path.getmtime(path) < window:
                continue
            state = load_json(path)
            if state.get("session_id") == session_id and not state.get("closed"):
                os.utime(path)
    except (OSError, TypeError, ValueError):
        pass


def plugin_root() -> str:
    return os.environ.get("CLAUDE_PLUGIN_ROOT") or os.path.dirname(
        os.path.dirname(os.path.abspath(__file__)))


def plugin_data_dir() -> str:
    """Hook state lives here, never in the driven repo's tree (the control plane refuses dirty trees).

    Hooks get $CLAUDE_PLUGIN_DATA; a Bash call (`sdlc_metrics.py`) does not, so an installed
    plugin derives the same `<plugin>-<marketplace>` directory from its cache path."""
    env = os.environ.get("CLAUDE_PLUGIN_DATA")
    if env:
        return env
    parts = os.path.normpath(plugin_root()).split(os.sep)
    if len(parts) > 5 and parts[-4] == "cache" and parts[-5] == "plugins":
        plugins_dir = os.sep.join(parts[:-4])
        return os.path.join(plugins_dir, "data", f"{parts[-2]}-{parts[-3]}")
    return os.path.join(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude"),
                        "plugins", "data", "sdlc")


def policy_file() -> dict:
    return load_json(os.path.join(os.path.dirname(os.path.abspath(__file__)), "model_policy.json"))


def model_policy(config: dict) -> dict:
    """hooks/model_policy.json with the config's `pipeline.models` / `fanout` / `tiers` /
    `consult` / `efforts` merged over it per role, as sdlc_next.py's `show-config` reports it; `explore` as shipped."""
    policy = policy_file()
    user = config.get("pipeline") if isinstance(config.get("pipeline"), dict) else {}
    merged = {key: {**(policy.get(key) or {}), **(user.get(key) or {})}
              for key in ("models", "fanout", "tiers", "consult", "efforts")}
    # A role the config pins in `models` but not in `tiers` runs untiered.
    for role in set(user.get("models") or {}) - set(user.get("tiers") or {}):
        merged["tiers"].pop(role, None)
    return {**merged, "explore": policy.get("explore") or []}


def orchestrator_model(config: dict) -> str:
    """The config's `pipeline.orchestrator.model`, else the policy's orchestrator model."""
    user = config.get("pipeline") if isinstance(config.get("pipeline"), dict) else {}
    custom = (user.get("orchestrator") or {}).get("model") if isinstance(user.get("orchestrator"), dict) else None
    if isinstance(custom, str) and custom.strip():
        return custom.strip()
    return (policy_file().get("orchestrator") or {}).get("model") or "sonnet"


def cloud_session() -> bool:
    """Whether this is a Claude Code cloud session, as sdlc_next.py's `session_placement`
    decides it: `SDLC_PLACEMENT`, else a truthy `CLAUDE_CODE_REMOTE`."""
    explicit = os.environ.get("SDLC_PLACEMENT", "").strip().lower()
    if explicit:
        return explicit == "cloud"
    return os.environ.get("CLAUDE_CODE_REMOTE", "").strip().lower() in ("true", "1")


def sdlc_role(agent_type) -> str:
    """`<role>` for an `sdlc:<role>` agent type, else ""."""
    agent_type = str(agent_type or "")
    return agent_type[len("sdlc:"):] if agent_type.startswith("sdlc:") else ""


# arch-review / lld-review: the stage names a design-review fan-out child names its parent by.
REVIEW_ROLES = {"product-review", "design-review", "pr-review", "arch-review", "lld-review"}
# A non-sdlc subagent a review role launched (a fan-out axis): agent_guard stamps
# `PARENT: <review role>` on its prompt's first line, and the guards hold it read-only.
REVIEW_CHILD = "review-child"


def review_child_role(data: dict) -> str:
    """REVIEW_CHILD for a non-sdlc subagent whose prompt carries a review role's `PARENT:`
    header, else "" (the main thread, an sdlc agent, any other subagent)."""
    if not data.get("agent_id") or sdlc_role(data.get("agent_type")):
        return ""
    header = prompt_header(first_prompt(agent_transcript(data)))
    return REVIEW_CHILD if header.get("parent") in REVIEW_ROLES else ""


def prompt_header(prompt) -> dict:
    """`KEY: value` pairs on a prompt's first line (`ROLE: arch-review ISSUE: 5`)."""
    first = str(prompt or "").lstrip().split("\n", 1)[0]
    return {k.lower(): v.strip("`#*") for k, v in HEADER_RE.findall(first)}


def agent_transcript(data: dict) -> str:
    """An agent's own transcript, `<session>/subagents/agent-<id>.jsonl`, from a hook payload's
    session `transcript_path` and `agent_id`."""
    path, agent = str(data.get("transcript_path") or ""), os.path.basename(str(data["agent_id"]))
    if path.endswith(f"agent-{agent}.jsonl"):
        return path
    return os.path.join(path[:-len(".jsonl")], "subagents", f"agent-{agent}.jsonl")


def message_text(content) -> str:
    """The text blocks of a transcript message's content."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content
                         if isinstance(b, dict) and b.get("type") == "text")
    return ""


HANDBACK_TOOL = "SubagentHandback"


def handback_message(content):
    """`input.message` of the last SubagentHandback tool_use in a message's content, or None."""
    found = None
    if isinstance(content, list):
        for b in content:
            if (isinstance(b, dict) and b.get("type") == "tool_use"
                    and b.get("name") == HANDBACK_TOOL):
                msg = (b.get("input") or {}).get("message")
                found = msg if isinstance(msg, str) else found
    return found


def is_tool_result(content) -> bool:
    return isinstance(content, list) and any(
        isinstance(b, dict) and b.get("type") == "tool_result" for b in content)


def result_text(text, handback):
    """`text` when it holds a valid SDLC-RESULT; else the handback message, when there is one.
    An agent that ends with SubagentHandback puts its result there, not in a text block."""
    if handback is None or sdlc_result(text)[0] is not None:
        return text
    return handback


def latest_header_prompt(transcript: str, key: str = "issue") -> str:
    """The last user text message whose first line carries a `<KEY>: <value>` header (a
    resumed agent's new brief rebinds it), else the first prompt. Tool results carry no text
    blocks, so only the orchestrator's own messages count."""
    found = ""
    try:
        with open(transcript) as f:
            for line in f:
                if '"user"' not in line:
                    continue
                entry = json.loads(line)
                msg = entry.get("message") if isinstance(entry, dict) else None
                if isinstance(msg, dict) and msg.get("role") == "user":
                    text = RESUME_WRAPPER_RE.sub("", message_text(msg.get("content")), count=1)
                    if prompt_header(text).get(key):
                        found = text
    except (OSError, ValueError):
        pass
    return found or first_prompt(transcript)


def first_prompt(transcript: str) -> str:
    """The first user message of a transcript (a subagent's delegation prompt), or ""."""
    try:
        with open(transcript) as f:
            for line in f:
                if '"user"' not in line:
                    continue
                entry = json.loads(line)
                msg = entry.get("message") if isinstance(entry, dict) else None
                if isinstance(msg, dict) and msg.get("role") == "user":
                    return message_text(msg.get("content"))
    except (OSError, ValueError):
        pass
    return ""


def sdlc_result(text: str):
    """(result, None) for the last valid-looking SDLC-RESULT line in `text`, else (None, problem)."""
    found = None
    for line in str(text or "").splitlines():
        s = line.strip().strip("`*_ ")
        if s.startswith(RESULT_PREFIX):
            found = s[len(RESULT_PREFIX):].strip().strip("`")
    if found is None:
        return None, "no SDLC-RESULT line in your final message"
    try:
        result = json.loads(found)
    except ValueError:
        return None, f"SDLC-RESULT payload is not valid JSON: {found[:200]}"
    if not isinstance(result, dict):
        return None, "SDLC-RESULT payload must be a JSON object"
    issue = result.get("issue")
    if not isinstance(issue, int) or isinstance(issue, bool):
        return None, '"issue" must be an integer'
    if not isinstance(result.get("stage"), str) or not result["stage"]:
        return None, '"stage" must be a non-empty string'
    if result.get("outcome") not in OUTCOMES:
        return None, f'"outcome" must be one of {", ".join(OUTCOMES)}'
    if result["outcome"] == "done-with-concerns" and result["stage"] != "development":
        return None, '"done-with-concerns" is a development outcome; use "done"'
    if result["outcome"] == "done-with-concerns":
        concern = result.get("concern")
        if not isinstance(concern, str) or not concern.strip() or len(concern) > CONCERN_CAP:
            return None, (f'"done-with-concerns" needs a "concern": a non-empty one-line string '
                          f'of at most {CONCERN_CAP} chars')
    if "next" in result or "why" in result:
        if result.get("next") not in NEXT_STAGES:
            return None, f'"next" must be one of {", ".join(NEXT_STAGES)}, with a "why"'
        why = result.get("why")
        if not isinstance(why, str) or not why.strip() or len(why) > WHY_CAP:
            return None, f'"why" must be a non-empty string of at most {WHY_CAP} chars'
    return result, None


def emit(event: str, **fields) -> None:
    print(json.dumps({"hookSpecificOutput": {"hookEventName": event, **fields}}))


def run(main) -> None:
    """Run a hook's main(); any internal error fails open (exit 0, no output)."""
    try:
        code = main()
    except Exception:
        code = 0
    sys.exit(code or 0)
