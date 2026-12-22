"""PreToolUse(Agent|Task): every sdlc agent runs at its policy model, and review fan-out is capped.

A stage agent gets `models.<role>`; a child launched by an `sdlc:<parent>` agent (a review
axis, or a development worker when `pipeline.fanout.development` allows it) gets
`fanout.<parent>` and is denied when that parent may not fan out, is out of slots, or the
child is itself a stage. A `tiers` role also gets its Task size's model and effort, and a
`CONSULT:` dev-worker gets `consult`. An `explore` role's read-only Explore search passes untouched.
Policy: `_common.model_policy`.
"""
import fcntl
import json
import os
import time

from _common import (REVIEW_ROLES, agent_transcript, emit, first_prompt, load_json, model_policy, plugin_data_dir,
                     prompt_header, read_input, repo_config, run, runs_dir, sdlc_role)

DESIGN_REVIEW = "design-review"
DESIGN_REVIEW_ROLES = ("arch-review", "lld-review")
WORKER_ROLES = ("development",)
# The one agent type a worker role launches as a parallel worker (its own Bash guard role).
WORKER_AGENT = "dev-worker"
SLOT_TTL_S = 2 * 86400
FAMILIES = ("haiku", "sonnet", "opus", "fable")
RETRY_HINT = ("re-run this launch when any holder reports; work an axis yourself only when no "
              "holder is left to wait for")


def deny(reason: str) -> None:
    emit("PreToolUse", permissionDecision="deny",
         permissionDecisionReason="sdlc agent guard: " + reason)


def set_model(tool_input: dict, model, warning: str = "", prompt: str = None,
              effort: str = None) -> None:
    """Replace only `model` (and `prompt` / `effort`, when given); every other field of the call
    is kept. A `warning` rides along as context even when the model already matches."""
    fields, updates = {}, {}
    if model and tool_input.get("model") != model:
        updates["model"] = model
    if effort and tool_input.get("effort") != effort:
        updates["effort"] = effort
    if prompt is not None and prompt != tool_input.get("prompt"):
        updates["prompt"] = prompt
    if updates:
        fields["updatedInput"] = {**tool_input, **updates}
    if warning:
        fields["additionalContext"] = "sdlc agent guard: " + warning
    if fields:
        emit("PreToolUse", permissionDecision="allow", **fields)


def family(model) -> int:
    """Rank of a model alias or id in FAMILIES; -1 when unknown."""
    name = str(model or "").lower()
    return next((i for i, f in enumerate(FAMILIES) if f in name), -1)


def tier_setting(policy: dict, role: str, header: dict):
    """`{model, effort}` for a `tiers` role from its `EFFORT:` size (else Medium), or the
    size's `replacement` under `REPLACEMENT:`; None for an untiered role. Raises ValueError
    when a replacement does not move up a model family."""
    tiers = policy["tiers"].get(role)
    if not isinstance(tiers, dict):
        return None
    tier = tiers.get(str(header.get("effort") or "").capitalize()) or tiers.get("Medium") or {}
    if not header.get("replacement"):
        return tier
    replacement = tier.get("replacement") or {}
    if family(replacement.get("model")) <= family(tier.get("model")):
        raise ValueError(f"tiers.{role}: a replacement must run a higher model family than "
                         f"{tier.get('model')!r}, not {replacement.get('model')!r}")
    return replacement


def design_review_role(prompt_role, policies: dict):
    """arch-review or lld-review; None when the prompt names neither and the two policies differ."""
    if prompt_role in DESIGN_REVIEW_ROLES:
        return prompt_role
    arch, lld = (policies.get(r) for r in DESIGN_REVIEW_ROLES)
    return DESIGN_REVIEW_ROLES[0] if arch == lld else None


def stricter_fanout_role(policies: dict) -> str:
    """The design-review role with the tighter fan-out policy: denied beats allowed, then the
    lower `maxChildren`. The fallback when the parent's role cannot be read: never uncapped."""
    def key(role):
        p = policies.get(role) or {}
        return (bool(p.get("allowed")), int(p.get("maxChildren") or 0))
    return min(DESIGN_REVIEW_ROLES, key=key)


def fanout_label(header: dict, tool_input: dict) -> str:
    """What a slot holder is called back to the parent: its `AXIS:`, else its description."""
    return str(header.get("axis") or tool_input.get("description")
               or tool_input.get("subagent_type") or "child")


