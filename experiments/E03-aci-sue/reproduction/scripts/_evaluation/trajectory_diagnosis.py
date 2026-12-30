#!/usr/bin/env python3
"""Offline action/loop diagnostics for the completed BF16/QAT Verified100 runs.

Never executes trajectory commands. Uses native logs and official reports. Reuses
the existing E03 localization implementation for optional base-line exposure.
Run with uv --no-project --with bashlex==0.18 --with matplotlib==3.10.7.
"""
import ast
import collections as C
import csv
import hashlib
import html
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import statistics as st
import sys
from concurrent.futures import ThreadPoolExecutor

import bashlex

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "results/trajectory-diagnosis-20261102"
CATS = ["S", "U", "E", "V", "M", "O", "?"]
ROOTS = {"matplotlib": ["lib/matplotlib/", "matplotlib/"], "scikit-learn": ["sklearn/"],
         "pytest": ["src/_pytest/", "_pytest/"], "flask": ["src/flask/", "flask/"]}
SETUP = re.compile(r"ModuleNotFoundError|ImportError|ImproperlyConfigured|No module named|command not found|unrecognized arguments|ERROR collecting|not found: .*test", re.I)
AUTO = re.compile(r"\[ACI[^\n]*|<verification[^>]*>|<test_feedback[^>]*>", re.I)


def jwrite(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n")


def is_source(path, repo):
    path = os.path.normpath(path).removeprefix("/testbed/").removeprefix("./")
    if path.startswith("/") or re.search(r"(^|/)(tests?|testing)(/|$)|(^|/)test_[^/]*$", path):
        return False
    name = repo.split("/")[-1]
    roots = ROOTS.get(name, [name + "/", "src/" + name + "/"])
    return any(path.startswith(p) for p in roots) or path in {"setup.cfg", "setup.py", "pyproject.toml"}


def python_info(code, repo):
    """Conservative static string propagation for common source-edit scripts."""
    env, handles, writes, reads, unknown_write = {}, {}, [], [], False
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return {"cats": {"?"}, "mutates": bool(re.search(r"write_text|write_bytes|open\(.+[\"'][wa]", code)), "writes": [], "python_parse_error": True}

    def val(n):
        if isinstance(n, ast.Constant) and isinstance(n.value, str): return n.value
        if isinstance(n, ast.Name): return env.get(n.id)
        if isinstance(n, ast.BinOp) and isinstance(n.op, (ast.Add, ast.Div)):
            a, b = val(n.left), val(n.right)
            if a is not None and b is not None: return a + ("/" if isinstance(n.op, ast.Div) else "") + b
        if isinstance(n, ast.Call) and n.args:
            name = ast.unparse(n.func)
            if name in {"str", "Path", "pathlib.Path"}: return val(n.args[0])
            if name.endswith(".join"):
                args = [val(a) for a in n.args]
                if all(a is not None for a in args): return "/".join(args)
        return None

    for _ in range(3):
        for n in ast.walk(tree):
            if isinstance(n, (ast.Assign, ast.AnnAssign)):
                value = val(n.value)
                for target in n.targets if isinstance(n, ast.Assign) else [n.target]:
                    if isinstance(target, ast.Name) and value is not None: env[target.id] = value
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call): continue
        name = ast.unparse(n.func)
        if name in {"open", "io.open"} or name.endswith(".open"):
            method = name.endswith(".open") and name not in {"io.open"}
            path = val(n.func.value) if method else (val(n.args[0]) if n.args else None)
            ix = 0 if method else 1
            mode = val(n.args[ix]) if len(n.args) > ix else "r"
            mode = next((val(k.value) for k in n.keywords if k.arg == "mode"), mode)
            if mode and any(x in mode for x in "wa+"):
                writes.append(path) if path else None
                unknown_write |= path is None
            elif path: reads.append(path)
        elif name.endswith((".write_text", ".write_bytes", ".unlink", ".rename", ".touch")):
            path = val(n.func.value)
            writes.append(path) if path else None
            unknown_write |= path is None
        elif name.endswith((".read_text", ".read_bytes")):
            path = val(n.func.value)
            if path: reads.append(path)
    if writes or unknown_write:
        cats = ({"E"} if any(is_source(p, repo) for p in writes) else {"V"})
        if unknown_write and not writes: cats = {"?"}
    elif reads:
        cats = {"U"}
    elif re.search(r"inspect\.(getsource|getfile|signature)|ast\.(parse|dump|walk)", code):
        cats = {"U"}
    elif (any(isinstance(n, ast.Attribute) and n.attr == '__file__' for n in ast.walk(tree))
          and all(ast.unparse(n.func) == 'print' for n in ast.walk(tree) if isinstance(n, ast.Call))):
        cats = {"U"}  # Locating an imported module, not testing its behavior.
    else:
        cats = {"V"}
    return {"cats": cats, "mutates": bool(writes or unknown_write), "writes": writes,
            "unknown_write": unknown_write, "python_parse_error": False}


