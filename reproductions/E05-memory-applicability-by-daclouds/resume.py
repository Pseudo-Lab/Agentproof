"""Continue a single interrupted reproduce.py job from its own logged actions and notes."""
from collections import deque
from hashlib import sha256
import json
import re
from pathlib import Path


def resume(log, trace):
    import reproduce as runner
    from contrastive_filter import format_policy_addendum

    pending = deque(map(json.loads, log.read_text().splitlines()))
    actions = deque(re.findall(r"step\s+\d+/\d+: (.+?) \| won=", Path(trace).read_text()))
    assert len(actions) == sum(e["kind"] == "tracked_action" for e in pending)
    print(f"Restoring {len(pending)} prior responses from this job only", flush=True)

    def consume(kind):
        e = pending.popleft()
        assert e["kind"] == kind
        return e, {k: e[k] for k in ("prompt_tokens", "completion_tokens", "cost")}

    step = runner.call_step_action
    precheck = runner.run_no_memory_precheck
    gate = runner.run_contrastive_filter

    def restore_step(key, system, payload, model):
        if not pending:
            return step(key, system, payload, model)
        e, usage = consume("tracked_action")
        command = actions.popleft()
        ix, = [a["action_id"] for a in payload["admissible_commands"] if a["command"] == command]
        # The runner uses just the action and usage, never the rationale.
        return ix, None, {"id": e["id"], "usage": usage}

    def restore_precheck(*args, **kwargs):
        if not pending:
            return precheck(*args, **kwargs)
        e, usage = consume("no_memory_precheck")
        parsed = json.loads(e["note"])
        lines = ["Pre-task planning note (no past memory):", "Useful procedure:"]
        for field, limit in [("applicable_procedure", 4), ("verify_in_current_env", 3)]:
            items = [s.strip() for s in parsed[field] if s.strip()][:limit]
            if items and field == "verify_in_current_env":
                lines.append("Verify in current environment:")
            lines.extend("- " + s for s in items)
        return dict(usage=usage, policy_addendum="\n".join(lines))

    def restore_gate(key, task, memory, **kw):
        if not pending:
            return gate(key, task, memory, **kw)
        e, usage = consume("contrastive_memory_filter")
        parsed = json.loads(e["note"])
        return dict(usage=usage, filter_output=parsed, policy_addendum=format_policy_addendum(parsed),
                    raw_memory_sha256=sha256(memory.encode()).hexdigest())

    runner.call_step_action = restore_step
    runner.run_no_memory_precheck = restore_precheck
    runner.run_contrastive_filter = restore_gate
    runner.main()
    assert not actions and not pending