def light_review(config: dict, header: dict) -> bool:
    """Whether the parent's unit (its ISSUE, else EPIC) sits under an Initiative profile with
    `reviewDepth: light`, per the control plane's hint file."""
    hints = load_json(os.path.join(runs_dir(config), "initiative-profiles.cache"))
    for key in ("issue", "epic"):
        hint = hints.get(str(header.get(key) or "").strip("`#*"))
        if isinstance(hint, dict):
            return hint.get("reviewDepth") == "light"
    return False


def with_skip_threshold(config: dict, header: dict, prompt: str):
    """An arch-review prompt with its unit's `Skip threshold: <N>` line (recorded by
    `start-comment`) appended; None when no bar is recorded. Done here because SubagentStart
    never sees the delegation prompt, so it cannot tell which unit the reviewer works."""
    hints = load_json(os.path.join(runs_dir(config), "skip-thresholds.cache"))
    for key in ("issue", "epic"):
        bar = hints.get(str(header.get(key) or "").strip("`#*"))
        if isinstance(bar, int) and "Skip threshold:" not in prompt:
            return (f"{prompt.rstrip()}\n\nSkip threshold: {bar} (#{header[key]}'s profile bar: "
                    f"Gate B is skipped only when your confidence is strictly above it).")
    return None


def parent_transcript(data: dict) -> str:
    """The calling subagent's own transcript: `<session>/subagents/agent-<id>.jsonl`."""
    return agent_transcript(data)


def review_child_prompt(launcher: str, data: dict, tool_input: dict):
    """A review role's child prompt with `PARENT: <role> ISSUE: <n>` appended to its first line,
    so the Bash and Edit guards hold that child to read-only (`_common.review_child_role`) and
    its `AXIS:` stays on the first line for slot release; None otherwise."""
    if launcher not in REVIEW_ROLES:
        return None
    issue = str(prompt_header(first_prompt(parent_transcript(data))).get("issue") or "?")
    first, sep, rest = str(tool_input.get("prompt") or "").lstrip().partition("\n")
    return f"{first} PARENT: {launcher} ISSUE: {issue.strip('`#*')}".lstrip() + sep + rest


def _slot_file(agent_id: str) -> str:
    root = os.path.join(plugin_data_dir(), "fanout")
    os.makedirs(root, exist_ok=True)
    stale = time.time() - SLOT_TTL_S
    for name in os.listdir(root):
        path = os.path.join(root, name)
        try:
            if os.path.getmtime(path) < stale:
                os.remove(path)
        except OSError:
            pass
    return os.path.join(root, os.path.basename(agent_id))


def _holders(raw: str) -> list:
    """The slot file's holders; a bare count (an older file) reads as that many unnamed ones."""
    raw = raw.strip()
    if raw.isdigit():
        return ["child"] * int(raw)
    try:
        data = json.loads(raw) if raw else []
    except ValueError:
        return []
    return [str(h) for h in data] if isinstance(data, list) else []


