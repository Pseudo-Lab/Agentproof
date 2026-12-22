# Run from the pinned E03 reproduction directory after uv sync.
from pathlib import Path
import sys

sys.path.insert(0, str(Path.cwd()))
from scripts import run_experiment as runner

config = Path("configs/reproduction/smoke.json")
settings = runner.load_experiment(config)
run, = settings["runs"]
run["output"] = "results/reproduction/smoke-linux/seed42"
mounts = run["mounts"]
mounts[".local-runtime/uv-linux/bin/uv"] = mounts.pop("{uv}")
mounts[".local-runtime/cpython-3.12.11-linux-x86_64-gnu"] = mounts.pop("{python}")
runner.run_pipeline(settings, prepare_only=True, config_file=config)
print("Linux smoke preflight passed")
