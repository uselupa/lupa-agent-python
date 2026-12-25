"""What the agent tells the server, and when."""
import http.server
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
from unittest import mock

from lupa_agent import link, probes


class ClassNames(unittest.TestCase):
    def setUp(self):
        self.link = link.Link("http://127.0.0.1:1", "shop", "key", True)
        self.sent = []

    def sync(self, answer):
        def server(call, timeout):
            self.sent.append(json.loads(call.data))
            return io.BytesIO(json.dumps(answer).encode())
        with mock.patch.object(link.urllib.request, "urlopen", server), \
                mock.patch.object(probes, "application_modules", return_value=["shop.orders", "shop.views"]):
            self.link.sync()
        return self.sent[-1]

    def test_names_are_sent_once_while_nothing_changes(self):
        self.assertEqual(self.sync({})["classes"], ["shop.orders", "shop.views"])
        self.assertNotIn("classes", self.sync({}))

    def test_a_server_that_lost_the_names_gets_them_with_the_next_call(self):
        for _ in range(12):  # past the first calls, when names would only go every half minute
            self.sync({})
        self.assertNotIn("classes", self.sync({"sendClasses": True}))
        self.assertEqual(self.sync({})["classes"], ["shop.orders", "shop.views"])
        self.assertNotIn("classes", self.sync({}))


class Trouble(unittest.TestCase):
    """What a person sees when the server cannot be used."""

    def said(self, server, answer=None):
        lines = []
        one = link.Link(server, "shop", "key", False)
        one.say = lambda text: (lines.append(text), one.stopped.set())
        with mock.patch.object(probes, "application_modules", return_value=["shop.orders"]):
            if answer is None:
                one.run()
            else:
                with mock.patch.object(link.urllib.request, "urlopen", side_effect=answer):
                    one.run()
        self.assertEqual(len(lines), 1)
        return lines[0]

    def test_a_wrong_key(self):
        refused = urllib.error.HTTPError("http://x", 401, "Unauthorized", {}, io.BytesIO())
        self.assertIn("the server at http://x:7400 does not accept this agent key", self.said("http://x:7400/", refused))

    def test_nothing_there(self):
        self.assertIn("nothing answers at http://127.0.0.1:1. Is the Lupa server running there?", self.said("http://127.0.0.1:1"))

    def test_an_address_without_http(self):
        self.assertIn("'127.0.0.1:7400' is not a server address: it has to begin with http://", self.said("127.0.0.1:7400"))

    def test_an_unknown_machine(self):
        failure = urllib.error.URLError(link.socket.gaierror(-2, "Name or service not known"))
        self.assertIn("there is no machine with the name", self.said("http://nowhere.invalid:7400", failure))



class ShortPrograms(unittest.TestCase):
    """A script that is over before the first regular call to the server."""

    def run_script(self, watches):
        calls = []

        class Server(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                calls.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                answer = json.dumps({"probes": watches}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as folder:
                with open(os.path.join(folder, "prices.py"), "w") as file:
                    file.write("def total(n):\n    all = n\n    for i in range(3):\n        all += i\n    return all\n")
                with open(os.path.join(folder, "once.py"), "w") as file:
                    file.write("import prices\nprint(prices.total(5))\n")
                root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
                done = subprocess.run([sys.executable, "-m", "lupa_agent", "once.py"], cwd=folder, capture_output=True, text=True, timeout=60,
                                      env={**os.environ, "PYTHONPATH": root, "LUPA_SERVER": "http://127.0.0.1:%d" % server.server_port,
                                           "LUPA_APP": "once", "LUPA_AGENT_KEY": "k"})
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(done.stdout.strip(), "8", done.stderr)
        return [event for call in calls for event in call["events"]]

    def test_the_first_call_is_captured_and_sent(self):
        events = self.run_script([{"id": "p1", "kind": "line", "class": "prices", "line": 4, "maxHits": 50, "rate": 100}])
        self.assertEqual([event["location"] for event in events], ["prices:4"] * 3)

    def test_a_block_is_one_run(self):
        events = self.run_script([{"id": "p1", "kind": "line", "class": "prices", "line": 2, "endLine": 5, "maxHits": 60, "rate": 100}])
        self.assertEqual(events[0]["location"], "prices:2")
        self.assertEqual(len({event["run"] for event in events}), 1)


if __name__ == "__main__":
    unittest.main()
