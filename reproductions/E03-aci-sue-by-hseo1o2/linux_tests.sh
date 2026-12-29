#!/usr/bin/env bash
# Run from the pinned reproduction/ directory. Each suite gets a clean Linux container.
set -euo pipefail
export COPYFILE_DISABLE=1
runtime="$PWD/.local-runtime"
for suite in readme lint; do
    tar -cf - --exclude='*.pyc' --exclude=__pycache__ --exclude=.git \
        pyproject.toml uv.lock README.md LICENSE.md scripts tests configs tools src external/SWE-bench |
    docker run --rm -i --platform linux/amd64 \
        --mount "type=bind,src=$runtime/uv-linux/bin/uv,target=/usr/local/bin/uv,readonly" \
        --mount "type=bind,src=$runtime/cpython-3.12.11-linux-x86_64-gnu,target=/opt/aci-python,readonly" \
        --entrypoint /bin/bash swebench/sweb.eval.x86_64.pytest-dev_1776_pytest-5262 -c '
            set -e
            mkdir /tmp/runner
            cd /tmp/runner
            tar xf -
            export PATH=/usr/local/bin:/usr/bin:/bin HF_HUB_OFFLINE=1 LITELLM_LOCAL_MODEL_COST_MAP=True
            uv sync --locked --python /opt/aci-python/bin/python3.12 --extra research
            if [ "$1" = readme ]; then
                .venv/bin/python -m pytest -q -rs tests/aci/test_run_experiment.py \
                    tests/aci/test_repeated_success.py tests/aci/test_search_grep.py tests/aci/test_syntax_guard.py
            else
                uv pip install --python .venv/bin/python -r tools/slcat/edit-diff/requirements.txt
                .venv/bin/python -m pytest -q tests/aci/test_syntax_guard.py::LintGuardTests
            fi
        ' bash "$suite"
done
