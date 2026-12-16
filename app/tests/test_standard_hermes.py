"""Hermes startup confines its private libraries and cleans up its own gateway."""
import contextlib
import io
import os
from pathlib import Path
import runpy
import signal
import subprocess
import sys
import tempfile
from types import ModuleType
import unittest
from unittest.mock import Mock, patch


WRAPPER = Path(__file__).resolve().parents[1] / "nullius/catalogue/agents/hermes/run.py"
LIBRARY_KEYS = ("LD_LIBRARY_PATH", "FONTCONFIG_SYSROOT", "FONTCONFIG_PATH", "FONTCONFIG_FILE")


class Startup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name) / "hermes"
        self.home.mkdir(mode=0o775)
        self.config = self.home / "config.yaml"
        self.config.write_text("model: {}\n")
        self.gateway = ModuleType("hermes_cli.gateway")
        self.gateway.stop_profile_gateway = Mock(side_effect=lambda: print("gateway stopped"))
        self.gateway.find_gateway_pids = Mock(return_value=[])
        self.child = Mock()
        self.child.wait.return_value = 7
        self.child.poll.return_value = 7
        self.stdout = io.StringIO()
        self.stderr = io.StringIO()
        self.child_env = {}

    def launch(self, *, marker="/.dockerenv", machine="x86_64", distro="ubuntu", version="24.04",
               release_error=False, prefix="/private/libs"):
        env = {"HERMES_HOME": str(self.home), **{k: "existing-" + k for k in LIBRARY_KEYS}}
        if prefix:
            env["NULLIUS_HERMES_BROWSER_LIBS"] = prefix

        def start(argv):
            self.assertEqual(argv, ["hermes-acp", "argument with spaces"])
            self.child_env.update(os.environ)
            return self.child

        with (patch.dict(os.environ, env, clear=True),
              patch.dict(sys.modules, {"hermes_cli": ModuleType("hermes_cli"), "hermes_cli.gateway": self.gateway}),
              patch.object(sys, "argv", [str(WRAPPER), "hermes-acp", "argument with spaces"]),
              patch("platform.machine", return_value=machine),
              patch("platform.freedesktop_os_release", return_value={"ID": distro, "VERSION_ID": version},
                    side_effect=OSError() if release_error else None),
              patch("os.path.isfile", side_effect=lambda path: path == marker),
              patch("signal.signal"), patch("subprocess.Popen", side_effect=start),
              contextlib.redirect_stdout(self.stdout), contextlib.redirect_stderr(self.stderr)):
            runpy.run_path(str(WRAPPER), run_name="__main__")

    def test_only_matching_containers_receive_private_libraries(self):
        for marker in ("/.dockerenv", "/run/.containerenv"):
            with self.subTest(marker=marker), self.assertRaises(SystemExit) as stopped:
                self.launch(marker=marker)
            self.assertEqual(stopped.exception.code, 7)
            self.assertEqual({k: self.child_env[k] for k in LIBRARY_KEYS}, {
                "LD_LIBRARY_PATH": "/private/libs/usr/lib/x86_64-linux-gnu",
                "FONTCONFIG_SYSROOT": "/private/libs",
                "FONTCONFIG_PATH": "/private/libs/etc/fonts",
                "FONTCONFIG_FILE": "/private/libs/etc/fonts/fonts.conf",
            })

    def test_other_platforms_keep_their_library_environment(self):
        cases = ({"marker": None, "version": "26.04"}, {"marker": None}, {"version": "26.04"},
                 {"distro": "debian"}, {"machine": "aarch64"}, {"release_error": True}, {"prefix": None})
        for case in cases:
            with self.subTest(case=case), self.assertRaises(SystemExit):
                self.launch(**case)
            self.assertEqual({k: self.child_env[k] for k in LIBRARY_KEYS}, {k: "existing-" + k for k in LIBRARY_KEYS})

    def test_private_home_and_gateway_messages_leave_protocol_stdout_alone(self):
        with self.assertRaises(SystemExit) as stopped:
            self.launch()
        self.assertEqual(stopped.exception.code, 7)
        self.assertEqual(self.home.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.gateway.stop_profile_gateway.call_count, 2)
        self.assertEqual(self.gateway.find_gateway_pids.call_count, 2)
        self.assertEqual(self.stdout.getvalue(), "")
        self.assertEqual(self.stderr.getvalue(), "gateway stopped\ngateway stopped\n")

    def test_root_takes_a_home_written_as_another_user(self):
        real_stat = os.stat

        def owned_by(owner):
            def fake(path, *args, **kwargs):
                st = real_stat(path, *args, **kwargs)
                return os.stat_result((*st[:4], owner, *st[5:])) if str(path) == str(self.home) else st
            return fake

        for uid, owner in ((0, 1001), (0, 0), (1001, 1001)):
            with self.subTest(uid=uid, owner=owner), patch("os.getuid", return_value=uid), \
                 patch("os.stat", side_effect=owned_by(owner)), patch("os.lchown") as lchown, \
                 self.assertRaises(SystemExit):
                self.launch()
            want = [(str(self.home), 0, 0), (str(self.config), 0, 0)] if uid == 0 and owner != 0 else []
            self.assertEqual(sorted(c.args for c in lchown.call_args_list), sorted(want))

    def test_a_surviving_gateway_refuses_startup(self):
        self.gateway.find_gateway_pids.return_value = [123]
        with self.assertRaisesRegex(RuntimeError, "gateway still running"):
            self.launch()
        self.assertEqual(self.child_env, {})

    def test_termination_reaps_child_and_stops_gateway(self):
        self.child.poll.return_value = None
        self.child.wait.side_effect = [SystemExit(128 + signal.SIGTERM), subprocess.TimeoutExpired("hermes-acp", 2), 0]
        with self.assertRaises(SystemExit) as stopped:
            self.launch()
        self.assertEqual(stopped.exception.code, 128 + signal.SIGTERM)
        self.child.terminate.assert_called_once()
        self.child.kill.assert_called_once()
        self.assertEqual(self.gateway.stop_profile_gateway.call_count, 2)
