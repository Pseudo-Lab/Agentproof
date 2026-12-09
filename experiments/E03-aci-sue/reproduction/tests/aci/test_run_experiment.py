import json
from contextlib import contextmanager
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import yaml

from scripts import run_experiment as launcher


class TaskSelectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'tasks.json'
        self.rows = [dict(instance_id=i, repo='owner/repo', base_commit='base', problem_statement='Fix it',
                          image_name='sha256:fixture', patch='GOLD', test_patch='HIDDEN', FAIL_TO_PASS=['hidden'])
                     for i in ['one', 'two']]
        self.path.write_text(json.dumps(self.rows))

    def test_pinned_dataset_preserves_order_and_only_passes_public_fields(self):
        selection = self.path.parent / 'selection.json'
        selection.write_text(json.dumps({'task_ids': ['two', 'one'], 'gpus': [0, 1]}))
        config = {'dataset': 'fixture', 'revision': 'pinned', 'split': 'test', 'selection': str(selection)}
        with patch('datasets.load_dataset', return_value=self.rows) as load:
            selected = launcher.tasks(config)
        load.assert_called_once_with('fixture', name=None, split='test', revision='pinned')
        self.assertEqual([r['instance_id'] for r in selected], ['two', 'one'])
        self.assertTrue(all(set(r) == set(launcher.PUBLIC_FIELDS) for r in selected))

    def test_invalid_or_duplicate_selection_is_not_silently_reduced(self):
        for ids in [[], ['missing'], ['one', 'one']]:
            with self.subTest(ids=ids), self.assertRaises(ValueError):
                launcher.tasks(dict(source=str(self.path), ids=ids))

    def test_handoff_is_rejected(self):
        self.rows[0]['problem_statement'] += '<shared_search_observations>old search'
        self.path.write_text(json.dumps(self.rows))
        with self.assertRaises(ValueError):
            launcher.tasks(dict(source=str(self.path)))

    def test_resume_requires_same_settings_and_prepared_tasks(self):
        workspace = self.path.parent
        output = workspace / 'run'
        output.mkdir()
        original = {'data': {'source': self.path.name},
                    'overrides': {'environment': {'environment_class': 'local'}}}
        checkpoint, _ = launcher.prepare(original, output, False, workspace=workspace)
        (output / 'experiment.yaml').write_text(yaml.safe_dump(original | {'index': {'measurements': 'unused'}}))
        with self.assertRaisesRegex(ValueError, 'output exists'):
            launcher.prepare(original, output, False, workspace=workspace)
        with self.assertRaisesRegex(ValueError, 'same config'):
            launcher.prepare(original | {'workers': 2}, output, True, workspace=workspace)
        preset = workspace / 'verified100.json'
        preset.write_text(json.dumps(original['data']))
        named = original | {'data': 'verified100'}
        with patch.object(launcher, 'DATASETS', workspace):
            self.assertEqual(launcher.prepare(named, output, True, workspace=workspace)[0], checkpoint)
            preset.write_text(json.dumps(original['data'] | {'ids': ['two', 'one']}))
            with self.assertRaisesRegex(ValueError, 'selected tasks changed'):
                launcher.prepare(named, output, True, workspace=workspace)

    def test_server_does_not_start_on_disallowed_or_occupied_gpu(self):
        with patch.object(launcher.subprocess, 'check_output', return_value='2048\n') as occupancy, \
             patch.object(launcher.subprocess, 'Popen') as start:
            with self.assertRaises(ValueError):
                launcher.start_server(dict(gpu=0, port=19823), self.path.parent)
            occupancy.assert_not_called()
            with self.assertRaises(RuntimeError):
                launcher.start_server(dict(gpu=3, port=19823), self.path.parent)
            start.assert_not_called()

    def test_json_pipeline_injects_only_selected_stages_and_resumes(self):
        workspace = self.path.parent
        self.rows[0].pop('image_name')
        self.path.write_text(json.dumps(self.rows))
        external = workspace / 'external.yaml'
        external.write_text(yaml.safe_dump({
            'model': {'model_name': 'openai/alternate', 'model_kwargs': {'api_base': 'https://example.test/v1'}},
            'environment': {'environment_class': 'local'},
        }))
        config = {
            'extends': 'profiles.yml#fixture',
            'configs': [external.name],
            'snapshot': [],
            'index': {'measurements': 'unavailable'},
            'runs': [{'extends': 'profiles.yml#first', 'output': 'first'}, {'output': 'second'}],
            'grading': {'dataset_name': 'evaluator-only.json'},
            'report': {'output': 'metrics', 'success': {'k': [1], 'methods': {'example': ['first', 'second']}}},
        }
        profiles = {
            'fixture': {'data': {'source': self.path.name, 'ids': ['one']}},
            'first': {'workers': 2},
        }
        (workspace / 'profiles.yml').write_text(yaml.safe_dump(profiles))
        config_file = workspace / 'experiment.json'
        config_file.write_text(json.dumps(config))
        config = launcher.load_experiment(config_file)
        events = []

        @contextmanager
        def service(server, output, native, *, workspace):
            self.assertIsNone(server)
            self.assertEqual(native['model']['model_kwargs']['api_base'], 'https://example.test/v1')
            self.assertEqual(native['environment'], {'environment_class': 'local'})
            events.append(('connect', output.name))
            yield

        def solve(run, output, *, workspace):
            self.assertEqual(run['output'], output.name)
            self.assertEqual(run.get('workers', 1), 2 if output.name == 'first' else 1)
            (output / 'run').mkdir()
            (output / 'run/preds.json').write_text(json.dumps({'one': {'model_name_or_path': 'openai/alternate'}}))
            events.append(('solve', output.name))

        def grade(settings, output, *, workspace):
            self.assertEqual(settings['dataset_name'], 'evaluator-only.json')
            events.append(('grade', output.name))

        def report(settings, *, workspace):
            self.assertEqual(settings['model_name'], 'openai/alternate')
            self.assertEqual(settings['success_config'], str(config_file))
            events.append(('report', settings['output']))

        dependencies = launcher.ExperimentDependencies(
            model_service=service, solve=solve, grade=grade, report=report,
            index_provider=lambda *args, **kwargs: self.fail('unused index must not be initialized'),
        )
        with patch.object(launcher.subprocess, 'check_output') as external_command:
            launcher.run_pipeline(config, workspace=workspace,
                                  dependencies=dependencies, prepare_only=True, config_file=config_file)
            self.assertEqual(events, [])
            launcher.run_pipeline(config, workspace=workspace, dependencies=dependencies,
                                  resume=True, config_file=config_file)
            self.assertEqual(events, [
                ('connect', 'first'), ('solve', 'first'), ('grade', 'first'),
                ('connect', 'second'), ('solve', 'second'), ('grade', 'second'),
                ('report', 'metrics'),
            ])
            external_command.assert_not_called()
        rows = json.loads((workspace / 'first/tasks.json').read_text())
        self.assertEqual(set(rows[0]), {'instance_id', 'repo', 'base_commit', 'problem_statement'})

    def test_experiment_profile_cycles_fail_before_execution(self):
        config = self.path.parent / 'cycle.yml'
        config.write_text("extends: '#profile'\nprofile: {extends: '#profile'}\n")
        with self.assertRaisesRegex(ValueError, 'inheritance cycle'):
            launcher.load_experiment(config)

    def test_reproduction_reports_cover_only_their_runs(self):
        for name in ('main', 'smoke'):
            with self.subTest(name=name):
                config = launcher.load_experiment(launcher.ROOT / 'configs/reproduction' / f'{name}.json')
                runs = {run['output']: run['overrides']['model']['model_kwargs']['seed'] for run in config['runs']}
                success = config['report']['success']
                outputs = [output for method_runs in success['methods'].values() for output in method_runs]
                self.assertCountEqual(outputs, runs.keys())
                for method_runs in success['methods'].values():
                    self.assertEqual([runs[output] for output in method_runs], success['seeds'])

    def test_docker_preparation_keeps_flags_and_mounts_prebuilt_index(self):
        workspace = self.path.parent
        output = workspace / 'run'
        output.mkdir()
        index = workspace / 'prepared-index'
        index.mkdir()
        config = {
            'data': {'source': self.path.name},
            'overrides': {'environment': {'environment_class': 'docker', 'executable': 'podman',
                                          'run_args': ['--rm', '--network=none']}},
            'mounts': {'{index}': '/opt/index'},
            'index': {'directory': index.name},
        }
        with patch.object(launcher.subprocess, 'run') as docker:
            _, native = launcher.prepare(config, output, False, workspace=workspace)
        docker.assert_not_called()
        self.assertIn('--network=none', native['environment']['run_args'])
        self.assertIn(f'type=bind,src={index},target=/opt/index,readonly', native['environment']['run_args'])
