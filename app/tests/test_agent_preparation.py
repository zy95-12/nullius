"""Preparation fails closed, including failures while opening or recording the proxy."""
import os
import tempfile
import unittest
from unittest import mock

from nullius.standard.backends import container
from nullius.standard.contract import definitions
from nullius.standard.runner import run
from nullius.standard.proofs import conform
from tests.test_standard_check_safety import FakeBox


class Preparation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.r = run.Run.__new__(run.Run)
        self.r.other = {'_here': self.tmp.name}
        self.r.inst = '/agent-install'
        self.r.turn_seconds = 60
        self.step = {'run': ['{install}/python', '{here}/setup.py'], 'network': True}

    def test_agent_command_and_evidence_are_separate(self):
        box = FakeBox()
        self.r.prepare(self.step, box, self.tmp.name, agent=True)
        self.assertIn(('run', '/agent-install/python', {'HTTPS_PROXY': 'http://egress:3128'}), box.did)
        self.assertTrue(os.path.isfile(os.path.join(self.tmp.name, 'agent', 'prepare.txt')))
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, 'setup')))
        self.assertTrue(os.path.isfile(os.path.join(self.tmp.name, 'agent', 'prepare-egress.log')))
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, 'agent', 'egress.log')))
        self.assertEqual(box.did[-2:], ['offline', 'settle'])

    def test_preparation_preserves_the_tasks_python_before_image_python(self):
        box = FakeBox()
        box.path, box.env = "/usr/bin", {"PATH": "/opt/conda/envs/testbed/bin"}
        self.r.prepare(self.step, box, self.tmp.name, agent=True)
        command = next(x for x in box.did if isinstance(x, tuple))
        self.assertEqual(command[2]["PATH"], "/opt/conda/envs/testbed/bin:/usr/bin")

    def test_partial_proxy_start_is_closed(self):
        box = FakeBox()
        with mock.patch.object(box, 'online', side_effect=container.Unavailable('partial start')):
            with self.assertRaises(run._Ended):
                self.r.prepare(self.step, box, self.tmp.name, agent=True)
        self.assertEqual(box.did, ['offline', 'settle'])

    def test_log_failure_still_closes_proxy_and_stops_processes(self):
        box = FakeBox()
        with mock.patch.object(box, 'egress_said', side_effect=OSError('disk full')):
            with self.assertRaises(run._Ended) as failure:
                self.r.prepare(self.step, box, self.tmp.name, agent=True)
        self.assertEqual(failure.exception.kind, 'EnvironmentSetupError')
        self.assertEqual(box.did[-2:], ['offline', 'settle'])

    def test_definition_rejects_prompt_and_invalid_network(self):
        a = definitions.get('agent', 'swe-agent')
        a['prepare'] = {'run': ['echo', '{prompt}'], 'network': 'yes'}
        bad = definitions.problems(a, 'agent')
        self.assertTrue(any('prepare.network' in x for x in bad), bad)
        self.assertTrue(any('prepare.run' in x for x in bad), bad)

    def test_fixture_requires_digest_and_explicit_workspace_port(self):
        a = definitions.get('agent', 'swe-agent')
        for image, ports in [('python:3.12', ['agent.workspace/v1']), ('x@sha256:' + 'a'*64, None)]:
            with self.assertRaises(run.Refused):
                conform.check(a, model='unused', provider='unused', backend='container',
                              fixture_image=image, which=ports, write=False)


class WorkspaceFixture(unittest.TestCase):
    def test_fixture_uses_original_test_and_oracle(self):
        import runpy
        from pathlib import Path
        driver = Path(__file__).parents[1] / 'nullius/standard/kits/agent-workspace-v1/driver.py'
        image = 'fixture@sha256:' + 'a' * 64
        with mock.patch('nullius.standard.protocols.jsonl.serve'), mock.patch('sys.argv', [str(driver), '--fixture-image', image]):
            kit = runpy.run_path(str(driver))
            with tempfile.TemporaryDirectory() as folder:
                setup = kit['setup']('fix', folder)
                self.assertEqual(setup['verify']['write']['/workspace/test_calc.py'], kit['TEST'])
                self.assertEqual(setup['image'], {'pull': image})
                solution = kit['oracle']('fix', folder)
                self.assertEqual(solution['solve']['write']['/workspace/calc.py'], kit['CALC'].replace('a - b', 'a + b'))
                for verified, expected in [({'exit': 0, 'output': 'OK'}, 1), ({'exit': 1, 'output': 'OK'}, 0), ({'exit': 0, 'output': ''}, 0)]:
                    self.assertEqual(kit['score']('fix', folder, [], '', verified)['reward'], expected)


