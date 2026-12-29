"""Log usage from PR #10 reproduce.py without changing requests or responses."""
import io
import json
import runpy
import sys
import urllib.request
import urllib.error
import time
from datetime import datetime, timezone
from pathlib import Path

if __name__ == "__main__":
    log = Path(sys.argv.pop(1))
    trace = None
    if sys.argv[1] == "--resume":
        del sys.argv[1]
        trace = Path(sys.argv.pop(1))
    extended = log.stem.endswith("_r345") or trace is not None
    runner = Path("src/w8_gated_memory/reproduce.py").resolve()
    sys.path.insert(0, str(runner.parent))
    sys.argv[0] = str(runner)
    original = urllib.request.urlopen
    spent = sum(json.loads(s)["cost"] for s in log.read_text().splitlines()) if trace else 0
    with log.open("a" if trace else "x") as stream:
        def observe(request, *args, **kwargs):
            global spent
            if getattr(request, "full_url", "") != "https://openrouter.ai/api/v1/chat/completions":
                return original(request, *args, **kwargs)
            if spent >= 0.50:
                raise RuntimeError("Per-job cost guard")
            for attempt in range(10):
                try:
                    with original(request, *args, **kwargs) as response:
                        raw = response.read()
                    break
                except urllib.error.HTTPError as error:
                    if not extended or error.code not in (404, 429, 502, 503, 504) or attempt == 9:
                        raise
                    try:
                        diagnostic = error.read()
                        err = json.loads(diagnostic).get("error", {})
                        detail = err.get("message", "")[:120]
                        print(f"  HTTP {error.code}: {detail}", flush=True)
                    except (ValueError, TypeError):
                        print(f'  HTTP {error.code}: {error.headers.get("Content-Type")}, {len(diagnostic)} bytes', flush=True)
                    retry = error.headers.get("Retry-After", "")
                    wait = max(min(30, 10 * (attempt + 1)), int(retry) if retry.isdigit() else 0)
                    print(f"  [HTTP {error.code}] waiting {wait}s before retry", flush=True)
                    time.sleep(wait)
            data = json.loads(raw)
            usage = data["usage"]
            spent += usage["cost"]
            schema = json.loads(request.data)["response_format"]["json_schema"]["name"]
            event = dict(utc=datetime.now(timezone.utc).isoformat(), kind=schema,
                         provider=data.get("provider"), model=data["model"], id=data["id"],
                         **{k: usage[k] for k in ["prompt_tokens", "completion_tokens", "cost"]})
            if schema != "tracked_action":
                event["note"] = data["choices"][0]["message"]["content"]
            print(json.dumps(event, ensure_ascii=False), file=stream, flush=True)
            return io.BytesIO(raw)

        urllib.request.urlopen = observe
        if trace:
            from resume import resume
            resume(log, trace)
        else:
            runpy.run_path(str(runner), run_name="__main__")
