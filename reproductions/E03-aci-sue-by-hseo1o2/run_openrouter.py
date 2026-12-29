"""Paid alternative to the QAT smoke test. Run from the pinned E03 workspace."""

import fcntl
import hashlib
import json
import os
import re
import secrets
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal as D
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

if __name__ != "__main__" or sys.argv[1:] != ["--run-paid"]:
    raise SystemExit("Paid OpenRouter run. Requires --run-paid and a fresh output folder.")
os.umask(0o077)
ROOT = Path.cwd()
PLAN = ROOT / "results/e03-prep/plan.json"
TASK = "pytest-dev__pytest-5262"
if (
    hashlib.sha256(PLAN.read_bytes()).hexdigest()
    != "aef8e4308fb2ab6cea631b6df23721f19f4f890e9b0622cc7d10b7c58719c322"
):
    raise ValueError("Prepare the original 10 configurations first.")
for name in list(os.environ):
    if name.endswith(("_API_KEY", "_API_BASE", "_BASE_URL")) or name in ("HF_TOKEN", "OPENAI_API_HOST"):
        os.environ.pop(name)
os.environ.update(
    HF_HUB_OFFLINE="1",
    HF_DATASETS_OFFLINE="1",
    LITELLM_LOCAL_MODEL_COST_MAP="True",
    MSWEA_SILENT_STARTUP="1",
    DOCKER_DEFAULT_PLATFORM="linux/amd64",
    NO_PROXY="localhost,127.0.0.1",
    no_proxy="localhost,127.0.0.1",
)
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
from scripts import run_experiment as runner  # noqa: E402


def write(p, data):
    p.write_text(json.dumps(data, indent=2) + "\n")


OUT = ROOT / "results/e03-router"
OUT.mkdir(exist_ok=False)
lock = (OUT / "lock").open("a")
fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
MODEL = "google/gemma-4-31b-it"
PROVIDER = dict(
    only=["coreweave/fp4"],
    allow_fallbacks=False,
    quantizations=["fp4"],
    max_price=dict(prompt=0.10, completion=0.34),
)
PORT = 18429
log = OUT / "usage.jsonl"
mutex = threading.Lock()
client = httpx.Client(trust_env=False, timeout=180)
key = Path(os.environ["OPENROUTER_KEY_FILE"]).expanduser().read_text().strip()
if not key.startswith("sk-or-"):
    raise SystemExit("Missing OpenRouter key")
token = secrets.token_hex(32)
os.environ.update(
    OPENAI_API_KEY=token, MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT="3", TOKENIZERS_PARALLELISM="false"
)
active = set()
halt = threading.Event()


def entries():
    return [json.loads(s) for s in log.read_text().splitlines()] if log.exists() else []


def spent():
    d = {}
    for row in entries():
        d[row["rid"]] = D(str(row["amount"]))
    return sum(d.values(), D("0"))