class FixtureProvenance(unittest.TestCase):
    def test_nonroot_image_is_refused_before_running(self):
        image = 'fixture@sha256:' + 'a' * 64
        with mock.patch.object(container, 'own_image', return_value=image), \
             mock.patch.object(container, 'image_config', return_value={'user': '1000'}), \
             mock.patch.object(run, 'run') as ran:
            with self.assertRaisesRegex(run.Refused, 'root'):
                conform.check(definitions.get('agent', 'swe-agent'), model='unused', provider='unused',
                              which=['agent.workspace/v1'], backend='container', fixture_image=image)
            ran.assert_not_called()

    def test_fixture_and_caps_are_recorded_without_mutating_default_kit(self):
        from types import SimpleNamespace
        image = 'fixture@sha256:' + 'a' * 64
        job = SimpleNamespace(trials=[SimpleNamespace(task_name='kit/write', reward=1.),
                                     SimpleNamespace(task_name='kit/fix', reward=1.)])
        with mock.patch.object(container, 'own_image', return_value=image), \
             mock.patch.object(container, 'image_config', return_value={'user': ''}), \
             mock.patch.object(run, 'provider_endpoint'), \
             mock.patch.object(run, 'run', return_value='/tmp/proof') as ran, \
             mock.patch.object(conform.parse, 'parse_job', return_value=job):
            got = conform.check(definitions.get('agent', 'swe-agent'), model='unused', provider='unused',
                                which=['agent.workspace/v1'], backend='container', fixture_image=image,
                                max_usd_per_unit=.25, max_calls=8, write=False, say=lambda _: None)
        self.assertEqual(got['agent.workspace/v1']['fixture'], {'image': image, 'user': '0', 'kit': 'agent-workspace-v1'})
        self.assertEqual(ran.call_args.kwargs['max_calls'], 8)
        self.assertEqual(ran.call_args.kwargs['max_usd_per_unit'], .25)
        self.assertNotIn('environments', definitions.kit('agent.workspace/v1'))


from tests import docker_tier


@unittest.skipIf(docker_tier.why_not(), docker_tier.why_not() or '')
class PreparationInDocker(unittest.TestCase):
    def test_agent_preparation_closes_access_on_success_and_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            r = run.Run.__new__(run.Run)
            r.other, r.inst, r.turn_seconds = {'_here': folder}, folder, 60
            box = container.Box('nullius-agent-preparation-test', 'one', container.base_tag(), workdir='/').start()
            try:
                for command in (['sh', '-c', 'getent hosts egress && touch /tmp/prepared'], ['sh', '-c', 'exit 7']):
                    step = {'run': command, 'network': True}
                    if command[-1] == 'exit 7':
                        with self.assertRaises(run._Ended):
                            r.prepare(step, box, folder, agent=True)
                    else:
                        r.prepare(step, box, folder, agent=True)
                    self.assertIsNone(box.egress)
                    self.assertNotEqual(box.run(['getent', 'hosts', 'egress'], 30)['exit'], 0)
                    self.assertEqual(box.settle(), [])
                self.assertEqual(box.run(['test', '-f', '/tmp/prepared'], 30)['exit'], 0)
            finally:
                box.stop()


class SweAgentToolCompatibility(unittest.TestCase):
    def test_task_python_is_checked_without_loading_agent_or_changing_path(self):
        import runpy
        from pathlib import Path
        from types import SimpleNamespace
        wrapper = Path(__file__).parents[1] / 'nullius/catalogue/agents/swe-agent/run.py'
        check = runpy.run_path(str(wrapper))['check_tool_python']
        with mock.patch.dict(os.environ, {'PATH': '/task/bin:/usr/bin'}):
            for version in ('[3, 5, 6]', '[3, 7, 17]'):
                with self.subTest(version=version), mock.patch('subprocess.run', return_value=SimpleNamespace(stdout=version)) as called:
                    with self.assertRaisesRegex(RuntimeError, "tree-sitter==0.21.3"):
                        check()
                    self.assertEqual(called.call_args.args[0][0], 'python')
                    self.assertNotIn('env', called.call_args.kwargs)
                    self.assertEqual(os.environ['PATH'], '/task/bin:/usr/bin')
            for version in ('[3, 8, 0]', '[3, 12, 15]'):
                with self.subTest(version=version), mock.patch('subprocess.run', return_value=SimpleNamespace(stdout=version)):
                    check()