def heredocs(cmd):
    """Remove bodies before bashlex (which mishandles quoted delimiters)."""
    lines, result, docs, i = cmd.splitlines(), [], {}, 0
    while i < len(lines):
        line = lines[i]
        match = re.search(r"<<-?\s*(['\"]?)([\w]+)\1", line)
        if match:
            delim, body = match.group(2), []
            i += 1
            while i < len(lines) and lines[i].strip() != delim:
                body.append(lines[i]); i += 1
            key = "__HEREDOC_%d__" % len(docs)
            docs[key] = "\n".join(body)
            line = line[:match.start()] + " " + key + " " + line[match.end():]
        result.append(line); i += 1
    return "\n".join(result) + "\n", docs


def classify(cmd, repo, scripts):
    if "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT" in cmd or re.match(r"^\s*(?:git\s+(?:diff|status)\b|cat\s+patch\.txt\b)", cmd):
        # A compound diff followed by a real edit is still classified normally.
        if not re.search(r"\n(?:python|sed|cat\s*<<)|&&\s*(?:python|sed)", cmd):
            return {"cat": "O", "labels": ["O"], "mutates": False, "writes": [], "parse_error": False}
    shell, docs = heredocs(cmd)
    nodes = []
    try:
        class Visitor(bashlex.ast.nodevisitor):
            def visitcommand(self, node, parts): nodes.append(node)
        visitor = Visitor()
        for node in bashlex.parse(shell): visitor.visit(node)
    except Exception:
        return {"cat": "?", "labels": [], "mutates": True, "writes": [], "parse_error": True}
    cats, writes, uncertain, mutates = set(), [], False, False
    for node in nodes:
        words = [p.word for p in node.parts if p.kind == "word"]
        if not words: continue
        name = words[0].rsplit("/", 1)[-1]
        if name in {"timeout", "env"}:
            words = words[1:]
            while words and (words[0].startswith("-") or re.match(r"\d+[smh]?$|\w+=", words[0])): words.pop(0)
            if not words: continue
            name = words[0].rsplit("/", 1)[-1]
        redirs = [p for p in node.parts if p.kind == "redirect" and p.type in {">", ">>", ">|"}]
        targets = [p.output.word for p in redirs if getattr(p.output, "word", "").strip() not in {"/dev/null", "/dev/stderr", "/dev/stdout"}]
        body = next((docs[w] for w in words if w in docs), None)
        if targets:
            mutates = True; writes += targets
            cats |= {"E" if is_source(p, repo) else "V" for p in targets}
            if body is not None:
                for p in targets:
                    if p.endswith(".py"):
                        scripts[p.removeprefix("/testbed/")] = python_info(body, repo)
                        if scripts[p.removeprefix("/testbed/")]["cats"] == {"E"}:
                            cats.discard("V"); cats.add("E")
            if name in {"cat", "echo", "printf", "tee"}: continue
        if name.startswith("python"):
            if "-c" in words:
                k = words.index("-c")
                word_nodes = [p for p in node.parts if p.kind == "word"]
                # bashlex's .word over-unescapes backslashes within -c strings.
                arg_node = next((word_nodes[j+1] for j,p in enumerate(word_nodes[:-1]) if p.word == "-c"), None)
                try:
                    body = shlex.split(shell[arg_node.pos[0]:arg_node.pos[1]])[0] if arg_node else ""
                except ValueError:
                    body = ""
            script = next((w for w in words[1:] if w.endswith(".py") and not w.startswith("-")), "").removeprefix("/testbed/")
            info = python_info(body, repo) if body is not None else scripts.get(script)
            if info:
                cats |= info["cats"]; writes += info["writes"]; mutates |= info["mutates"]
                uncertain |= info.get("unknown_write", False) or info.get("python_parse_error", False)
            else: cats.add("V")
        elif name in {"pytest", "py.test", "tox", "make", "sphinx-build", "pip", "pip3", "conda", "uv", "npm", "gcc", "bash", "sh", "pylint", "manage.py"}:
            cats.add("V"); mutates |= name in {"pip", "pip3", "conda", "uv", "npm"}
        elif name in {"grep", "egrep", "fgrep", "rg", "find", "ls", "tree", "which", "search_dir", "search_file", "search_repo"}:
            cats.add("S")
        elif name == "sed" and any(re.match(r"-[A-Za-z]*i", w) or w == "--in-place" for w in words[1:]):
            targets = [w for w in words[1:] if re.match(r"(?:/testbed/)?[\w./-]+\.\w+$", w)]
            cats.add("E" if not targets or any(is_source(w, repo) for w in targets) else "V")
            writes += targets; mutates = True
        elif name in {"cat", "sed", "head", "tail", "nl", "awk", "less", "wc", "readCode", "agentless_skeleton", "filemap", "get_code_around_line", "open", "goto", "scroll_up", "scroll_down"}:
            cats.add("U")
        elif name in {"apply_patch", "patch", "editCode", "str_replace", "create_file", "perl", "edit", "create"}:
            cats.add("E"); mutates = True
        elif name in {"rm", "mv", "cp", "touch", "truncate", "tee"}:
            targets = [w for w in words[1:] if not w.startswith("-")]
            cats.add("E" if any(is_source(w, repo) for w in targets) else "V")
            writes += targets; mutates = True
        elif name == "git":
            op = words[1] if len(words) > 1 else ""
            if op in {"grep", "ls-files"}: cats.add("S")
            elif op == "show": cats.add("U")
            elif op in {"checkout", "restore", "reset", "apply", "clean"}:
                cats.add("E"); mutates = True
            else: cats.add("O")
        elif name in {"cd", "export", "source", ".", "pwd", "echo", "printf", "true", "false", "sleep", "mkdir", "test", "["}:
            cats.add("O")
        else: cats.add("?")
    if len(cats) > 1: cats.discard("O")
    # A pipeline that only filters a source view is a search operation.
    if cats == {"S", "U"} and "|" in shell and not re.search(r"&&|;", shell): cats = {"S"}
    if "V" in cats and "|" in shell and not re.search(r"&&|;", shell): cats -= {"U", "S"}
    return {"cat": next(iter(cats)) if len(cats) == 1 else "M" if cats else "O",
            "labels": sorted(cats), "mutates": mutates, "writes": sorted(set(writes)),
            "parse_error": False, "uncertain": uncertain}


