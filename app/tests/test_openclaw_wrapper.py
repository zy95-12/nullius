"""Check protocol transparency and fail-closed native MCP configuration."""
import importlib.util
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from tests import APP

spec = importlib.util.spec_from_file_location(
    "nullius_openclaw_agent", Path(APP, "nullius", "catalogue", "agents", "openclaw", "run.py"))
wrapper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wrapper)


class WrapperTests(unittest.TestCase):
    def request(self, servers):
        return {"jsonrpc": "2.0", "id": 2, "method": "session/new",
                "params": {"cwd": "/work/with spaces", "mcpServers": servers}}

    def test_native_registry_before_session_and_other_messages_unchanged(self):
        server = {"name": "kit", "command": "/some path/python", "args": ["server.py", "x y"],
                  "env": [{"name": "FIXTURE_SOCKET", "value": "/tmp/a socket"}]}
        initial = b'{"id":1,"method":"initialize","params":{}}\n'
        prompt = b'{"id":3,"method":"session/prompt","params":{"prompt":[{"type":"text","text":"unchanged"}]}}\n'
        target = io.BytesIO()
        def configure(*args, **kwargs):
            self.assertEqual(target.getvalue(), initial)
            self.assertEqual(args[0][-5:], ["config", "patch", "--stdin", "--replace-path", "mcp.servers"])
            self.assertEqual(json.loads(kwargs["input"]), {"mcp": {"servers": {"kit": {
                "command": server["command"], "args": server["args"],
                "env": {"FIXTURE_SOCKET": "/tmp/a socket"}, "cwd": "/work/with spaces"}}}})
            self.assertEqual(kwargs["timeout"], 120)
            return SimpleNamespace(returncode=0)
        with patch.object(wrapper.subprocess, "run", side_effect=configure) as call:
            wrapper.forward_requests(io.BytesIO(initial + json.dumps(self.request([server])).encode() + b'\n' + prompt),
                                     target, ["node", "openclaw.mjs"], {})
        self.assertEqual(call.call_count, 1)
        lines = target.getvalue().splitlines(keepends=True)
        self.assertEqual(lines[0], initial)
        self.assertEqual(lines[2], prompt)
        self.assertEqual(json.loads(lines[1])["params"], {"cwd": "/work/with spaces", "mcpServers": []})

    def test_after_initialize_everything_waits_for_the_gateway_to_be_ready(self):
        initial = b'{"id":1,"method":"initialize","params":{}}\n'
        target, seen = io.BytesIO(), []
        ready = Mock(side_effect=lambda: seen.append(target.getvalue()))
        wrapper.forward_requests(io.BytesIO(initial + json.dumps(self.request([])).encode() + b'\n'),
                                 target, ["node"], {}, ready=ready)
        ready.assert_called_once_with()
        self.assertEqual(seen, [initial])           # initialize before the wait, session/new after it
        self.assertEqual(len(target.getvalue().splitlines()), 2)

    def test_ready_is_the_gateways_readyz(self):
        gateway = Mock()
        gateway.poll.return_value = None
        with patch.object(wrapper.urllib.request, "urlopen", side_effect=[
                OSError("refused"), io.BytesIO(b'{"ready": false}'), io.BytesIO(b'{"ready": true}')]) as asked, \
                patch.object(wrapper.time, "sleep"):
            wrapper.wait_ready(2345, gateway, 150)
        self.assertEqual(asked.call_count, 3)
        self.assertEqual(asked.call_args.args[0], "http://127.0.0.1:2345/readyz")
        with patch.object(wrapper.urllib.request, "urlopen", side_effect=OSError("refused")), \
                patch.object(wrapper.time, "monotonic", side_effect=[0, 151]), patch.object(wrapper.time, "sleep"):
            with self.assertRaisesRegex(RuntimeError, "not ready within 150 seconds"):
                wrapper.wait_ready(2345, gateway, 150)
        gateway.poll.return_value = 1
        with self.assertRaisesRegex(RuntimeError, "exited before it was ready"):
            wrapper.wait_ready(2345, gateway, 150)

    def test_configuration_failure_does_not_open_toolless_session(self):
        for error in (None, subprocess.TimeoutExpired("config", 120), OSError("cannot start")):
            with self.subTest(error=error):
                target = io.BytesIO()
                with patch.object(wrapper.subprocess, "run", return_value=SimpleNamespace(returncode=1),
                                  side_effect=error):
                    with self.assertRaises(type(error) if error else RuntimeError):
                        wrapper.forward_requests(io.BytesIO(json.dumps(self.request([
                            {"name": "kit", "command": "python3"}])).encode() + b'\n'),
                            target, ["node"], {})
                self.assertEqual(target.getvalue(), b'')

    def test_no_mcp_keeps_native_configuration_and_rejects_later_change(self):
        first = json.dumps(self.request([])).encode() + b'\n'
        second = json.dumps(self.request([{"name": "new", "command": "python3"}])).encode() + b'\n'
        target = io.BytesIO()
        with patch.object(wrapper.subprocess, "run") as call:
            with self.assertRaises(ValueError):
                wrapper.forward_requests(io.BytesIO(first + second), target, ["node"], {})
            call.assert_not_called()
        self.assertEqual(len(target.getvalue().splitlines()), 1)

    def test_unsupported_transport_is_not_silently_discarded(self):
        with self.assertRaises(ValueError):
            wrapper.native_mcp_servers(self.request([{"name": "kit", "type": "http", "url": "http://example.test/mcp"}])["params"])

    def test_duplicate_server_names_are_refused(self):
        with self.assertRaises(ValueError):
            wrapper.native_mcp_servers(self.request([
                {"name": "kit", "command": "first"},
                {"name": "kit", "command": "second"}])["params"])

    def test_identical_sessions_reuse_configuration_but_changes_are_refused(self):
        first = self.request([{"name": "kit", "command": "python3"}])
        changed_cwd = self.request(first["params"]["mcpServers"])
        changed_cwd["params"]["cwd"] = "/another/workspace"
        for second in (first, self.request([]), changed_cwd,
                       self.request([{"name": "kit", "command": "other"}]),
                       self.request([{"name": "kit", "command": "python3",
                                      "env": [{"name": "MODE", "value": "changed"}]}])):
            with self.subTest(second=second):
                source = io.BytesIO(b"".join((json.dumps(x) + "\n").encode() for x in (first, second)))
                target = io.BytesIO()
                with patch.object(wrapper.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as configure:
                    if second == first:
                        wrapper.forward_requests(source, target, ["node"], {})
                    else:
                        with self.assertRaises(ValueError):
                            wrapper.forward_requests(source, target, ["node"], {})
                configure.assert_called_once()
                self.assertEqual(len(target.getvalue().splitlines()), 2 if second == first else 1)


class Lifecycle(unittest.TestCase):
    def test_shutdown_signals_the_whole_group_and_waits_even_if_parent_exited(self):
        for timeout in (False, True):
            with self.subTest(timeout=timeout):
                child = Mock(pid=1234)
                child.wait.side_effect = [subprocess.TimeoutExpired("agent", 10) if timeout else 0, 0]
                with patch.object(wrapper.os, "killpg") as kill:
                    wrapper.stop(child)
                self.assertEqual(kill.call_args_list, [call(1234, signal.SIGTERM), call(1234, signal.SIGKILL)])
                self.assertEqual(child.wait.call_args_list, [call(timeout=10), call()])

    def test_already_gone_process_is_reaped(self):
        child = Mock(pid=1234)
        with patch.object(wrapper.os, "killpg", side_effect=ProcessLookupError):
            wrapper.stop(child)
        child.wait.assert_called_once_with()

    def test_gateway_and_bridge_are_cleaned_up_on_exit_and_setup_failure(self):
        for mode in ("success", "bridge-failed", "config-failed", "gateway-failed"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as home:
                gateway = Mock()
                gateway.poll.return_value = 1 if mode == "gateway-failed" else None
                bridge = Mock(stdin=io.BytesIO())
                bridge.wait.return_value = 7 if mode == "bridge-failed" else 0
                environment = {"HOME": home, "OPENCLAW_STATE_DIR": home + "/.openclaw",
                               "OPENCLAW_CONFIG_PATH": home + "/.openclaw/openclaw.json",
                               "NULLIUS_MODEL": "fixture", "NULLIUS_KEY": "fixture",
                               "NULLIUS_BASE_URL": "http://127.0.0.1:1234/v1"}
                with patch.dict(os.environ, environment), \
                        patch.object(wrapper.sys, "argv", ["run.py", "/install"]), \
                        patch.object(wrapper.sys, "stdin", SimpleNamespace(buffer=io.BytesIO())), \
                        patch.object(wrapper.socket, "socket") as sock, \
                        patch.object(wrapper.socket, "create_connection"), \
                        patch.object(wrapper, "wait_ready") as ready, \
                        patch.object(wrapper.subprocess, "Popen", side_effect=[gateway, bridge]) as start, \
                        patch.object(wrapper, "stop") as stop, \
                        patch.object(wrapper, "forward_requests", side_effect=RuntimeError("rejected")
                                     if mode == "config-failed" else None) as forward, \
                        patch.object(wrapper.threading, "Thread") as thread:
                    sock.return_value.__enter__.return_value.getsockname.return_value = ("127.0.0.1", 2345)
                    thread.side_effect = lambda *, target, daemon: SimpleNamespace(start=target)
                    if mode == "gateway-failed":
                        with self.assertRaises(RuntimeError):
                            wrapper.main()
                        self.assertEqual(stop.call_args_list, [call(gateway)])
                    else:
                        self.assertEqual(wrapper.main(), {"success": 0, "bridge-failed": 7, "config-failed": 1}[mode])
                        ready.assert_not_called()                   # the bridge starts on an open port; its session waits
                        forward.call_args.kwargs["ready"]()
                        ready.assert_called_once_with(2345, gateway, 150)
                        self.assertEqual(stop.call_args_list[-2:], [call(bridge), call(gateway)])
                        self.assertTrue(bridge.stdin.closed)
                    for started in start.call_args_list:
                        self.assertTrue(started.kwargs["start_new_session"])


if __name__ == "__main__":
    unittest.main()
