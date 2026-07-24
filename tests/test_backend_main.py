import io
import json
import os
import selectors
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen

import backend_main


class _ServerStub:
    should_exit = False


class PackagedBackendLifecycleTests(unittest.TestCase):
    def test_loopback_socket_owns_ephemeral_port(self) -> None:
        listener = backend_main._bind_loopback_socket(0)
        try:
            host, port = listener.getsockname()[:2]
            self.assertEqual(host, "127.0.0.1")
            self.assertGreater(port, 0)
        finally:
            listener.close()

    def test_control_pipe_eof_requests_shutdown(self) -> None:
        server = _ServerStub()
        backend_main._watch_control_pipe(server, io.BytesIO())
        self.assertTrue(server.should_exit)

    def test_subprocess_announces_bound_port_and_exits_on_eof(self) -> None:
        project = Path(__file__).resolve().parents[1]
        nonce = "a" * 64
        token = "b" * 64
        with tempfile.TemporaryDirectory() as data_directory:
            environment = os.environ.copy()
            environment["CRYPTET_TERMINAL_DATA_DIR"] = data_directory
            environment["PYTHONDONTWRITEBYTECODE"] = "1"
            process = subprocess.Popen(
                [
                    sys.executable,
                    str(project / "backend_main.py"),
                    "--port",
                    "0",
                    "--handshake-nonce",
                    nonce,
                ],
                cwd=project,
                env=environment,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            try:
                self.assertIsNotNone(process.stdin)
                self.assertIsNotNone(process.stdout)
                process.stdin.write((token + "\n").encode("ascii"))
                process.stdin.flush()

                selector = selectors.DefaultSelector()
                selector.register(process.stdout, selectors.EVENT_READ)
                self.assertTrue(selector.select(timeout=10), "ready handshake timed out")
                selector.close()
                ready_line = process.stdout.readline()
                ready = json.loads(ready_line)
                self.assertEqual(ready["type"], "ready")
                self.assertEqual(ready["nonce"], nonce)
                self.assertGreater(ready["port"], 0)
                self.assertNotIn(token.encode("ascii"), ready_line)

                endpoint = f"http://127.0.0.1:{ready['port']}/api/status"
                deadline = time.monotonic() + 10
                while True:
                    try:
                        with urlopen(
                            Request(
                                endpoint,
                                headers={"X-Terminal-Session": token},
                            ),
                            timeout=1,
                        ) as response:
                            self.assertEqual(response.status, 200)
                        break
                    except URLError:
                        if time.monotonic() >= deadline:
                            self.fail("backend did not become ready")
                        time.sleep(0.05)

                process.stdin.close()
                self.assertEqual(process.wait(timeout=10), 0)
                remaining_output = process.stdout.read()
                self.assertNotIn(token.encode("ascii"), remaining_output)
            finally:
                if process.stdin and not process.stdin.closed:
                    process.stdin.close()
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=2)
                if process.stdout:
                    process.stdout.close()
                if process.stderr:
                    process.stderr.close()


if __name__ == "__main__":
    unittest.main()