class SweAgentToolStaging(unittest.TestCase):
    def setUp(self):
        import runpy
        from pathlib import Path
        wrapper = Path(__file__).parents[1] / 'nullius/catalogue/agents/swe-agent/run.py'
        self.stage = runpy.run_path(str(wrapper))['tool_staging']

    def test_cleanup_allows_fresh_uploads_and_keeps_installed_dependencies(self):
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / 'tools'
            dependency = Path(folder) / 'site-packages' / 'installed'
            for _ in range(2):
                with self.stage(root):
                    (root / 'registry').mkdir(parents=True)
                    (root / 'registry' / 'tool').write_text('upstream')
                    dependency.parent.mkdir(exist_ok=True)
                    dependency.write_text('installed')
                self.assertFalse(root.exists())
                self.assertEqual(dependency.read_text(), 'installed')

    def test_partial_upload_is_cleaned_on_failure(self):
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / 'tools'
            with self.assertRaisesRegex(RuntimeError, 'install failed'):
                with self.stage(root):
                    root.mkdir()
                    raise RuntimeError('install failed')
            self.assertFalse(root.exists())

    def test_preexisting_directory_or_symlink_is_preserved(self):
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            existing = Path(folder) / 'existing'
            existing.mkdir()
            marker = existing / 'keep'
            marker.write_text('benchmark data')
            link = Path(folder) / 'tools'
            link.symlink_to(existing, target_is_directory=True)
            for root in (existing, link):
                with self.assertRaisesRegex(RuntimeError, 'unused'):
                    with self.stage(root):
                        self.fail('preexisting uploads accepted')
                self.assertEqual(marker.read_text(), 'benchmark data')
            self.assertTrue(link.is_symlink())