def official(run):
    files = list((run / "evaluation").glob("*.json"))
    assert len(files) == 1, files
    aggregate = json.loads(files[0].read_text())
    reports = {}
    for p in (run / "evaluation/logs").rglob("report.json"):
        reports.update(json.loads(p.read_text()))
    return set(aggregate["resolved_ids"]), reports


def get_steps(data, repo):
    pending, steps, scripts, previous_tool = {}, [], {}, None
    epoch, seen_cmd, seen_output = 0, {}, {}
    previous_prompt_step = None
    for mi, m in enumerate(data["messages"]):
        extra = m.get("extra") or {}
        previous_event = previous_tool
        if extra.get("timestamp") is not None:
            previous_tool = extra["timestamp"]
        if m["role"] == "assistant":
            usage = (extra.get("response") or {}).get("usage") or {}
            actions = extra.get("actions") or []
            for action_i, action in enumerate(actions):
                cmd = action.get("command", "")
                shared = len(actions) > 1
                gen = max(0, extra["timestamp"]-previous_event) if previous_event else 0
                step = dict(index=len(steps)+1, assistant_message=mi, command=cmd,
                            **classify(cmd, repo, scripts), assistant_ts=extra.get("timestamp"),
                            prompt_tokens=usage.get("prompt_tokens", 0), completion_tokens=usage.get("completion_tokens", 0) if action_i==0 else 0,
                            reasoning_tokens=((usage.get("completion_tokens_details") or {}).get("reasoning_tokens", 0) or 0) if action_i==0 else 0,
                            generation_s=gen if not shared else 0,
                            multi_action=shared, shared_seconds=gen if shared and action_i==0 else 0,
                            tool_s=0, observation="", returncode=None, context_delta=0,
                            reasoning_chars=len(m.get("reasoning_content") or ""))
                if previous_prompt_step is not None and action_i == 0:
                    previous_prompt_step["context_delta"] = step["prompt_tokens"] - previous_prompt_step["prompt_tokens"]
                if action_i == 0: previous_prompt_step = step
                pending[action.get("tool_call_id")] = step
                steps.append(step)
        elif m["role"] in {"tool", "user"}:
            step = pending.pop(m.get("tool_call_id"), None)
            if step is None: continue
            obs = m.get("content") or ""
            step.update(tool_message=mi, observation=obs, returncode=extra.get("returncode"),
                        tool_ts=extra.get("timestamp"), observation_chars=len(obs))
            if step["tool_ts"] and step["assistant_ts"]:
                if step["multi_action"]:
                    # Native mini timestamps formatted observations after all
                    # actions execute. Keep their shared interval in M.
                    step["shared_seconds"] += max(0, step["tool_ts"]-previous_event)
                else:
                    step["tool_s"] = max(0, step["tool_ts"]-step["assistant_ts"])
                previous_tool = step["tool_ts"]
            cmdkey = step["command"].strip()
            samekey = (cmdkey, hashlib.sha256(obs.encode()).hexdigest())
            step["repeat_command_from"] = seen_cmd.get(cmdkey)
            prior = seen_output.get(samekey)
            step["unchanged_repeat_from"] = prior[0] if prior and prior[1] == epoch and not step["mutates"] else None
            seen_cmd[cmdkey] = step["index"]
            if step["mutates"]: epoch += 1
            seen_output[samekey] = (step["index"], epoch)
            step["state_epoch"] = epoch
            step["setup_error"] = bool(SETUP.search(obs))
            step["auto_v_deliveries"] = len(re.findall(r"\[tests\] background run", obs))
            step["auto_v_started"] = len(re.findall(r"\[tests\] started in the background", obs))
            step["auto_v_no_test"] = len(re.findall(r"\[tests\] no existing test file found", obs))
            step["auto_v_failed"] = len(re.findall(r"\d+ passed, [1-9]\d* failed", obs))
            step["syntax_error"] = bool(re.search(r"SyntaxError|IndentationError", obs))
            step["search_no_match"] = step["labels"] == ["S"] and step["returncode"] == 1
    return steps


