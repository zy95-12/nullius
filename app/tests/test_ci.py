"""CI selection cannot hide changed code, deleted files or a failed diff."""
import json
import io
from contextlib import redirect_stdout
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tests import ci, parallel


class Selection(unittest.TestCase):
    def test_docs_skip_application_checks_but_keep_contracts(self):
        checks = ci.select(['README.md', 'docs/field-guide.md', 'app/site/build.py'])
        self.assertTrue(checks['docs'])
        self.assertFalse(any(checks[name] for name in ('backend', 'routes', 'package', 'frontend')))

    def test_frontend_keeps_routes_package_and_cross_layer_contracts(self):
        checks = ci.select(['app/templates/base.html', 'app/static/style.css'])
        self.assertTrue(all(checks[name] for name in ('routes', 'package', 'frontend')))
        self.assertFalse(checks['backend'])

    def test_mixed_docs_and_frontend_take_union(self):
        checks = ci.select(['docs/builder.md', 'app/static/builder/command-builder.js'])
        self.assertTrue(all(checks[name] for name in ('docs', 'routes', 'package', 'frontend')))
        self.assertFalse(checks['backend'])

    def test_shared_site_assets_keep_site_validation(self):
        for path in ('app/static/fonts/a.woff2', 'app/static/fonts.css', 'app/static/brand/tokens.json'):
            with self.subTest(path=path):
                self.assertTrue(ci.select([path])['docs'])

    def test_application_dependencies_infrastructure_and_unknown_paths_run_all(self):
        for path in ('app/nullius/settings.py', 'app/web/core.py',
                     'app/nullius/catalogue/agents/new/agent.json', 'pyproject.toml',
                     'app/site/requirements.txt', 'app/requirements.txt',
                     'app/tests/ci.py', 'app/ui_tests/test_routes.py',
                     '.github/workflows/tests.yml', 'docs/examples/new-benchmark/driver.py',
                     'new-directory/file', 'docs-other/file.md'):
            with self.subTest(path=path):
                self.assertEqual(ci.select(['docs/README.md', path]), ci.FULL)
        self.assertEqual(ci.select([]), ci.FULL)

    def test_manual_schedule_and_bad_events_run_all(self):
        for event in ('workflow_dispatch', 'schedule', 'push'):
            self.assertEqual(ci.selection(event, '/missing'), ci.FULL)
        with tempfile.TemporaryDirectory() as folder:
            event = Path(folder) / 'event.json'
            for content in ('{', '{}', 'null', '{"pull_request": {"base": null}}'):
                event.write_text(content)
                self.assertEqual(ci.selection('pull_request', str(event)), ci.FULL)
            event.write_text(json.dumps({'pull_request': {'base': {'sha': '0' * 40}, 'head': {'sha': '1' * 40}}}))
            with patch.object(ci, 'changed_paths', side_effect=subprocess.CalledProcessError(128, 'git')):
                self.assertEqual(ci.selection('pull_request', str(event)), ci.FULL)

    def test_outputs_are_written_for_the_workflow(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / 'output'
            with patch.dict(os.environ, GITHUB_EVENT_NAME='schedule', GITHUB_OUTPUT=str(output)):
                self.assertEqual(ci.main([]), 0)
            self.assertIn('backend=true\n', output.read_text())
            self.assertIn('docs=true\n', output.read_text())

    def test_pr_event_uses_both_commit_shas(self):
        with tempfile.TemporaryDirectory() as folder:
            event = Path(folder) / 'event.json'
            event.write_text(json.dumps({'pull_request': {
                'base': {'sha': 'a' * 40}, 'head': {'sha': 'b' * 40}}}))
            with patch.object(ci, 'changed_paths', return_value=['docs/README.md']) as diff:
                checks = ci.selection('pull_request', str(event))
            diff.assert_called_once_with('a' * 40, 'b' * 40)
            self.assertTrue(checks['docs'])
            self.assertFalse(checks['backend'])


class GitChanges(unittest.TestCase):
    def test_complete_pr_diff_keeps_deleted_and_renamed_paths(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            def git(*args):
                return subprocess.run(['git', *args], cwd=root, check=True, capture_output=True, text=True).stdout.strip()
            git('init', '-b', 'base')
            git('config', 'user.name', 'Test')
            git('config', 'user.email', 'test@example.invalid')
            for path in ('app/nullius/old.py', 'app/nullius/deleted.py'):
                file = root / path
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text('original\n')
            git('add', '.')
            git('commit', '-m', 'base')
            git('checkout', '-b', 'pr')
            (root / 'docs').mkdir()
            git('mv', 'app/nullius/old.py', 'docs/moved file.md')
            git('rm', 'app/nullius/deleted.py')
            git('commit', '-m', 'rename and delete')
            (root / 'docs/last.md').write_text('last commit\n')
            git('add', '.')
            git('commit', '-m', 'docs')
            head = git('rev-parse', 'HEAD')
            git('checkout', 'base')
            (root / 'base-only').write_text('not part of PR\n')
            git('add', '.')
            git('commit', '-m', 'advance base')
            base = git('rev-parse', 'HEAD')
            paths = ci.changed_paths(base, head, root)
            self.assertEqual(set(paths), {'app/nullius/old.py', 'app/nullius/deleted.py',
                                         'docs/moved file.md', 'docs/last.md'})
            self.assertEqual(ci.select(paths), ci.FULL)


class Timings(unittest.TestCase):
    def test_slowest_ten_are_reported_and_failure_is_preserved(self):
        names = [f'tests.module_{i:02}' for i in range(12)]
        def result(name):
            index = names.index(name)
            return name, int(index == 10), 'Ran 2 tests\n', float(index)
        output = io.StringIO()
        with patch.object(parallel, 'run', side_effect=result), redirect_stdout(output):
            code = parallel.main([], selected=names)
        self.assertEqual(code, 1)
        timings = [line for line in output.getvalue().splitlines() if ' s  tests.module_' in line]
        self.assertEqual(len(timings), 10)
        self.assertEqual([line.split()[2] for line in timings], names[:1:-1])
        self.assertIn('[failed]', timings[1])
        self.assertIn('24 tests in 12 modules', output.getvalue())

    def test_success_and_empty_selection_keep_their_exit_status(self):
        for names in ([], ['tests.quick']):
            output = io.StringIO()
            with patch.object(parallel, 'run', return_value=('tests.quick', 0, 'Ran 1 test\n', 0.125)), redirect_stdout(output):
                self.assertEqual(parallel.main([], selected=names), 0)
            self.assertEqual('0.12 s  tests.quick' in output.getvalue(), bool(names))

    def test_a_module_that_failed_to_import_keeps_its_real_name(self):
        """Run the module itself, so the import error is reported instead of "No module named 'loader'"."""
        failed = unittest.loader._FailedTest('tests.broken_module', ImportError('missing dependency'))
        self.assertEqual(parallel.module_name(failed), 'tests.broken_module')
        self.assertEqual(parallel.module_name(self), type(self).__module__)


if __name__ == '__main__':
    unittest.main()
