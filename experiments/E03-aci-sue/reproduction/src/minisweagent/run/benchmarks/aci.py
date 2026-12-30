"""Configured deadline model and agent for mini's native batch CLI.

Mini owns the loop, accounting, files and resume. AnyIO and GNU timeout enforce
the work deadline. The named interface adapts original CLI metadata and uses
stage policy/descriptions from config; it adds no runner or shell tool.
"""
import ast
import asyncio
import copy
import hashlib
import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
import shlex
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import litellm
from anyio import fail_after
from anyio.from_thread import BlockingPortalProvider
from jinja2 import StrictUndefined, Template
from tenacity import AsyncRetrying

from minisweagent.config import get_config_from_spec
from minisweagent.environments.docker import DockerEnvironment
from minisweagent.exceptions import FormatError, Submitted, TimeExceeded
from minisweagent.models.litellm_model import LitellmModel, LitellmModelConfig, logger
from minisweagent.models.utils.actions_toolcall import BASH_TOOL
from minisweagent.models.utils.retry import retry
from minisweagent.run.benchmarks.utils.common import ProgressTrackingAgent


def patch_command(paths=None):
    """Native git path selection, shared by submission and deadline recovery."""
    paths = paths if isinstance(paths, list) else [paths] if paths is not None else []
    return "git add -N . && git diff --binary HEAD -- " + shlex.join([*(paths or ["."]), ":!patch.txt"])


def time_exceeded():
    return TimeExceeded({"role": "exit", "content": "TimeExceeded",
                         "extra": {"exit_status": "TimeExceeded", "submission": ""}})


class DeadlineModel(LitellmModel):
    # Native query owns parsing/accounting; move its retry policy inside the
    # cancellable async deadline so retry sleeps cannot extend the budget.
    abort_exceptions = [BaseException]
    deadline = float("inf")
    portal_provider = BlockingPortalProvider()

    def _query(self, messages, **kwargs):
        async def request():
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise time_exceeded()
            try:
                with fail_after(remaining) as deadline_scope:
                    policy = retry(logger=logger,
                                   abort_exceptions=[*LitellmModel.abort_exceptions, asyncio.CancelledError])
                    async for attempt in AsyncRetrying(retry=policy.retry, wait=policy.wait, stop=policy.stop,
                                                       before_sleep=policy.before_sleep, reraise=policy.reraise):
                        with attempt:
                            return await litellm.acompletion(
                                model=self.config.model_name, messages=messages,
                                **({"tools": [BASH_TOOL]} | self.config.model_kwargs | kwargs),
                            )
            except TimeoutError:
                if not deadline_scope.cancel_called:
                    raise
                raise time_exceeded() from None
            except litellm.exceptions.AuthenticationError as error:
                # Preserve the original LiteLLM model's configuration guidance.
                error.message += " You can permanently set your API key with `mini-extra config set KEY VALUE`."
                raise
        with self.portal_provider as portal:
            return portal.call(request)


class DeadlineEnvironment:
    """Delegate command execution with the remaining budget."""
    def __init__(self, environment, deadline):
        self.environment = environment
        self.deadline = deadline

    def __getattr__(self, name):
        return getattr(self.environment, name)

    def execute(self, action):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise time_exceeded()
        limit = min(remaining, self.config.timeout)
        original = getattr(self.config, "interpreter", None)
        if original is not None:
            self.config.interpreter = ["timeout", "--signal=KILL", f"{limit:.6f}", *original]
        try:
            result = self.environment.execute(action, timeout=limit if original is None else limit + 2)
        except Submitted:
            if time.monotonic() >= self.deadline:
                raise time_exceeded() from None
            raise
        finally:
            if original is not None:
                self.config.interpreter = original
        if time.monotonic() >= self.deadline:
            raise time_exceeded()
        return result


