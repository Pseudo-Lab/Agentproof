"""Domain-general contrastive memory filter for ALFWorld and SWE-Bench Pro V2.

Reads an unmodified raw past record once alongside the current task description,
separates reusable procedural lessons from task-specific details to ignore,
and formats a compact policy addendum for execution without repeating raw memory.
"""
from __future__ import annotations

import hashlib
import json
import time
import urllib.error
import urllib.request

MODEL = "google/gemma-4-31b-it"

FILTER_SYSTEM_PROMPT = (
    "You are a memory filter for an autonomous agent. You are given a CURRENT TASK "
    "and an UNMODIFIED RAW PAST RECORD from a different task.\n"
    "Your job is to separate what is genuinely useful for the current task from what "
    "must be ignored to prevent negative transfer.\n\n"
    "Return a single JSON object with:\n"
    '- "use_memory": boolean. Set true ONLY if the past record contains a reusable '
    "procedure or pitfall that applies to the current task. Set false if the past "
    "record is unrelated or would likely mislead the agent.\n"
    '- "applicable_procedure": array of 0 to 4 short, concrete procedural lessons from '
    "the past record that transfer to the current task (abstracted from old names, "
    "locations, or files). Empty if use_memory is false.\n"
    '- "do_not_copy": array of 0 to 4 specific details from the past record (such as '
    "old target objects, old locations, old file paths, old identifiers, or old "
    "requirements) that do NOT apply to the current task and must NOT be copied.\n"
    '- "verify_in_current_env": array of 0 to 3 concrete checks the agent should '
    "perform in the current environment before committing to key actions or edits.\n\n"
    "Keep every item concise (one sentence max). Never invent facts not present in "
    "the current task or past record."
)

FILTER_SYSTEM_PROMPT_V2 = (
    "You are a memory filter for an autonomous agent. You are given a CURRENT TASK "
    "and an UNMODIFIED RAW PAST RECORD from a different task.\n"
    "Your job is to extract genuinely useful procedural knowledge for the current task "
    "while explicitly listing old details that must NOT be copied.\n\n"
    "Return a single JSON object with:\n"
    '- "use_memory": boolean. Set true if the past record shares a reusable workflow, '
    "verification/debugging pattern, or environment/codebase structure that can help "
    "the current task — even if the specific target object, requirement, or edge case "
    "differs. Set false ONLY if the past record is completely unrelated with no "
    "transferable procedure.\n"
    '- "applicable_procedure": array of 0 to 4 concrete, actionable steps or checks '
    "from the past record that transfer to the current task (abstracted from old "
    "names/values, but preserving useful structural patterns). Empty if use_memory is false.\n"
    '- "do_not_copy": array of 0 to 4 specific details from the past record (old '
    "target objects, old locations, old identifiers, old edge-case rules) that do NOT "
    "apply to the current task and must NOT be copied.\n"
    '- "verify_in_current_env": array of 0 to 3 concrete checks the agent should '
    "perform in the current environment before committing to key actions or edits.\n\n"
    "Keep every item concise (one sentence max). Never invent facts not present in "
    "the current task or past record."
)

FILTER_SCHEMA = {
    "name": "contrastive_memory_filter",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "use_memory": {"type": "boolean"},
            "applicable_procedure": {"type": "array", "items": {"type": "string"}},
            "do_not_copy": {"type": "array", "items": {"type": "string"}},
            "verify_in_current_env": {"type": "array", "items": {"type": "string"}},
        },
        "required": [
            "use_memory",
            "applicable_procedure",
            "do_not_copy",
            "verify_in_current_env",
        ],
        "additionalProperties": False,
    },
}


def run_contrastive_filter(
    api_key: str,
    current_task: str,
    raw_past_record: str | bytes,
    *,
    max_tokens: int = 1024,
    retries: int = 4,
    version: str = "v1",
    model: str = MODEL,
) -> dict:
    """Call the LLM once to filter raw_past_record for current_task."""
    raw_bytes = raw_past_record.encode("utf-8") if isinstance(raw_past_record, str) else raw_past_record
    raw_text = raw_past_record if isinstance(raw_past_record, str) else raw_bytes.decode("utf-8", errors="replace")
    raw_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    sys_prompt = FILTER_SYSTEM_PROMPT_V2 if version == "v2" else FILTER_SYSTEM_PROMPT

    user_content = (
        "=== CURRENT TASK ===\n"
        f"{current_task}\n\n"
        "=== UNMODIFIED RAW PAST RECORD ===\n"
        f"{raw_text}"
    )
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_content},
        ],
        "temperature": 0,
        "max_tokens": max_tokens,
        "usage": {"include": True},
        "response_format": {"type": "json_schema", "json_schema": FILTER_SCHEMA},
    }
    if model == MODEL:
        payload["provider"] = {
            "only": ["parasail/fp8"],
            "quantizations": ["fp8"],
            "allow_fallbacks": False,
            "require_parameters": True,
        }
        payload["reasoning"] = {"enabled": False}

    last_err = None
    for attempt in range(retries):
        req = urllib.request.Request(
            "https://openrouter.ai/api/v1/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": "Bearer " + api_key,
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=180) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            choice = body["choices"][0]
            parsed = json.loads(choice["message"]["content"])
            return {
                "response_id": body.get("id"),
                "model": body.get("model"),
                "raw_memory_sha256": raw_sha256,
                "raw_memory_bytes": len(raw_bytes),
                "usage": body.get("usage", {}),
                "finish_reason": choice.get("finish_reason"),
                "filter_output": parsed,
                "policy_addendum": format_policy_addendum(parsed),
            }
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="replace")[:500]
            last_err = RuntimeError(f"HTTP {e.code}: {err_body}")
            if e.code in (429, 500, 502, 503, 504) and attempt + 1 < retries:
                time.sleep(10 * (attempt + 1))
                continue
            raise last_err
        except Exception as e:
            last_err = e
            if attempt + 1 < retries:
                time.sleep(5 * (attempt + 1))
                continue
            raise
    raise last_err


