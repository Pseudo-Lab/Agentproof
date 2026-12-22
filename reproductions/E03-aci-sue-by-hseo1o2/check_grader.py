"""Run the pinned SWE-bench evaluator on known controls, never as model predictions."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path.cwd()))
from scripts import run_experiment as runner

ids = ["pytest-dev__pytest-5262", "pytest-dev__pytest-6197", "pytest-dev__pytest-8399",
       "django__django-10973", "django__django-11138"]
out = Path(sys.argv[1]).resolve()
out.mkdir(parents=True, exist_ok=False)
root = Path("results/reproduction/base/seed42")
rows = [r for r in json.loads((root/"tasks.json").read_text()) if r["instance_id"] in ids]
assert sorted(r["instance_id"] for r in rows) == sorted(ids)
# A valid, unrelated file addition exercises patch application and failing tests.
negative = """diff --git a/e03_grading_control.txt b/e03_grading_control.txt
new file mode 100644
--- /dev/null
+++ b/e03_grading_control.txt
@@ -0,0 +1 @@
+E03 grading control
"""
for name in ("negative", "gold"):
    folder = out/name
    (folder/"run").mkdir(parents=True)
    (folder/"tasks.json").write_text(json.dumps(rows))
    predictions = {i:dict(instance_id=i, model_name_or_path=name,model_patch=negative) for i in ids}
    if name == "gold":
        data = json.loads((out/"negative/evaluation/tasks.json").read_text())
        for r in data:
            predictions[r["instance_id"]]["model_patch"] = r["patch"]
    (folder/"run/preds.json").write_text(json.dumps(predictions))
    config = json.loads(Path("configs/reproduction/common.json").read_text())["grading"]
    config["args"] += ["--max_workers","2","--timeout","600"]
    config["run_id"] = f"e03-{name}-control"
    runner.grade(config,folder,workspace=Path.cwd())
    print(name, "done",flush=True)