def record(**r):
    with log.open("a") as f:
        f.write(json.dumps(dict(ts=time.time(), **r)) + "\n")
        f.flush()
        os.fsync(f.fileno())


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def reject(self, msg, code=403):
        self.send(code, dict(error=dict(code=code, message=msg, type="invalid_request_error")))

    def do_POST(self):
        m = re.fullmatch(r"/(base|sss)/(seed4[2-6])/v1/chat/completions", self.path)
        if not m or self.headers.get("Authorization") != "Bearer " + token:
            return self.reject("invalid path/auth")
        label = "/".join(m.groups())
        if label not in active or halt.is_set():
            return self.reject("inactive")
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if not (
            body.get("model") == MODEL
            and body.get("seed") == int(label[-2:])
            and body.get("tools")
            and body.get("temperature") == 1
            and body.get("top_p") == 0.95
            and body.get("top_k") == 64
        ):
            print("parameter mismatch", label, list(body.keys()))
            halt.set()
            return self.reject("parameters")
        body.pop("chat_template_kwargs", None)
        body.update(provider=PROVIDER, reasoning={"enabled": True}, max_tokens=32768)
        rid = secrets.token_hex(8)
        with mutex:
            # 262144 input at $0.10/M + 32768 output at $0.34/M < $0.038.
            if spent() + D(".04") > 1 or halt.is_set():
                halt.set()
                return self.reject("budget guard")
            record(rid=rid, run=label, amount=".04", state="reserved")
        try:
            response = client.post(
                "https://openrouter.ai/api/v1/chat/completions",
                json=body,
                headers={"Authorization": "Bearer " + key},
            )
            obj = response.json()
        except Exception as exc:
            print(label, type(exc).__name__)
            return self.reject("uncertain response", 503)
        if response.status_code != 200 or "error" in obj:
            code = obj.get("error", {}).get("code", response.status_code)
            msg = "provider request failed"
            print(label, code, msg)
            if code in [400, 401, 402, 403, 404, 422, 429] and not obj.get("usage"):
                with mutex:
                    record(rid=rid, run=label, amount=0, state="rejected", code=code)
            if code in [400, 401, 402, 403, 404, 422]:
                halt.set()
            return self.reject("provider error", 403 if halt.is_set() else 503)
        u = obj.get("usage", {})
        amount = u.get("cost")
        if amount is None or not (0 <= D(str(amount)) <= D(".04")) or obj.get("provider") != "CoreWeave":
            print("unexpected response", label, obj.get("provider"), amount)
            halt.set()
            return self.reject("unexpected billing/provider")
        with mutex:
            record(
                rid=rid,
                run=label,
                state="ok",
                provider=obj["provider"],
                model=obj["model"],
                amount=amount,
                prompt=u["prompt_tokens"],
                completion=u["completion_tokens"],
                finish=obj["choices"][0]["finish_reason"],
            )
            n = sum(r["run"] == label and r["state"] == "ok" for r in entries())
            if n == 1 or n % 10 == 0:
                print(label, n, spent(), u["prompt_tokens"])
        self.send(200, obj)


def run(cfg):
    p = ROOT / cfg["output"]
    label = str(p.relative_to(OUT))
    traj = p / "run" / TASK / (TASK + ".traj.json")
    if not (p / "run").exists() and not halt.is_set():
        print("start", label, time.strftime("%T"))
        active.add(label)
        try:
            with runner.locked(p / ".lock", nonblocking=True):
                tasks, native = runner.prepare(cfg, p, True, workspace=ROOT)
                if tasks != runner.read(PLAN.parent / label / "tasks.json"):
                    raise ValueError("task changed")
                with runner.container_scope(runner.docker_executable(native), p):
                    runner.solve(cfg, p, workspace=ROOT)
        finally:
            active.remove(label)
    if not traj.exists():
        raise RuntimeError("incomplete " + label)
    data = runner.read(traj)
    status = data["info"]["exit_status"]
    print("exit", label, status, time.strftime("%T"))
    if status not in (
        "Submitted",
        "TimeExceeded",
        "LimitsExceeded",
        "ContextWindowExceededError",
    ) or not any(m["role"] == "assistant" for m in data["messages"]):
        halt.set()
        raise RuntimeError("inspect " + label)


def grade(cfg):
    p = ROOT / cfg["output"]
    label = str(p.relative_to(OUT))
    mark = p / "evaluation/.complete"
    if not mark.exists():
        runner.grade(
            {**cfg["grading"], "env": {"PYTHONPATH": str(ROOT / "external/SWE-bench")}}, p, workspace=ROOT
        )
        mark.touch()
    print("graded", label)


if __name__ == "__main__":
    plan = json.loads(PLAN.read_text().replace("results/e03-prep", "results/e03-router"))
    plan["overrides"]["model"]["model_name"] = "openai/" + MODEL
    for v in plan["runs"]:
        label = v["output"].split("e03-router/")[1]
        v["overrides"]["model"]["model_kwargs"]["api_base"] = f"http://127.0.0.1:{PORT}/{label}/v1"
    write(OUT / "plan.json", plan)
    write(OUT / "provider.json", dict(provider=PROVIDER, reasoning={"enabled": True}, max_tokens=32768))
    configs = runner.configured_runs(plan, ROOT)
    runner.run_pipeline(
        plan, workspace=ROOT, resume=True, prepare_only=True, config_file=OUT / "plan.json"
    )
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with ThreadPoolExecutor(max_workers=2) as pool:
        for i in range(0, 10, 2):
            list(pool.map(run, configs[i : i + 2]))
    server.shutdown()
    server.server_close()
    print("finished inference", spent())
    for cfg in configs:
        grade(cfg)