class PairedVerificationEnvironment:
    """Optional captured verification around the existing native environment.

    One active pair, latest pending request. The native helper owns test parsing
    and rendering; this wrapper owns only capture, transport and Docker cleanup.
    """
    def __init__(self, environment, deadline):
        if not isinstance(environment, DockerEnvironment):
            raise ValueError('isolated verification requires the native Docker environment')
        self.environment, self.deadline = environment, deadline
        self.interpreter = list(environment.config.interpreter)
        self.bundle = Path(environment.config.env['BASH_ENV']).parent
        self.executor = ThreadPoolExecutor(max_workers=2)
        self.lock = threading.RLock()
        self.stopping = False
        self.owned = {}
        self.records = []
        self.active = None
        self.handled = None
        self.latest = None
        self.action_count = 0

    def __getattr__(self, name):
        return getattr(self.environment, name)

    def _remaining(self):
        if self.deadline == float('inf'):
            return None
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise time_exceeded()
        return remaining

    def _helper_command(self, environment, *args):
        config = environment.config
        command = [config.executable, 'exec', '-i', '-w', config.cwd]
        variables = {k: os.environ[k] for k in config.forward_env if k in os.environ}
        variables.update(config.env)
        variables['ACI_EDIT_REPORT_PID'] = 'captured-helper'
        for key, value in variables.items():
            command.extend(['-e', f'{key}={value}'])
        helper = [str(self.bundle / '.venv/bin/python'), '-I',
                  str(self.bundle / 'related_tests.py'), *args]
        if args[0] in ('request', 'captured-feedback'):
            # Metadata uses the private interpreter and Git only. Repeating
            # native shell/conda initialization on every read adds no context.
            return [*command, environment.container_id, *helper]
        # Test execution still initializes the image's native environment.
        return [*command, environment.container_id, *self.interpreter, shlex.join(helper)]

    def _helper(self, *args, payload=None):
        result = subprocess.run(self._helper_command(self.environment, *args),
                                input=json.dumps(payload) if payload is not None else '',
                                text=True, capture_output=True, timeout=self._remaining())
        if result.returncode:
            raise RuntimeError(result.stderr or result.stdout or 'verification helper failed')
        return json.loads(result.stdout)

    def _remove_container(self, environment, record):
        with self.lock:
            identity = environment.container_id
            environment.container_id = None
        if identity is None:
            return
        executable = environment.config.executable
        try:
            removed = subprocess.run([executable, 'rm', '-f', identity], capture_output=True,
                                     text=True, timeout=60)
            listed = subprocess.run([executable, 'ps', '-aq', '--no-trunc', '--filter', f'id={identity}'],
                                    capture_output=True, text=True, timeout=30, check=True)
            absent = identity not in listed.stdout.splitlines()
            record['cleanup'] = dict(container=identity, returncode=removed.returncode, absent=absent)
            if not absent:
                with self.lock:
                    environment.container_id = identity
        except Exception as error:
            record['cleanup_error'] = repr(error)
            with self.lock:
                environment.container_id = identity

    @staticmethod
    def _unavailable(error, seconds=0, log=''):
        return dict(outcome='unavailable', status={}, reason={}, returncode=None, timed_out=False,
                    seconds=seconds, detail='captured execution unavailable', first_error=str(error),
                    log=log, test_units={'units': {}, 'detail': 'native unit report unavailable'})

    def _side(self, work, side, config):
        record = work['record']['phases'][side]
        environment = None
        started = time.monotonic()
        final = False
        noise = []
        try:
            with self.lock:
                if self.stopping:
                    raise RuntimeError('verification cancelled before container creation')
                environment = DockerEnvironment(**config)
                self.owned[environment.container_id] = (environment, record)
                record['container'] = environment.container_id
            with self.lock:
                if self.stopping:
                    raise RuntimeError('verification cancelled before native execution')
                process = subprocess.Popen(
                    self._helper_command(environment, 'run-captured-side', work['job']['id'], side),
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, errors='replace')
            for line in process.stdout:
                try:
                    packet = json.loads(line)
                    if (packet.get('id') != work['job']['id'] or packet.get('side') != side
                            or packet.get('kind') not in ('unit_observation', 'side_result')):
                        raise ValueError('not a callback packet')
                except (ValueError, AttributeError):
                    noise.append(line)
                    continue
                packet['received_at'] = time.monotonic()
                work['queue'].put(packet)
                if packet['kind'] == 'side_result':
                    final = True
            record['helper_returncode'] = process.wait()
            if not final:
                raise RuntimeError('native helper ended without a final result')
        except Exception as error:
            record['error'] = repr(error)
            if not final:
                work['queue'].put(dict(kind='side_result', id=work['job']['id'], side=side,
                    result=self._unavailable(error, time.monotonic() - started, ''.join(noise))))
        finally:
            record['wall_seconds'] = time.monotonic() - started
            record['bootstrap_output'] = ''.join(noise)
            if environment is not None:
                self._remove_container(environment, record)

    def _remove_image(self, work):
        if work.get('image_removed'):
            return
        result = subprocess.run([self.config.executable, 'image', 'rm', work['tag']],
                                text=True, capture_output=True, timeout=60)
        listed = subprocess.run([self.config.executable, 'image', 'ls', '-q', work['tag']],
                                capture_output=True, text=True, timeout=30, check=True)
        absent = not listed.stdout.strip()
        work['record']['image_cleanup'] = dict(returncode=result.returncode, absent=absent,
                                                error=result.stderr if not absent else '')
        work['image_removed'] = absent

    def _capture(self, request):
        job = request['job']
        self.handled = job['id']
        if not job['revision'] or request['revision'] != job['revision']:
            return '[tests] unchecked: pending request no longer matches the worktree\n'
        inspected = subprocess.run([self.config.executable, 'inspect', self.container_id],
                                   text=True, capture_output=True, check=True, timeout=self._remaining())
        if any(mount['RW'] for mount in json.loads(inspected.stdout)[0]['Mounts']):
            return '[tests] unchecked: writable container mounts cannot be captured by this backend\n'
        capture = dict(label=f'v{len(self.records) + 1}', action=self.action_count,
                       requested_action=self.latest['action'])
        record = dict(job=job, capture=capture, started_at=time.monotonic(), phases={
            'current': {}, 'baseline': {}}, deliveries=[])
        work = dict(job=job, capture=capture, record=record, queue=Queue(), states={
            'current': {}, 'baseline': {}}, finals={}, ack={}, dirty=False, pending=False,
            futures=[], tag='aci-verification:' + uuid.uuid4().hex)
        self.records.append(record)
        self.active = work
        started = time.monotonic()
        # Retain the commit handle on timeout. Cleanup waits for its native
        # terminal state before removing the uniquely owned image tag.
        work['commit'] = subprocess.Popen([self.config.executable, 'commit', self.container_id, work['tag']],
                                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        stdout, stderr = work['commit'].communicate(timeout=self._remaining())
        record['capture_seconds'] = time.monotonic() - started
        if work['commit'].returncode:
            raise RuntimeError(stderr or 'native capture failed')
        capture['image'] = stdout.strip()
        config = copy.deepcopy(self.config.model_dump())
        config.update(image=capture['image'], interpreter=self.interpreter)
        config['env'].update(ACI_EDIT_TESTS='0', ACI_TESTS_ISOLATED='0', ACI_TESTS_EARLY_CURRENT='0')
        for side in ('current', 'baseline'):
            work['futures'].append(self.executor.submit(self._side, work, side, copy.deepcopy(config)))
        return (f"[tests] started in the background: capture {capture['label']} after command "
                f"{capture['action']}; paired native runs (the result comes with a later command)\n")

    @staticmethod
    def _drain_events(work):
        """Keep the latest native observations and final results in one place."""
        while True:
            try:
                packet = work['queue'].get_nowait()
            except Empty:
                break
            side = packet['side']
            if packet['kind'] == 'unit_observation':
                work['states'][side][packet['unit']] = packet
            else:
                work['finals'][side] = packet['result']
                work['record']['phases'][side]['result'] = packet['result']
            work['dirty'] = True

    def _collect(self):
        work = self.active
        if work is None:
            return ''
        self._drain_events(work)
        text = ''
        if work['dirty'] or work['pending']:
            payload = {key: work[key] for key in ('job', 'capture', 'states', 'finals', 'ack')}
            rendered = self._helper('captured-feedback', payload=payload)
            text = rendered['text']
            work.update(ack=rendered['ack'], pending=rendered['pending'], dirty=False)
            if text:
                work['record']['deliveries'].append(dict(at=time.monotonic(), text=text,
                                                         final=work['ack'].get('final', False)))
        if work['ack'].get('final') and all(future.done() for future in work['futures']):
            for future in work['futures']:
                future.result()
            self._remove_image(work)
            if work.get('image_removed'):
                work['record']['finished_at'] = time.monotonic()
                self.active = None
        return text

    def execute(self, action, *, timeout=None):
        self.action_count += 1
        result = self.environment.execute(action, timeout=timeout)
        command = action.get('command', '')
        if ('COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT' in command
                or 'git add -N . && git diff --binary HEAD' in command):
            return result
        self._remaining()
        feedback, notice = '', ''
        try:
            feedback = self._collect()
            request = self._helper('request', self.handled or '', 'busy' if self.active else 'idle')
            if request['job'] and (self.latest is None or self.latest['id'] != request['job']['id']):
                self.latest = dict(id=request['job']['id'], action=self.action_count)
            if self.active is None and request['job'] and request['job']['id'] != self.handled:
                notice = self._capture(request)
        except TimeExceeded:
            raise
        except subprocess.TimeoutExpired:
            if self.deadline <= time.monotonic():
                raise time_exceeded() from None
            notice = '[tests] unchecked: verification transport timed out\n'
        except Exception as error:
            notice = f'[tests] unchecked: {type(error).__name__}: {error}\n'
            if self.active is not None and not self.active['futures']:
                self.active['record']['setup_error'] = repr(error)
                # A failed daemon query is not proof the capture image is gone.
                # Keep ownership for close(), even when setup cannot proceed.
                try:
                    self._remove_image(self.active)
                except Exception as cleanup_error:
                    self.active['record']['cleanup_error'] = repr(cleanup_error)
                if self.active.get('image_removed'):
                    self.active = None
        return dict(result, output=feedback + result['output'] + notice)

    def close(self):
        with self.lock:
            self.stopping = True
        work = self.active
        if work is not None and 'commit' in work:
            try:
                work['commit'].communicate(timeout=60)
            except subprocess.TimeoutExpired:
                work['record']['cleanup_error'] = 'native capture still running; image tag retained for cleanup'
        for environment, record in list(self.owned.values()):
            self._remove_container(environment, record)
        self.executor.shutdown(wait=True, cancel_futures=True)
        for environment, record in list(self.owned.values()):
            self._remove_container(environment, record)
        if work is not None:
            # Preserve results that completed after the final model observation.
            self._drain_events(work)
            if work.get('commit') is None or work['commit'].poll() is not None:
                self._remove_image(work)
            work['record']['closed_at'] = time.monotonic()


_TESTS_BLOCK_RE = re.compile(
    r"\[tests\] [^\n]*\n(?:.*?\n)?\[tests\] end; the output of this command follows\n?",
    re.DOTALL,
)


def _compact_messages(messages, keep_recent_turns=8, max_total_chars=65000):
    """Return a compacted message view for the model without mutating stored history."""
    cutoff = len(messages) - keep_recent_turns * 2
    if cutoff <= 2:
        return list(messages)
    compacted = [dict(m) for m in messages]
    # 1. Strip superseded [tests] blocks from older turns.
    latest_tests = max(
        (i for i, m in enumerate(compacted)
         if m.get("role") == "tool" and "[tests]" in (m.get("content") or "")),
        default=-1,
    )
    for i in range(2, cutoff):
        m = compacted[i]
        if m.get("role") != "tool":
            continue
        content = m.get("content") or ""
        if i < latest_tests and "[tests]" in content:
            content = _TESTS_BLOCK_RE.sub("[tests] (superseded by newer result)\n", content)
            m["content"] = content
    # 2. Fold earlier exact duplicate tool outputs (> 400 chars).
    seen = set()
    for i in range(len(compacted) - 1, 1, -1):
        m = compacted[i]
        if m.get("role") != "tool":
            continue
        content = m.get("content") or ""
        if len(content) > 400:
            if content in seen and i < cutoff:
                m["content"] = "[omitted: identical output repeated later]"
            else:
                seen.add(content)
    # 3. Trim oldest non-recent tool outputs if total chars still exceed budget.
    total = sum(len(m.get("content") or "") for m in compacted)
    if total > max_total_chars:
        for i in range(2, cutoff):
            if total <= max_total_chars:
                break
            m = compacted[i]
            if m.get("role") != "tool":
                continue
            content = m.get("content") or ""
            if len(content) > 400:
                trimmed = content[:150] + "\n...[older output trimmed]...\n" + content[-150:]
                total -= len(content) - len(trimmed)
                m["content"] = trimmed
    return compacted


def _adaptive_budgets(messages, last_message=None, base_output=3000, base_tests=1200, context_limit=32768):
    """Scale configured output budgets down to 0.5x as actual usage approaches context_limit."""
    usage = (last_message or {}).get("extra", {}).get("response", {}).get("usage") or {}
    tokens = usage.get("total_tokens") or (
        (usage.get("prompt_tokens") or 0) + (usage.get("completion_tokens") or 0)
    )
    if not tokens:
        tokens = sum(
            len(m.get("content") or "") + len(json.dumps(m.get("tool_calls") or ""))
            for m in messages
        ) / 3.0
    scale = max(0.5, min(1.0, 1.5 - tokens / context_limit))
    return {
        "ACI_OUTPUT_CHARS": str(int(round(base_output * scale))),
        "ACI_TESTS_CHARS": str(base_tests),
    }


class BudgetAgent(ProgressTrackingAgent):
    portal_provider = DeadlineModel.portal_provider

    def query(self):
        base_env = self.env
        while isinstance(base_env, (DeadlineEnvironment, PairedVerificationEnvironment)):
            base_env = base_env.environment
        if base_env.config.env.get('ACI_COMPACT_HISTORY') != '1':
            return super().query()
        saved = self.messages
        self.messages = _compact_messages(saved)
        try:
            message = super().query()
        except Exception:
            self.messages = saved
            raise
        self.messages = [*saved, message]
        return message

    def execute_actions(self, message):
        base_env = self.env
        while isinstance(base_env, (DeadlineEnvironment, PairedVerificationEnvironment)):
            base_env = base_env.environment
        variables = base_env.config.env
        adaptive = (
            _adaptive_budgets(
                self.messages,
                last_message=message,
                base_output=int(variables.get('ACI_OUTPUT_CHARS', 3000)),
                base_tests=int(variables.get('ACI_TESTS_CHARS', 1200)),
                context_limit=int(variables.get('ACI_CONTEXT_LIMIT', 32768)),
            )
            if variables.get('ACI_ADAPTIVE_BUDGET') == '1'
            else {}
        )
        if variables.get('ACI_EDIT_FILTER') != '1' and not adaptive:
            return super().execute_actions(message)
        updates = dict(adaptive)
        if variables.get('ACI_EDIT_FILTER') == '1':
            identity = uuid.uuid4().hex
            updates.update(ACI_EDIT_OBSERVATION_ID=identity,
                           ACI_EDIT_VISIBLE=getattr(self, '_edit_filter_visible', ''))
        base_env.config.env = {**variables, **updates}
        try:
            observations = super().execute_actions(message)
        finally:
            base_env.config.env = variables
        if variables.get('ACI_EDIT_FILTER') == '1':
            receipt = json.dumps(dict(identity=identity, contents=[m['content'] for m in observations
                                                                 if isinstance(m.get('content'), str)]))
            # Keep private IPC below exec's per-argument limit. Oversized evidence
            # grants nothing; it must never prevent the next native action running.
            self._edit_filter_visible = receipt if len(receipt.encode()) <= 65536 else ''
        return observations

    def run(self, task="", **kwargs):
        self._edit_filter_visible = ''
        seconds = self.config.wall_time_limit_seconds
        deadline = time.monotonic() + seconds if seconds else float("inf")
        if hasattr(self.model, 'deadline'):
            self.model.deadline = deadline
        original_env = self.env
        self.env = DeadlineEnvironment(original_env, deadline)
        verification = None
        try:
            if original_env.config.env.get('ACI_TESTS_ISOLATED') == '1':
                verification = PairedVerificationEnvironment(original_env, deadline)
                self.env = DeadlineEnvironment(verification, deadline)
            try:
                info = super().run(task, **kwargs)
            except litellm.ContextWindowExceededError:
                # Native mini already records the provider error as an exit
                # message. Preserve it and recover edits before container cleanup,
                # just as for the other exhausted execution budgets.
                info = self.messages[-1]["extra"]
            finally:
                # Persist mini's existing timer before recovery and cleanup.
                if self.messages and self.messages[-1].get("role") == "exit":
                    self.messages[-1]["extra"]["elapsed_seconds"] = (
                        self.get_template_vars()["elapsed_seconds"]
                    )
            if info.get("exit_status") in {"TimeExceeded", "LimitsExceeded", "ContextWindowExceededError"}:
                # Include new nonignored files; exclude mini's patch output artifact.
                result = original_env.execute({"command": patch_command()}, timeout=30)
                if result["returncode"] != 0:
                    raise RuntimeError(f"Could not recover patch after budget exhaustion: {result['output']}")
                info.update(submission=result["output"], autosubmitted=True)
            return info
        finally:
            self.env = original_env
            if verification is not None:
                try:
                    verification.close()
                except Exception as error:
                    verification.records.append({'cleanup_error': repr(error)})
                finally:
                    if self.messages:
                        self.messages[-1].setdefault('extra', {})['verification'] = verification.records
            if original_env.config.env.get("ACI_EDIT_FILTER") == "1" and self.messages:
                # Post-run provenance only: never append a tool observation or
                # expose callback decisions to the model. Native mini saves extra.
                extra = self.messages[-1].setdefault("extra", {})
                original_variables = original_env.config.env
                try:
                    original_env.config.env = {**original_variables, "BASH_ENV": "/dev/null"}
                    result = original_env.execute({"command":
                        'cat "$(git rev-parse --git-path aci-edit-filter/decisions.jsonl)"'}, timeout=30)
                    extra["edit_filter"] = ([json.loads(line) for line in result["output"].splitlines()]
                                            if result["returncode"] == 0 else {"unavailable": True})
                except Exception as error:
                    extra["edit_filter"] = {"unavailable": type(error).__name__}
                finally:
                    original_env.config.env = original_variables
            # Native batch relies on __del__; retained references can keep its last container alive.
            original_env.cleanup()


class AuditedEditingAgent(BudgetAgent):
    """Optional evaluator-only source snapshots; the native loop/output stay unchanged."""

    def __init__(self, *args, edit_audit_dir, **kwargs):
        super().__init__(*args, **kwargs)
        self._edit_audit_dir = Path(edit_audit_dir) / self.instance_id
        self._edit_audit_dir.mkdir(parents=True, exist_ok=True)
        self._edit_audit_sequence = 0

    def _capture_edit_state(self, label):
        started = time.monotonic()
        environment = self.env
        while isinstance(environment, DeadlineEnvironment):
            environment = environment.environment
        config = environment.config
        record = dict(sequence=self._edit_audit_sequence, label=label)
        try:
            # Bypass model-visible hooks. The repository's original shell setup
            # selects its native Python; compile() below never writes bytecode.
            command = [config.executable, 'exec', '-i', '-w', config.cwd,
                       '-e', 'BASH_ENV=/dev/null', environment.container_id,
                       'bash', '-c', '. /root/.bashrc; python /opt/aci-edit-audit.py']
            result = subprocess.run(command, capture_output=True, text=True, timeout=30)
            if result.returncode:
                raise RuntimeError(result.stderr or result.stdout)
            state = json.loads(result.stdout)
            payload = json.dumps(state, sort_keys=True, ensure_ascii=True).encode()
            identity = hashlib.sha256(payload).hexdigest()
            path = self._edit_audit_dir / (identity + '.json')
            if not path.exists():
                path.write_bytes(payload)
            record['state_sha256'] = identity
        except Exception as error:
            record['error'] = repr(error)
        record['seconds'] = time.monotonic() - started
        with (self._edit_audit_dir / 'events.jsonl').open('a') as stream:
            stream.write(json.dumps(record) + '\n')

    def run(self, task='', **kwargs):
        self._capture_edit_state('initial')
        return super().run(task, **kwargs)

    def execute_actions(self, message):
        self._edit_audit_sequence += 1
        try:
            return super().execute_actions(message)
        finally:
            # Also retain mutations made by a command that submits or times out.
            self._capture_edit_state('after_action')


class ACIModelConfig(LitellmModelConfig):
    tool_sources: list[dict]
    tools: dict
    stage_order: list[str]


def tool_definitions(config):
    """Read the two upstream metadata formats without importing their frameworks."""
    root = Path(__file__).resolve().parents[4]
    definitions = {}
    for source in config.tool_sources:
        path = root / source["path"]
        if path.suffix == ".py":
            tree = ast.parse(path.read_text())
            methods = next(node for node in tree.body
                           if isinstance(node, ast.ClassDef) and node.name == source["class_name"])
            names = {command.name for command in (root / source["commands"]).iterdir()}
            items = {method.name: {
                "docstring": ast.get_docstring(method),
                "arguments": [{"name": arg.arg, "type": "string", "required": True}
                              for arg in method.args.args if arg.arg != "self"],
            } for method in methods.body if isinstance(method, ast.FunctionDef) and method.name in names}
        else:
            items = get_config_from_spec(path)["tools"]
        for name, definition in items.items():
            definitions[name] = definition | {
                "stage": source["stage"], "executable": f"{source['executable_dir']}/{name}"}
    return definitions | config.tools


def schema(name, definition):
    properties = {}
    for arg in definition["arguments"]:
        properties[arg["name"]] = {"type": arg["type"], "description": arg.get("description", arg["name"])}
        if arg["type"] == "array":
            properties[arg["name"]].update(items={"type": "string"})
    return {"type": "function", "function": {
        "name": name, "description": definition["docstring"],
        "parameters": {"type": "object", "properties": properties,
                       "required": [arg["name"] for arg in definition["arguments"] if arg.get("required")]},
    }}


def cli_command(definition, values):
    """Quote data once, protect option-like text, and use only fixed executables."""
    positional, options = [], []
    for arg in definition["arguments"]:
        if arg["name"] not in values:
            continue
        value = "" if values[arg["name"]] is None else str(values[arg["name"]])
        if "argument_format" in arg:
            flag = arg["argument_format"].split()[0]
            options.append(f"{flag}={value}")
        else:
            positional.append(value)
    command = shlex.join([definition["executable"], *options, "--", *positional])
    return "exec " + command


def test_command(targets, *, django=False):
    from swebench.harness.constants.python import TEST_DJANGO, TEST_PYTEST

    targets = targets if isinstance(targets, list) else [targets]
    argv = shlex.split(TEST_DJANGO if django else TEST_PYTEST)
    return "exec " + shlex.join([*argv, *targets])


class ACIModel(DeadlineModel):
    def __init__(self, **kwargs):
        super().__init__(config_class=ACIModelConfig, **kwargs)
        self.definitions = tool_definitions(self.config)
        self.stage = self.config.stage_order[0]
        self.completed_stages = set()

    def available_names(self):
        order = self.config.stage_order
        stages = {None, order[0]}
        stages.update(stage for previous, stage in zip(order, order[1:])
                      if previous in self.completed_stages)
        return [name for name, item in self.definitions.items() if item["stage"] in stages]

    def _query(self, messages, **kwargs):
        return super()._query(messages, tools=[schema(name, self.definitions[name]) for name in self.available_names()], **kwargs)

    def _parse_actions(self, response):
        calls = response.choices[0].message.tool_calls or []
        try:
            if len(calls) != 1:
                raise ValueError("Return exactly one named tool call per response.")
            call = calls[0]
            name = call.function.name
            if name not in self.available_names():
                raise ValueError(f"Tool {name!r} is unavailable in stage {self.stage}. Available: {self.available_names()}")
            values = json.loads(call.function.arguments)
            if not isinstance(values, dict):
                raise ValueError("Tool arguments must be a JSON object.")
            required = {arg["name"] for arg in self.definitions[name]["arguments"] if arg.get("required")}
            if missing := required - values.keys():
                raise ValueError(f"Missing required arguments: {sorted(missing)}")
            values = {arg["name"]: values[arg["name"]] for arg in self.definitions[name]["arguments"]
                      if arg["name"] in values}
        except (ValueError, TypeError) as error:
            content = Template(self.config.format_error_template, undefined=StrictUndefined).render(
                error=str(error), actions=[], has_tool_calls=bool(calls),
                finish_reason=response.choices[0].finish_reason,
            )
            raise FormatError({"role": "user", "content": content,
                               "extra": {"interrupt_type": "FormatError"}}) from error
        action = {"tool": name, "arguments": values, "tool_call_id": call.id, "stage_before": self.stage}
        if "executable" in self.definitions[name]:
            action["command"] = cli_command(self.definitions[name], values)
        return [action]


class ACIAgent(BudgetAgent):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.env._check_finished = lambda output: None

    def execute_actions(self, message):
        action, = message["extra"]["actions"]
        name, values = action["tool"], action["arguments"]
        try:
            if name == "run_tests":
                action["command"] = test_command(values["targets"], django=self.instance_id.startswith("django__"))
            elif name in {"view_diff", "submit"}:
                action["command"] = patch_command(values.get("paths"))
        except (ValueError, TypeError) as error:
            output = {"returncode": 64, "output": str(error), "exception_info": ""}
        else:
            output = self.env.execute(action)
        if stage := self.model.definitions[name]["stage"]:
            self.model.stage = stage
            self.model.completed_stages.add(stage)
        action["stage_after"] = self.model.stage
        output.setdefault("extra", {}).update(stage=self.model.stage, tool=name)
        observations = self.add_messages(*self.model.format_observation_messages(message, [output], self.get_template_vars()))
        if name == "submit" and output["returncode"] == 0:
            raise Submitted({"role": "exit", "content": "Submitted", "extra": {
                "exit_status": "Submitted", "submission": output["output"]}})
        return observations
