"""Exercise the PAST service launcher with a child process and no upstream dependencies."""
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


SOURCE = Path(__file__).resolve().parents[1] / "nullius/catalogue/benchmarks/past-bench/services.py"
spec = importlib.util.spec_from_file_location("past_services", SOURCE)
services = importlib.util.module_from_spec(spec)
spec.loader.exec_module(services)


class PastServiceTests(unittest.TestCase):
    def service(self, script):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        repo = Path(temp.name)
        launcher = repo / "serve.py"
        launcher.write_text(script, encoding="utf-8")
        self.enterContext(patch.object(services, "SERVE", launcher))
        service = services.Service(repo, {"command": "python test.py",
                                          "health_check": "http://127.0.0.1/health"}, sys.executable)
        self.addCleanup(service.stop)
        return service

    def test_stderr_burst_during_request_does_not_block_the_service(self):
        service = self.service("""
from http.server import BaseHTTPRequestHandler, HTTPServer
import sys

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/noisy":
            sys.stderr.buffer.write(b"x" * (4 * 1024 * 1024))
            sys.stderr.buffer.flush()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"ok": true}')

HTTPServer(("127.0.0.1", int(sys.argv[-1])), Handler).serve_forever()
""")
        service.start()
        for endpoint in ("noisy", "health"):
            reply = services.call(f"http://127.0.0.1:{service.port}/{endpoint}", "GET", timeout=5)
            self.assertEqual(reply["status"], 200, reply)
        process = service.process
        service.stop()
        self.assertIsNotNone(process.poll())
        self.assertTrue(process.stderr.closed)

    def test_startup_failure_keeps_only_the_diagnostic_tail(self):
        service = self.service(r"""
import sys
sys.stderr.buffer.write(b"discard me" + b"x" * 65536 + b"\xffbad config")
sys.exit(1)
""")
        with self.assertRaisesRegex(RuntimeError, "bad config$") as error:
            service.start()
        tail = str(error.exception).split("exited at startup: ")[1]
        self.assertEqual(len(tail), 800)
        self.assertNotIn("discard me", tail)


class ServiceEvidence(unittest.TestCase):
    def service(self):
        return services.Service(Path('/unused'), {'name': 'notes',
            'reset_endpoint': 'http://localhost:9105/notes/reset'}, 'python')

    def test_reset_refuses_failed_http_responses(self):
        for status in (400, 502, 599):
            with self.subTest(status=status), patch.object(services, 'call',
                    return_value={'status': status, 'body': {'private': 'not in error'}}):
                with self.assertRaisesRegex(RuntimeError, f'notes: reset failed.*{status}') as error:
                    self.service().reset()
                self.assertNotIn('private', str(error.exception))

    def test_audit_refuses_failed_http_responses_even_with_a_dictionary_body(self):
        for status in (404, 502, 599):
            with self.subTest(status=status), patch.object(services, 'call',
                    return_value={'status': status, 'body': {'events': []}}):
                with self.assertRaisesRegex(RuntimeError, f'notes: audit failed.*{status}'):
                    self.service().audit()

    def test_audit_refuses_a_success_page_in_place_of_structured_evidence(self):
        with patch.object(services, 'call', return_value={'status': 200, 'body': 'proxy page'}):
            with self.assertRaisesRegex(RuntimeError, 'notes: audit.*object'):
                self.service().audit()

    def test_successful_reset_and_empty_structured_audit_are_valid(self):
        with patch.object(services, 'call', return_value={'status': 200, 'body': {}}):
            self.service().reset()
            self.assertEqual(self.service().audit(), {})

    def test_a_failed_reset_stops_the_episode_before_it_can_be_scored(self):
        episode = services.Episode(Path('/unused'), {'services': [
            {'name': 'notes', 'command': 'python mock_services/notes/server.py',
             'reset_endpoint': 'http://localhost:9105/notes/reset'}]}, 'python')
        service = episode.services[0]
        with patch.object(service, 'start'), patch.object(service, 'stop') as stop, \
                patch.object(services, 'call', return_value={'status': 502, 'body': ''}):
            with self.assertRaisesRegex(RuntimeError, 'reset failed'):
                episode.start()
            stop.assert_called_once()
            self.assertEqual(episode.services, [])


if __name__ == '__main__':
    unittest.main()