PRECHECK_SYSTEM_PROMPT = (
    "You are a pre-task planner for an autonomous agent. You are given a CURRENT TASK.\n"
    "Before acting, produce a concise, structured note to guide execution.\n\n"
    "Return a single JSON object with:\n"
    '- "applicable_procedure": array of 1 to 4 concrete, actionable steps or checks '
    "to solve the current task.\n"
    '- "verify_in_current_env": array of 1 to 3 concrete checks the agent should '
    "perform in the current environment before committing to key actions.\n\n"
    "Keep every item concise (one sentence max). Never invent facts not present in "
    "the current task."
)

PRECHECK_SCHEMA = {
    "name": "no_memory_precheck",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "applicable_procedure": {"type": "array", "items": {"type": "string"}},
            "verify_in_current_env": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["applicable_procedure", "verify_in_current_env"],
        "additionalProperties": False,
    },
}


def run_no_memory_precheck(
    api_key: str,
    current_task: str,
    *,
    max_tokens: int = 1024,
    retries: int = 4,
    model: str = MODEL,
) -> dict:
    """Ablation: 1-shot pre-task planning WITHOUT any past memory."""
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": PRECHECK_SYSTEM_PROMPT},
            {"role": "user", "content": f"=== CURRENT TASK ===\n{current_task}"},
        ],
        "temperature": 0,
        "max_tokens": max_tokens,
        "usage": {"include": True},
        "response_format": {"type": "json_schema", "json_schema": PRECHECK_SCHEMA},
    }
    if model == MODEL:
        payload["provider"] = {
            "only": ["parasail/fp8"],
            "quantizations": ["fp8"],
            "allow_fallbacks": False,
            "require_parameters": True,
        }
        payload["reasoning"] = {"enabled": False}
    last_err = None
    for attempt in range(retries):
        req = urllib.request.Request(
            "https://openrouter.ai/api/v1/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Authorization": "Bearer " + api_key, "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=180) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            choice = body["choices"][0]
            parsed = json.loads(choice["message"]["content"])
            proc = [s.strip() for s in parsed.get("applicable_procedure", []) if s.strip()][:4]
            verify = [s.strip() for s in parsed.get("verify_in_current_env", []) if s.strip()][:3]
            lines = ["Pre-task planning note (no past memory):", "Useful procedure:"]
            lines.extend(f"- {item}" for item in proc)
            if verify:
                lines.append("Verify in current environment:")
                lines.extend(f"- {item}" for item in verify)
            return {
                "response_id": body.get("id"),
                "model": body.get("model"),
                "usage": body.get("usage", {}),
                "finish_reason": choice.get("finish_reason"),
                "precheck_output": parsed,
                "policy_addendum": "\n".join(lines),
            }
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="replace")[:500]
            last_err = RuntimeError(f"HTTP {e.code}: {err_body}")
            if e.code in (429, 500, 502, 503, 504) and attempt + 1 < retries:
                time.sleep(10 * (attempt + 1))
                continue
            raise last_err
        except Exception as e:
            last_err = e
            if attempt + 1 < retries:
                time.sleep(5 * (attempt + 1))
                continue
            raise
    raise last_err


def format_policy_addendum(filter_output: dict) -> str:
    """Format the filter JSON into a compact, domain-general policy addendum."""
    if not filter_output.get("use_memory"):
        return ""
    proc = [s.strip() for s in filter_output.get("applicable_procedure", []) if s.strip()][:4]
    if not proc:
        return ""
    ignore = [s.strip() for s in filter_output.get("do_not_copy", []) if s.strip()][:4]
    verify = [s.strip() for s in filter_output.get("verify_in_current_env", []) if s.strip()][:3]

    lines = [
        "Filtered memory note (extracted from a different past task; do not treat old specifics as current facts):",
        "Useful procedure:",
    ]
    lines.extend(f"- {item}" for item in proc)
    if ignore:
        lines.append("Do NOT copy from past task:")
        lines.extend(f"- {item}" for item in ignore)
    if verify:
        lines.append("Verify in current environment:")
        lines.extend(f"- {item}" for item in verify)
    return "\n".join(lines)