def reference_line_score(seen, gold, blocks):
    """Existing CPU localization score, shared without changing its definitions.

    Moved from studies/cpu-evidence/tools/cpu_localization.py::score. Inputs are
    sets of exact (base file, line) pairs; callers declare query/prefix/run scope.
    This is reference exposure, not useful-context precision or all valid repairs.
    """
    hits = len(seen & gold)
    return dict(gold_lines_shown=hits, shown_lines=len(seen), line_recall=hits/len(gold) if gold else None,
                line_precision=hits/len(seen) if seen else 0,
                blocks_hit=sum(bool(seen & block) for block in blocks), blocks_total=len(blocks),
                block_recall=sum(bool(seen & b) for b in blocks)/len(blocks) if blocks else None,
                files_hit=len({p for p, n in seen & gold}))


def prepare_sources(tasks=None, output=None, source_path=None, cache=None):
    tasks = TASKS if tasks is None else tasks
    output = OUT if output is None else Path(output)
    source_path = Path(source_path or "/data/Taeyoung/Agentproof-aci-pilot/experiments/E03-aci-sue/src/localization_metrics.py")
    spec = importlib.util.spec_from_file_location("localization", source_path)
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    mod.CACHE = Path(cache) if cache is not None else output / "base-source"
    def align_patch(patch, src):
        # SWE-bench patches can apply with line offsets. Require exact unique
        # OLD hunk text in the immutable base; never use agent output to align.
        lines, path, offsets = patch.splitlines(), None, []
        for i,line in enumerate(lines):
            if line.startswith("+++ b/"): path = line[6:]
            m = mod.HUNK.match(line)
            if not m or path not in src.fetched: continue
            old = []
            for part in lines[i+1:]:
                if part.startswith(("@@", "diff --git")): break
                if part.startswith((" ", "-")): old.append(part[1:])
            if not old: continue
            base = src.lines(path)
            start = int(m.group(1))-1
            if base[start:start+len(old)] == old: continue
            hits = [j for j in range(len(base)-len(old)+1) if base[j:j+len(old)] == old]
            if len(hits) == 1:
                offsets.append({"file":path,"declared_line":start+1,"base_line":hits[0]+1})
                lines[i] = re.sub(r"^@@ -\d+", f"@@ -{hits[0]+1}",line)
        return "\n".join(lines)+"\n", offsets
    def fetch(task):
        try:
            src = mod.BaseSource(task)
            blocks = mod.gold_blocks(task["patch"])
            src.fetch(blocks)
            aligned, offsets = align_patch(task["patch"], src)
            blocks = mod.gold_blocks(aligned)
            bad, checked = mod.verify_gold(aligned, src)
            assert bad == 0 and checked > 0, (bad, checked)
            return task["instance_id"], (src, blocks), {"checked": checked, "mismatched": bad, "offset_hunks": offsets}
        except Exception as e:
            return task["instance_id"], None, {"error": str(e)}
    sources, audit = {}, {}
    with ThreadPoolExecutor(max_workers=3) as pool:
        for iid, src, check in pool.map(fetch, tasks.values()):
            sources[iid], audit[iid] = src, check
    jwrite(output / "localization-source-audit.json", audit)
    print("Base source checks:", sum(v is not None for v in sources.values()), "/", len(sources), flush=True)
    return mod, sources








