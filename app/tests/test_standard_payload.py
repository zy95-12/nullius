"""Installed standard snapshots: exact effective code, no configuration transport."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import venv
from pathlib import Path
from unittest.mock import patch

from nullius import execution, paths
from nullius.standard.requirements import install
from nullius.standard.runner import payload
from nullius.standard.contract import definitions, proofs
from tests import PATIENCE


class Snapshot(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="nullius-payload-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.package = self.tmp / "site-packages" / "nullius"
        self.catalogue = self.tmp / "profile" / "data" / "catalogue"
        self.cache = self.tmp / "cache"
        environment = patch.dict(os.environ, {"HOME": str(self.tmp / "home"), "NULLIUS_HOME": str(self.tmp / "profile"),
                                               "NULLIUS_CATALOGUE": str(self.catalogue), "SECRETS_DIR": str(self.tmp / "secrets")})
        environment.start(); self.addCleanup(environment.stop)
        self.write(self.package / "__init__.py", "# backend\n")
        self.write(self.package / "standard" / "cli.py", "print('offline runner')\n")

    @staticmethod
    def write(path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data) if isinstance(data, dict) else data)

    def build(self):
        return payload.build(str(self.cache), package=self.package)

    def bench(self, root, label="Bundled"):
        folder = root / "benchmarks" / "sample"
        self.write(folder / "standard.json", {"key": "sample", "label": label,
                                               "driver": {"command": ["python3", "{here}/driver.py"]}})
        self.write(folder / "driver.py", "print('sample')\n")
        return folder

    def test_a_broken_unrelated_draft_does_not_block_a_runner_snapshot(self):
        self.bench(self.package / "catalogue")
        self.write(self.package / "catalogue/agents/wip/agent.json", "{broken")
        _, here = self.build()
        self.assertTrue((Path(here) / "app/nullius/catalogue/benchmarks/sample/standard.json").is_file())
        self.assertFalse((Path(here) / "app/nullius/catalogue/agents/wip").exists())
        # nor does an entry naming a file its folder lacks: it travels without it, so its own run says so there as here
        self.write(self.catalogue / "agents/half/agent.json", {"key": "half", "start": {"command": ["python3", "{here}/run.py", "{here}/lib/x.py"]}})
        self.write(self.catalogue / "agents/half/lib", "a file where a folder is named\n")
        _, here = self.build()
        self.assertEqual(sorted(p.name for p in (Path(here) / "app/nullius/catalogue/agents/half").iterdir()), ["agent.json"])

    def test_gitless_package_is_content_addressed_and_importable_elsewhere(self):
        self.bench(self.package / "catalogue")
        with patch.object(subprocess, "run", side_effect=AssertionError("packing must not need Git")):
            key, here = self.build()
        self.assertRegex(key, r"^v1-[0-9a-f]{64}$")
        self.assertEqual(self.build(), (key, here))
        manifest = json.loads((Path(here) / "manifest.json").read_text())
        self.assertEqual(manifest["format"], 1)
        other = self.tmp / "elsewhere"; other.mkdir()
        ran = subprocess.run([sys.executable, "-m", "nullius.standard.cli"], cwd=other,
                             env=dict(os.environ, PYTHONPATH=str(Path(here) / "app")), capture_output=True, text=True)
        self.assertEqual(ran.returncode, 0, ran.stderr)
        self.assertEqual(ran.stdout, "offline runner\n")

    def test_driver_dataset_metadata_travels_and_changes_snapshot_identity(self):
        entry = self.bench(self.catalogue)
        self.write(entry / "data-source.json", {"revision": "pinned-fixture-revision"})
        self.write(entry / "driver.py", "import json\nfrom pathlib import Path\n"
                   "print(json.loads((Path(__file__).parent / 'data-source.json').read_text())['revision'])\n")
        key, here = self.build()
        driver = Path(here) / "app/nullius/catalogue/benchmarks/sample/driver.py"
        ran = subprocess.run([sys.executable, str(driver)], cwd=self.tmp, capture_output=True, text=True)
        self.assertEqual(ran.returncode, 0, ran.stderr)
        self.assertEqual(ran.stdout.strip(), "pinned-fixture-revision")
        self.write(entry / "data-source.json", {"revision": "next-fixture-revision"})
        self.assertNotEqual(self.build()[0], key)

    def test_separate_proofs_travel_for_each_catalogue_kind_and_kits(self):
        entries = [(self.bench(self.catalogue), "benchmark", "catalogue/benchmarks/sample")]
        for kind, group, filename in (("agent", "agents", "agent.json"),
                                      ("module", "modules", "capability.json")):
            entry = self.catalogue / group / "sample"
            self.write(entry / filename, {"key": "sample"})
            entries.append((entry, kind, f"catalogue/{group}/sample"))
        kit = self.package / "standard/kits/sample"
        self.write(kit / "standard.json", {"key": "sample"})
        entries.append((kit, "benchmark", "standard/kits/sample"))
        for entry, kind, _ in entries:
            self.write(entry / "proofs.json", {"schema": "nullius.proofs/v1", "kind": kind, "key": "sample",
                                                "versions": {"": {"proven": {}}}})
        key, here = self.build()
        for entry, _, relative in entries:
            copied = Path(here) / "app/nullius" / relative / "proofs.json"
            self.assertEqual(copied.read_bytes(), (entry / "proofs.json").read_bytes())
        changed = entries[0][0] / "proofs.json"
        evidence = json.loads(changed.read_text())
        evidence["versions"][""]["proven"] = {"main": {"units": {"passed": "1 id"}}}
        self.write(changed, evidence)
        self.assertNotEqual(self.build()[0], key)

    def test_a_benchmarks_own_agents_travel_though_its_command_never_names_them(self):
        """agents.json builds options.agent: without it the host refuses the benchmark ("no benchmark")."""
        entry = self.bench(self.catalogue)
        self.write(entry / "agents.json", {"agents": {"one": {"key": "one"}}})
        _, here = self.build()
        copied = Path(here) / "app/nullius/catalogue/benchmarks/sample/agents.json"
        self.assertEqual(copied.read_bytes(), (entry / "agents.json").read_bytes())

    def test_effective_user_entry_replaces_the_whole_bundled_folder(self):
        bundled = self.bench(self.package / "catalogue")
        self.write(bundled / "obsolete.py", "# never part of the override\n")
        self.write(bundled / "proofs.json", {"schema": "nullius.proofs/v1", "kind": "benchmark", "key": "sample",
                                             "versions": {"": {"proven": {"main": {"units": {"passed": "1 id"}}}}}})
        self.bench(self.catalogue, "User benchmark")
        _, here = self.build()
        entry = Path(here) / "app/nullius/catalogue/benchmarks/sample"
        self.assertEqual(json.loads((entry / "standard.json").read_text())["label"], "User benchmark")
        self.assertFalse((entry / "obsolete.py").exists())
        self.assertFalse((entry / "proofs.json").exists(), "an override cannot borrow bundled evidence")
        self.assertEqual((entry / "driver.py").read_text(), "print('sample')\n")

    def test_the_users_proofs_of_a_bundled_entry_travel_in_its_one_document(self):
        self.bench(self.package / "catalogue")
        mine = {"schema": "nullius.proofs/v1", "kind": "benchmark", "key": "sample",
                "versions": {"": {"proven": {"main": {"units": {"passed": "1 id"}}}}}}
        self.write(Path(paths.proofs_dir(), "benchmarks/sample/proofs.json"), mine)
        with patch.object(definitions, "CATALOGUE", str(self.package / "catalogue")):
            _, here = self.build()
        self.assertEqual(json.loads((Path(here) / "app/nullius/catalogue/benchmarks/sample/proofs.json").read_text()), mine)
        # proofs this machine refuses the entry for: the entry is not sent on the bundle's alone
        self.write(Path(paths.proofs_dir(), "benchmarks/sample/proofs.json"), dict(mine, key="other"))
        with patch.object(definitions, "CATALOGUE", str(self.package / "catalogue")):
            self.assertIsNone(definitions.get("benchmark", "sample"))
            _, here = self.build()
        self.assertFalse((Path(here) / "app/nullius/catalogue/benchmarks/sample").exists())

    def test_definition_code_template_and_permissions_all_change_the_address(self):
        entry = self.bench(self.catalogue)
        self.write(entry / "standard.json", {"driver": {"command": ["python3", "{here}/driver.py"]},
                                              "model": {"files": {"{home}/config.toml": "config.toml"}}})
        self.write(entry / "config.toml", 'model = "{model}"\n')
        keys = [self.build()[0]]
        self.write(entry / "driver.py", "print('changed')\n"); keys.append(self.build()[0])
        self.write(entry / "config.toml", '# template changed\nmodel = "{model}"\n'); keys.append(self.build()[0])
        (entry / "driver.py").chmod(0o755); keys.append(self.build()[0])
        self.write(self.package / "standard/cli.py", "print('new release')\n"); keys.append(self.build()[0])
        self.assertEqual(len(keys), len(set(keys)))
        _, here = self.build()
        self.assertEqual((Path(here) / "app/nullius/catalogue/benchmarks/sample/driver.py").stat().st_mode & 0o777, 0o755)

    def test_an_empty_user_override_does_not_resurrect_a_bundled_definition(self):
        self.bench(self.package / "catalogue")
        (self.catalogue / "benchmarks/sample").mkdir(parents=True)
        _, here = self.build()
        self.assertFalse((Path(here) / "app/nullius/catalogue/benchmarks/sample/standard.json").exists())

    def test_no_settings_credentials_env_caches_or_unrelated_files_travel(self):
        entry = self.bench(self.catalogue)
        excluded = [self.package.parent / ".env", self.package / ".env", self.package / "settings.json",
                    self.package / "credentials.json", self.package / "__pycache__/secret.py",
                    self.package / "_resources/secret.py", self.catalogue / "settings.json",
                    entry / "credentials.json", entry / "id_ed25519", entry / "unused.json",
                    entry / "unrelated.py", entry / ".env", entry / "password.key",
                    Path(paths.settings_file()), Path(paths.secrets_dir()) / "sample" / "key"]
        for file in excluded:
            self.write(file, "private-fixture-value-never-sent")
        _, here = self.build()
        files = [p for p in Path(here).rglob("*") if p.is_file()]
        self.assertEqual({p.relative_to(here).as_posix() for p in files},
                         {"manifest.json", "app/nullius/__init__.py", "app/nullius/standard/cli.py",
                          "app/nullius/catalogue/benchmarks/sample/standard.json", "app/nullius/catalogue/benchmarks/sample/driver.py"})
        self.assertFalse(any(b"private-fixture-value-never-sent" in p.read_bytes() for p in files))

    def test_declared_templates_images_and_locally_imported_helpers_travel(self):
        entry = self.bench(self.catalogue)
        self.write(entry / "standard.json", {"driver": {"command": ["python3", "{here}/driver.py"],
                                                        "install": {"wheels": [{"path": "dist/lib-1-py3-none-any.whl"}]}},
                  "versions": {"one": {"model": {"files": {"{home}/config": "templates/config.txt"}}}},
                  "environments": {"sandbox": {"dockerfile": "Dockerfile", "files": ["setup.sh"]}},
                  "mcp_servers": {"tools": {"command": ["python3", "{here}/tools.py"]}}})
        for name in ("templates/config.txt", "Dockerfile", "setup.sh", "tools.py", "dist/lib-1-py3-none-any.whl",
                     "serve.py", "pins.txt", "credentials.json"):
            self.write(entry / name, "# resource\n")
        # serve.py started by path and pins.txt read by path travel as an import does; a private name never
        self.write(entry / "driver.py", "from pathlib import Path\nfrom helpers import value\n"
                   "SERVE, PINS = Path(__file__).with_name('serve.py'), Path(__file__).parent / 'pins.txt'\n"
                   "KEY = Path(__file__).parent / 'credentials.json'\n")
        self.write(entry / "helpers/__init__.py", "from .value import value\n")
        self.write(entry / "helpers/value.py", "value = 42\n")
        self.write(entry / "helpers/unused.py", "# unrelated\n")
        _, here = self.build()
        copied = Path(here) / "app/nullius/catalogue/benchmarks/sample"
        for name in ("templates/config.txt", "Dockerfile", "setup.sh", "tools.py", "helpers/__init__.py", "helpers/value.py",
                     "dist/lib-1-py3-none-any.whl", "serve.py", "pins.txt"):
            self.assertTrue((copied / name).is_file(), name)
        self.assertFalse((copied / "helpers/unused.py").exists())
        self.assertFalse((copied / "credentials.json").exists())
        # a wheel not built yet stops no snapshot: its entry travels without it, and is refused where it is read
        (entry / "dist/lib-1-py3-none-any.whl").unlink()
        _, here = self.build()
        copied = Path(here) / "app/nullius/catalogue/benchmarks/sample"
        self.assertEqual(((copied / "dist").exists(), (copied / "tools.py").is_file()), (False, True))
        # nor does one no snapshot takes: a link, a folder of that name, a name that never travels
        wheel, outside = entry / "dist/lib-1-py3-none-any.whl", self.tmp / "outside.whl"
        self.write(outside, "# elsewhere\n")
        for put, clear in ((lambda: wheel.symlink_to(outside), wheel.unlink), (wheel.mkdir, wheel.rmdir)):
            put()
            self.assertFalse((Path(self.build()[1]) / "app/nullius/catalogue/benchmarks/sample/dist").exists())
            clear()
        document = json.loads((entry / "standard.json").read_text())
        document["driver"]["install"]["wheels"] = [{"path": "secrets/lib-1-py3-none-any.whl"}]
        self.write(entry / "standard.json", document)
        self.write(entry / "secrets/lib-1-py3-none-any.whl", "# resource\n")
        self.assertFalse((Path(self.build()[1]) / "app/nullius/catalogue/benchmarks/sample/secrets").exists())

    def test_local_dataset_survives_snapshot_and_its_bytes_change_the_content_id(self):
        entry = self.bench(self.catalogue)
        data = '{"question": "fixture"}\n'
        dataset = {"id": "local", "path": "data/tasks.jsonl",
                   "sha256": hashlib.sha256(data.encode()).hexdigest()}
        definition = json.loads((entry / "standard.json").read_text())
        definition["datasets"] = [dataset]
        self.write(entry / "standard.json", definition)
        self.write(entry / dataset["path"], data)
        self.write(entry / "data/unrelated.jsonl", "not a declared resource")
        identity, snapshot = self.build()
        copied = Path(snapshot) / "app/nullius/catalogue/benchmarks/sample"
        restored = json.loads((copied / "standard.json").read_text())
        restored["_here"] = str(copied)
        installed = install.dataset(restored, restored["datasets"][0], None)
        self.assertEqual(Path(installed).read_text(), data)
        self.assertFalse((copied / "data/unrelated.jsonl").exists())
        self.write(entry / dataset["path"], data + '{"question": "another"}\n')
        changed, _ = self.build()
        self.assertNotEqual(identity, changed)
        self.assertEqual(Path(installed).read_text(), data)  # Earlier snapshots stay immutable.

    def test_dataset_resources_follow_effective_versions_and_inherited_upstreams(self):
        entry = self.bench(self.catalogue)
        definition = {"schema": "nullius.benchmark/v1", "key": "sample", "default": "local",
                      "driver": {"command": ["python3", "{here}/driver.py"]},
                      "datasets": [{"id": "shared", "path": "shared.jsonl"}],
                      "versions": {"local": {},
                                   "other": {"datasets": [{"id": "other", "path": "other.jsonl"}]},
                                   "remote": {"upstream": {"repository": "https://example.org/repo"},
                                              "datasets": [{"id": "remote", "path": "missing.jsonl"}]}}}
        self.write(entry / "standard.json", definition)
        self.write(entry / "shared.jsonl", "shared\n")
        self.write(entry / "other.jsonl", "other\n")
        files = payload._entry(entry)
        self.assertTrue({"shared.jsonl", "other.jsonl"} <= files.keys())
        self.assertNotIn("missing.jsonl", files)
        # An empty version block retains the root's upstream repository.
        definition["upstream"] = {"repository": "https://example.org/repo"}
        self.write(entry / "standard.json", definition)
        self.assertEqual(set(payload._entry(entry)), {"standard.json", "driver.py"})
        # A dataset a run downloads, or its upstream holds, is no catalogue resource.
        for dataset, upstream in [({"id": "remote", "path": "missing.jsonl"},
                                   {"repository": "https://example.org/repo"}),
                                  ({"id": "download", "url": "https://example.org/tasks.jsonl"}, {})]:
            with self.subTest(dataset=dataset):
                self.write(entry / "standard.json", {"datasets": [dataset], "upstream": upstream})
                self.assertEqual(set(payload._entry(entry)), {"standard.json"})

    def test_dataset_paths_keep_resource_containment_checks(self):
        entry = self.bench(self.catalogue)
        for path in ("../outside", str(self.tmp / "outside"), ".env", "credentials.json",
                     "secrets/tasks.jsonl", "data\\tasks.jsonl", "key.pem"):
            with self.subTest(path=path):
                self.write(entry / "standard.json", {"datasets": [{"id": "local", "path": path}]})
                with self.assertRaisesRegex(ValueError, "not a runner resource"):
                    self.build()

    def test_dataset_file_and_parent_symlinks_are_refused(self):
        entry = self.bench(self.catalogue)
        outside = self.tmp / "outside"
        self.write(outside / "tasks.jsonl", "private-fixture-value-never-sent")
        (entry / "file.jsonl").symlink_to(outside / "tasks.jsonl")
        (entry / "linked").symlink_to(outside, target_is_directory=True)
        for path in ("file.jsonl", "linked/tasks.jsonl"):
            with self.subTest(path=path):
                self.write(entry / "standard.json", {"datasets": [{"id": "local", "path": path}]})
                with self.assertRaisesRegex(ValueError, "symlinks"):
                    self.build()

    def test_symlinks_and_secret_resources_are_refused_without_reading_targets(self):
        entry = self.bench(self.catalogue)
        sentinel = self.tmp / "outside"
        self.write(sentinel, "private-fixture-value-never-sent")
        (entry / "driver.py").unlink(); (entry / "driver.py").symlink_to(sentinel)
        with self.assertRaisesRegex(ValueError, "symlinks"):
            self.build()
        (entry / "driver.py").unlink(); self.write(entry / "driver.py", "# safe\n")
        suite, elsewhere = self.catalogue / "suites/mine", self.tmp / "suite"
        self.write(elsewhere / "suite.json", {"versions": {"1": {"tasks": "tasks.json"}}}); self.write(elsewhere / "tasks.json", {})
        for linked in ("folder", "suite.json", "tasks.json"):   # a suite's folder, document or task file
            with self.subTest(suite=linked):
                shutil.rmtree(suite, ignore_errors=True); suite.parent.mkdir(parents=True, exist_ok=True)
                if linked == "folder":
                    suite.symlink_to(elsewhere, target_is_directory=True)
                else:
                    shutil.copytree(elsewhere, suite); (suite / linked).unlink(); (suite / linked).symlink_to(elsewhere / linked)
                with self.assertRaisesRegex(ValueError, "symlinks"):
                    self.build()
                suite.unlink() if suite.is_symlink() else shutil.rmtree(suite)
        for resource in ("../outside", ".env", "credentials.json", "secrets/key", "key.pem"):
            with self.subTest(resource=resource):
                self.write(entry / "standard.json", {"driver": {"command": ["python3", "{here}/" + resource]}})
                with self.assertRaisesRegex(ValueError, "not a runner resource"):
                    self.build()

    def test_runs_default_to_the_user_profile_and_honor_the_existing_override(self):
        self.assertEqual(execution.runs_root({"NULLIUS_HOME": str(self.tmp / "custom")}), str(self.tmp / "custom/data/runs"))
        self.assertEqual(execution.runs_root({"RUNS_DIR": str(self.tmp / "explicit")}), str(self.tmp / "explicit"))

    def test_an_altered_or_contaminated_cached_snapshot_is_never_reused(self):
        _, here = self.build()
        self.write(Path(here) / "app/.env", "private-fixture-value-never-sent")
        with self.assertRaisesRegex(ValueError, "cache has changed"):
            self.build()
        (Path(here) / "app/.env").unlink()
        self.write(Path(here) / "app/nullius/standard/cli.py", "print('changed outside the build')\n")
        with self.assertRaisesRegex(ValueError, "cache has changed"):
            self.build()

    def test_a_snapshot_a_script_ran_from_is_reused_without_its_bytecode(self):
        folder = self.bench(self.package / "catalogue")
        self.write(folder / "driver.py", "import helper\n")
        self.write(folder / "helper.py", "print('sample')\n")
        key, here = self.build()
        driver = Path(here) / "app/nullius/catalogue/benchmarks/sample/driver.py"
        env = {k: v for k, v in os.environ.items() if k != "PYTHONDONTWRITEBYTECODE"}
        subprocess.run([sys.executable, str(driver)], env=env, check=True, capture_output=True)
        self.assertTrue((driver.parent / "__pycache__").is_dir())
        self.assertEqual(self.build(), (key, here))
        self.assertFalse((driver.parent / "__pycache__").exists())

    def test_real_runtime_snapshot_loads_user_definition_from_an_unrelated_directory(self):
        source = payload.PACKAGE / "catalogue/agents/goose"
        entry = self.catalogue / "agents/goose"
        shutil.copytree(source, entry)
        definition = definitions.read_document(str(entry / "agent.json"), "agent")
        definition["label"] = "User Goose"
        self.write(entry / "proofs.json", proofs.document(definition, "agent"))
        self.write(entry / "agent.json", proofs.strip(definition))
        expected = definitions.get("agent", "goose", root=str(self.catalogue))
        key, here = payload.build(str(self.cache))
        self.assertFalse((Path(here) / "app/.env").exists())
        other = self.tmp / "elsewhere"; other.mkdir()
        ran = subprocess.run([sys.executable, "-c", "import json; import nullius.standard.cli; from nullius.standard.contract import definitions; "
                             "d = definitions.get('agent', 'goose'); "
                             "print(json.dumps({k: d[k] for k in ('label', 'offers', 'proven')}))"],
                             cwd=other, env=dict(os.environ, PYTHONPATH=str(Path(here) / "app"),
                                                  NULLIUS_CATALOGUE=str(Path(here) / "app/nullius/catalogue")),
                             capture_output=True, text=True)
        self.assertEqual(ran.returncode, 0, ran.stderr)
        self.assertEqual(json.loads(ran.stdout), {k: expected[k] for k in ("label", "offers", "proven")})
        # a suite travels with its task files: its members, pins and tasks are the source's, and --member selects them
        from nullius.standard.runner import suites
        ids = ["gsm8k.test", "vitabench.ota-en"]
        expected = [(m["id"], m["version"], m["units"]) for m in suites.select(suites.find("coverage@2026-12"), ids)["members"]]
        env = dict(os.environ, PYTHONPATH=str(Path(here) / "app"), NULLIUS_CATALOGUE=str(Path(here) / "app/nullius/catalogue"))
        ran = subprocess.run([sys.executable, "-c", "import json, sys; from nullius.standard.runner import suites; "
                             "s = suites.select(suites.find('coverage@2026-12'), sys.argv[1:]); "
                             "print(json.dumps([(m['id'], m['version'], m['units']) for m in s['members']]))", *ids],
                             cwd=other, env=env, capture_output=True, text=True)
        self.assertEqual(ran.returncode, 0, ran.stderr)
        self.assertEqual([tuple(m) for m in json.loads(ran.stdout)], expected)
        ran = subprocess.run([sys.executable, "-m", "nullius.standard.cli", "run", "coverage@2026-12", "nop", "--member", "nope.x"],
                             cwd=other, env=env, capture_output=True, text=True)
        self.assertEqual((ran.returncode, ran.stdout.strip()), (2, "refused: Unknown suite members: nope.x"), ran.stderr)

    def test_proof_metadata_saves_to_the_selected_catalogue_without_mutating_the_snapshot(self):
        source = payload.PACKAGE / "catalogue/agents/goose"
        local = self.catalogue / "agents/goose"
        shutil.copytree(source, local)
        definition = json.loads((local / "agent.json").read_text())
        definition["label"] = "Selected Goose"
        self.write(local / "agent.json", definition)
        key, here = payload.build(str(self.cache))
        frozen = Path(here) / "app/nullius/catalogue"
        snapshot_before = {p.relative_to(here): p.read_bytes() for p in Path(here).rglob("*") if p.is_file()}
        remote = self.tmp / "remote-run/catalogue"
        shutil.copytree(frozen, remote)
        ambient = self.tmp / "host-profile/data/catalogue/agents/goose"
        shutil.copytree(source, ambient)
        untouched = (ambient / "agent.json").read_bytes()
        other = self.tmp / "elsewhere"; other.mkdir()
        for selected in (self.catalogue, remote):
            with self.subTest(selected=selected):
                authored = selected / "agents/goose/agent.json"
                before = authored.read_bytes()
                ran = subprocess.run([sys.executable, "-c",
                    "from nullius.standard.contract import definitions; "
                    "d = definitions.get('agent', 'goose'); "
                    "assert d['label'] == 'Selected Goose'; "
                    "d.setdefault('proven', {})['fixture-proof'] = {'job': 'fixture-evidence'}; "
                    "definitions.save(d); print(d['_here'])"],
                    cwd=other, env=dict(os.environ, PYTHONPATH=str(Path(here) / "app"),
                                       PYTHONDONTWRITEBYTECODE="1", NULLIUS_HOME=str(self.tmp / "host-profile"),
                                       NULLIUS_CATALOGUE=str(selected)), capture_output=True, text=True)
                self.assertEqual(ran.returncode, 0, ran.stderr)
                self.assertEqual(ran.stdout.strip(), str(selected / "agents/goose"))
                saved = json.loads((selected / "agents/goose/proofs.json").read_text())
                version = definitions.resolve(definition)["_version"]
                self.assertEqual(saved["versions"][version]["proven"]["fixture-proof"], {"job": "fixture-evidence"})
                self.assertEqual(authored.read_bytes(), before)
        self.assertEqual((ambient / "agent.json").read_bytes(), untouched)
        self.assertEqual({p.relative_to(here): p.read_bytes() for p in Path(here).rglob("*") if p.is_file()}, snapshot_before)

    def test_installed_local_execution_has_one_backend_provider_and_keeps_helpers_and_proof_writes(self):
        """A real venv site-packages copy plus a real execution snapshot.

        Only the fixture CLI is replaced: it inspects the running interpreter
        and saves synthetic proof metadata instead of running a benchmark.
        Execution, recipe dispatch, payload building and definitions.save are
        the installed implementations, exercised through actual subprocesses.
        """
        environment = self.tmp / "venv"
        venv.EnvBuilder(with_pip=False).create(environment)
        python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        env = {"PATH": os.environ.get("PATH", os.defpath), "HOME": str(self.tmp / "home"),
               "NULLIUS_HOME": str(self.tmp / "profile"), "NULLIUS_CATALOGUE": str(self.catalogue),
               "PYTHONDONTWRITEBYTECODE": "1", "NULLIUS_PROBE": str(self.tmp / "probe.json")}
        site = subprocess.run([str(python), "-I", "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"],
                              env=env, capture_output=True, text=True, check=True).stdout.strip()
        installed = Path(site) / "nullius"
        shutil.copytree(payload.PACKAGE, installed, ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(installed / "catalogue/agents/goose", self.catalogue / "agents/goose")
        self.write(installed / "standard/cli.py", '''import json, os, pathlib, sys
import nullius
from nullius.standard.contract import definitions
providers = sorted({str((pathlib.Path(p or os.getcwd()) / "nullius").resolve()) for p in sys.path
                    if (pathlib.Path(p or os.getcwd()) / "nullius").is_dir()})
definition = definitions.get("agent", "goose")
if "--no-proof" not in sys.argv:
    definition.setdefault("proven", {})["fixture-proof"] = {"job": "fixture-evidence"}
    definitions.save(definition)
helper = pathlib.Path(os.environ["NULLIUS_STANDARD"]) / "app/nullius/standard/cli.py"
pathlib.Path(os.environ["NULLIUS_PROBE"]).write_text(json.dumps({
    "providers": providers, "backend": str(pathlib.Path(nullius.__file__).parent),
    "helper": str(helper), "helper_exists": helper.is_file(),
    "isolated": sys.flags.isolated, "no_site": sys.flags.no_site,
    "no_bytecode": sys.dont_write_bytecode,
    "catalogue_entry": definition["_here"], "args": sys.argv[1:]}))
''')
        cwd = self.tmp / "outside-checkout"; cwd.mkdir()
        driver = f"PATIENCE = {PATIENCE}\n" + '''import hashlib, json, pathlib, sys
import nullius
from nullius import execution, paths
from nullius.standard.pages import recipe
execution.SYNC_EVERY = 0.02
def make_plan(index):
    # Repeat without changing any input, then verify proof persistence too.
    command = "nullius standard probe --from-run" + (" --no-proof" if index < 2 else "")
    return execution.Plan(name="provider-probe-" + str(index), runner="standard", keyless=True,
                          script=recipe._script(command))
_, root = execution.Execution(make_plan(0))._app_here()
snapshot = pathlib.Path(root)
def inventory():
    return {p.relative_to(snapshot).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else "directory"
            for p in snapshot.rglob("*")}
before = inventory()
for index in range(3):
    execution_ = execution.Execution(make_plan(index)).start()
    execution_.thread.join(PATIENCE)
    assert not execution_.thread.is_alive(), "fixture did not finish"
    assert execution_.state == "done", execution_.lines
    assert execution_.app_on_target == str(snapshot), "a later launch must reuse the same snapshot"
    assert inventory() == before, "execution changed the snapshot inventory or content"
    assert not list(snapshot.rglob("*.pyc")), "bytecode contaminated the snapshot"
    assert not list(snapshot.rglob("__pycache__")), "bytecode directory contaminated the snapshot"
providers = sorted({str((pathlib.Path(p or '.').resolve() / 'nullius')) for p in sys.path
                    if (pathlib.Path(p or '.') / 'nullius').is_dir()})
print(json.dumps({"providers": providers, "backend": nullius.__file__,
                  "snapshot": execution_.app_on_target, "successful_launches": 3}))
'''
        ran = subprocess.run([str(python), "-I", "-B", "-c", driver], cwd=cwd, env=env,
                             capture_output=True, text=True, timeout=4 * PATIENCE)   # three runs, and the venv's start
        self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)
        parent = json.loads(ran.stdout)
        self.assertEqual(parent["providers"], [str(installed)])
        self.assertEqual(parent["successful_launches"], 3)
        probe = json.loads((self.tmp / "probe.json").read_text())
        snapshot = Path(parent["snapshot"])
        # The same installed interpreter with only PYTHONPATH really does see both providers; a successful import alone
        # would therefore miss the regression this test guards.
        old = subprocess.run([str(python), "-c",
            "import json, pathlib, sys; print(json.dumps(sorted({"
            "str((pathlib.Path(p or '.').resolve() / 'nullius')) for p in sys.path "
            "if (pathlib.Path(p or '.') / 'nullius').is_dir()})))"],
            cwd=cwd, env=dict(env, PYTHONPATH=str(snapshot / "app")), capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(old.stdout), sorted([str(installed), str(snapshot / "app/nullius")]))
        self.assertEqual(probe["providers"], [str(snapshot / "app/nullius")])
        self.assertEqual(probe["backend"], str(snapshot / "app/nullius"))
        self.assertEqual((probe["isolated"], probe["no_site"]), (1, 1))
        self.assertTrue(probe["no_bytecode"])
        self.assertTrue(probe["helper_exists"])
        self.assertEqual(probe["catalogue_entry"], str(self.catalogue / "agents/goose"))
        self.assertEqual(probe["args"], ["probe", "--from-run"])
        saved = json.loads((self.catalogue / "agents/goose/proofs.json").read_text())
        authored = self.catalogue / "agents/goose/agent.json"
        version = definitions.resolve(json.loads(authored.read_text()))["_version"]
        self.assertEqual(saved["versions"][version]["proven"]["fixture-proof"], {"job": "fixture-evidence"})
        self.assertEqual(authored.read_bytes(), (installed / "catalogue/agents/goose/agent.json").read_bytes())
        for root in (installed, snapshot / "app/nullius"):
            untouched = definitions.read_document(str(root / "catalogue/agents/goose/agent.json"), "agent")
            self.assertNotIn("fixture-proof", definitions.resolve(untouched).get("proven", {}))


if __name__ == "__main__":
    unittest.main()