def claim_slot(agent_id: str, limit: int, holder: str = "child") -> tuple:
    """Seat `holder` as one more running child of `agent_id`. Returns `(claimed, holders)`:
    False once `limit` are still running, with `holders` naming them so the parent can
    wait for one to report (`release_slot`) and re-launch."""
    # Parallel launches from one message run their hooks concurrently.
    with open(_slot_file(agent_id), "a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.seek(0)
        holders = _holders(f.read())
        if len(holders) >= limit:
            return False, holders
        holders.append(holder)
        f.seek(0)
        f.truncate()
        f.write(json.dumps(holders))
    return True, holders


def release_slot(agent_id: str, holder: str = "") -> bool:
    """Free the slot `holder` holds under `agent_id` (the oldest when unnamed or unknown);
    False when none is held."""
    path = _slot_file(agent_id)
    if not os.path.exists(path):
        return False
    with open(path, "a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.seek(0)
        holders = _holders(f.read())
        if not holders:
            return False
        holders.pop(holders.index(holder) if holder in holders else 0)
        f.seek(0)
        f.truncate()
        f.write(json.dumps(holders))
    return True


def main() -> int:
    data = read_input()
    tool_input = data.get("tool_input")
    if data.get("tool_name") not in ("Agent", "Task") or not isinstance(tool_input, dict):
        return 0
    config = repo_config(data.get("cwd") or os.getcwd())
    if not config:
        return 0
    policy = model_policy(load_json(config))
    child = sdlc_role(tool_input.get("subagent_type"))
    header = prompt_header(tool_input.get("prompt"))
    # The parent is a stage agent only for an `sdlc:*` agent type; the main thread and a
    # non-sdlc subagent (continuous mode's cycle agent) both launch stages as an orchestrator.
    parent = sdlc_role(data.get("agent_type")) if data.get("agent_id") else ""
    if not parent:
        if not child:
            return 0
        if child == WORKER_AGENT:
            # The orchestrator launches slice workers when development handed back
            # `"fanout": "unavailable"` (no Agent tool in its session).
            if not (header.get("axis") and header.get("issue")):
                deny("start an sdlc:dev-worker prompt with `AXIS: <slice> ISSUE: <n>`: the "
                     "orchestrator launches one per slice brief development handed back.")
                return 0
            consult = policy["consult"] if header.get("consult") else {}
            set_model(tool_input, consult.get("model")
                      or (policy["fanout"].get("development") or {}).get("model"),
                      effort=consult.get("effort"))
            return 0
        role = child
        if child == "pr-review" and not str(header.get("issue") or "").isdigit():
            # edit_guard binds the reviewer's mutation probe to this unit's review worktree.
            deny("start the sdlc:pr-review prompt with `ROLE: pr-review ISSUE: <n> EPIC: <epic>` "
                 "on its first line: without it the reviewer's mutation probe is refused.")
            return 0
        if child == DESIGN_REVIEW:
            role = design_review_role(header.get("role"), policy["models"])
            if role is None:
                deny("start the sdlc:design-review prompt with `ROLE: arch-review|lld-review "
                     "ISSUE: <n>`; the two roles run at different models.")
                return 0
        prompt = (with_skip_threshold(load_json(config), header, str(tool_input.get("prompt")))
                  if role == "arch-review" and header.get("role") == "arch-review" else None)
        try:
            tier = tier_setting(policy, role, header)
        except ValueError as e:
            deny(f"{e}; fix the config.")
            return 0
        if tier:
            set_model(tool_input, tier.get("model"), effort=tier.get("effort"), prompt=prompt)
        else:
            set_model(tool_input, policy["models"].get(role), effort=policy["efforts"].get(role),
                      prompt=prompt)
        return 0
    worker = parent in WORKER_ROLES and child == WORKER_AGENT
    if child and not worker:
        deny(f"a stage agent never launches another stage (sdlc:{child}); report it in your "
             "SDLC-RESULT/handoff and the orchestrator runs it.")
        return 0
    if tool_input.get("subagent_type") == "Explore" and parent in policy["explore"]:
        return 0
    if parent in WORKER_ROLES and not worker and (policy["fanout"].get(parent) or {}).get(
            "allowed"):
        deny(f"{parent}'s parallel workers run as subagent_type sdlc:{WORKER_AGENT} (its own "
             f"guard: no commit, push or control-plane command); relaunch with that type.")
        return 0
    warning, launcher = "", parent
    if parent == DESIGN_REVIEW:
        parent = design_review_role(
            prompt_header(first_prompt(parent_transcript(data))).get("role"), policy["fanout"])
        if parent is None:
            parent = stricter_fanout_role(policy["fanout"])
            warning = (f"the parent's ROLE header is unreadable; applying the stricter "
                       f"{parent} fan-out policy.")
    fanout = policy["fanout"].get(parent) or {}
    suffix = f" ({warning})" if warning else ""
    if fanout.get("allowed") and parent not in WORKER_ROLES and light_review(
            load_json(config), prompt_header(first_prompt(parent_transcript(data)))):
        deny(f"{parent} runs single-pass under a reviewDepth: light Initiative; work the axes "
             f"yourself.")
        return 0
    if not fanout.get("allowed"):
        if parent in WORKER_ROLES:
            deny(f"{parent} may launch only the read-only Explore agent unless "
                 f"pipeline.fanout.{parent} allows parallel workers; do the rest yourself.")
        elif parent in policy["fanout"]:
            deny(f"{parent} reviews in a single pass; work the axes yourself.{suffix}")
        elif parent in policy["explore"]:
            deny(f"{parent} may launch only the read-only Explore agent; do the rest yourself.")
        else:
            deny(f"{parent} launches no subagents; do the work yourself.")
        return 0
    limit = int(fanout.get("maxChildren") or 0)
    claimed, holders = claim_slot(str(data["agent_id"]), limit, fanout_label(header, tool_input))
    if not claimed:
        retry = json.dumps({"waiting_on": holders, "hint": RETRY_HINT})
        deny(f"{parent} may run at most {limit} fan-out children at once; {len(holders)} still "
             f"running. retry_after={retry}{suffix}")
        return 0
    consult = policy["consult"] if worker and header.get("consult") else {}
    set_model(tool_input, consult.get("model")
              or (fanout.get("axisModels") or {}).get(header.get("axis")) or fanout.get("model"),
              warning, review_child_prompt(launcher, data, tool_input), consult.get("effort"))
    return 0


if __name__ == "__main__":
    run(main)