class SweAgentAnswer(unittest.TestCase):
    # SWE-agent 1.1.0 as the wrapper meets it, with no model: its banner and log
    # on stdout, its agent's submission saved by RunSingle as `<id>/<id>.pred`.
    STAND_IN = {
        'yaml.py': 'from json import loads as safe_load\n',
        'config/default.yaml': '{"agent": {"tools": {}}}',
        'sweagent/__init__.py': 'import pathlib\nREPO_ROOT = pathlib.Path(__file__).parents[1]\n'
                                'print("INFO This is SWE-agent version 1.1.0")\n',
        'sweagent/environment/swe_env.py': 'EnvironmentConfig = SWEEnv = None\n',
        'sweagent/tools/tools.py': 'ToolConfig = ToolHandler = None\n',
        'sweagent/run/run_single.py': '''import json, os, pathlib, types
class RunSingleConfig:
    model_validate = staticmethod(lambda config: config)
class RunSingle:
    @classmethod
    def from_config(cls, config):
        self = cls()
        self.output_dir, self.problem_statement = pathlib.Path(config["output_dir"]), types.SimpleNamespace(id="a1b2c3")
        return self
    def run(self):
        print("INFO Found submission: " + os.environ["SUBMISSION"])
        os.write(1, b"what it starts\\n")
        (self.output_dir / "a1b2c3").mkdir(parents=True)
        (self.output_dir / "a1b2c3" / "a1b2c3.pred").write_text(json.dumps({"model_patch": json.loads(os.environ["SUBMISSION"])}))
''',
    }

    def test_stdout_is_only_the_submission_and_the_log_goes_to_stderr(self):
        import json
        import subprocess
        import sys
        from pathlib import Path
        wrapper = Path(__file__).parents[1] / 'nullius/catalogue/agents/swe-agent/run.py'
        for submission, answer in (('diff --git a/f b/f\n+fixed\n', 'diff --git a/f b/f\n+fixed\n'), (None, '')):
            with self.subTest(submission=submission), tempfile.TemporaryDirectory() as folder:
                stand_in = Path(folder) / 'stand-in'
                for name, text in self.STAND_IN.items():
                    (stand_in / name).parent.mkdir(parents=True, exist_ok=True)
                    (stand_in / name).write_text(text)
                (Path(folder) / 'python').symlink_to(sys.executable)      # the task's interpreter, checked first
                env = {'PATH': folder, 'NULLIUS_TASK_PATH': folder, 'PYTHONPATH': str(stand_in), 'HOME': folder,
                       'NULLIUS_SWE_MODEL': 'openai/none', 'NULLIUS_SWE_BASE': 'http://127.0.0.1:9/v1',
                       'NULLIUS_SWE_KEY': 'none', 'SUBMISSION': json.dumps(submission)}
                p = subprocess.run([sys.executable, str(wrapper), 'run', 'Fix the bug'], cwd=folder, env=env,
                                   stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertEqual(p.stdout, answer)
                for line in ('This is SWE-agent version', 'Found submission', 'what it starts'):
                    self.assertIn(line, p.stderr)


class AgentImagePreparation(unittest.TestCase):
    def test_upstream_recipe_is_built_and_recorded_without_model_credentials(self):
        from pathlib import Path
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as folder:
            r = run.Run.__new__(run.Run)
            r.other = {"key": "example", "_here": "/definition",
                       "prepare_image": ["{install}/python", "{here}/image.py", "{image}"]}
            r.inst, r._stopped = "/install", None
            recipe = "FROM task@sha256:" + "a" * 64 + "\n"
            def build(agent, spec, root, log):
                self.assertEqual(Path(root, "image", "Dockerfile").read_text(), recipe)
                self.assertEqual(Path(log, "Dockerfile").read_text(), recipe)
                return "prepared"
            with mock.patch.object(run, "run_group", return_value=SimpleNamespace(
                    returncode=0, stdout=recipe, stderr="")) as emit, \
                    mock.patch.object(container, "own_image", side_effect=build), \
                    mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "must-not-reach-hook"}):
                self.assertEqual(r.prepare_agent_image("task", {"env": {"CONFIG": "upstream"}}, folder), "prepared")
                self.assertEqual(emit.call_args.args[0], ["/install/python", "/definition/image.py", "task"])
                self.assertEqual(emit.call_args.kwargs["env"], {"PATH": os.defpath, "CONFIG": "upstream"})
            with mock.patch.object(run, "run_group", return_value=SimpleNamespace(
                    returncode=0, stdout="", stderr="")), mock.patch.object(container, "own_image") as build:
                self.assertEqual(r.prepare_agent_image("task", {}, folder), "task")
                build.assert_not_called()
            with mock.patch.object(run, "run_group", return_value=SimpleNamespace(
                    returncode=1, stdout=recipe, stderr="failed")), mock.patch.object(container, "own_image") as build:
                with self.assertRaisesRegex(container.Unavailable, "exited 1"):
                    r.prepare_agent_image("task", {}, folder)
                build.assert_not_called()


class MiniBenchmarkConfig(unittest.TestCase):
    def test_benchmark_config_and_effort_reach_cli_without_overriding_limits(self):
        import runpy
        from pathlib import Path
        from types import SimpleNamespace
        wrapper = Path(__file__).parents[1] / 'nullius/catalogue/agents/mini-swe-agent/run.py'
        for config in ("swebench.yaml", "/benchmark/mini_toolcall.yaml"):
            for effort in ("default", "high"):
                with self.subTest(config=config, effort=effort), tempfile.TemporaryDirectory() as folder, \
                        mock.patch.dict(os.environ, {"MSWEA_MINI_CONFIG_PATH": config, "MSWEA_MODEL_NAME": "openai/test",
                                                    "NULLIUS_REASONING_EFFORT": effort}), \
                        mock.patch('sys.argv', [str(wrapper), "Fix the bug"]), \
                        mock.patch('tempfile.mkdtemp', return_value=folder), \
                        mock.patch('subprocess.run', return_value=SimpleNamespace(returncode=0)) as called:
                    with self.assertRaises(SystemExit):
                        runpy.run_path(str(wrapper))
                    argv = called.call_args.args[0]
                    self.assertEqual(argv[argv.index('-c') + 1], config)
                    self.assertEqual(argv[argv.index('--model') + 1], 'openai/test')
                    self.assertEqual(argv[argv.index('--environment-class') + 1], 'local')
                    self.assertNotIn('--cost-limit', argv)
                    self.assertEqual('model.model_kwargs.reasoning_effort=high' in argv, effort == 'high')
