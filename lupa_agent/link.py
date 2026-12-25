"""Calls the Lupa server every two seconds: reports, receives the watches wanted, sends what was captured."""
import json
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid

from . import masking, probes

INTERVAL = 2.0
MAX_EVENTS_PER_SYNC = 200


class Link:
    def __init__(self, server, app, key, quiet):
        self.url = server.rstrip("/") + "/agent/sync"
        self.app = app
        self.key = key or ""
        self.quiet = quiet
        self.agent = str(uuid.uuid4())
        self.refused = {}          # server id -> why this agent would not take the watch
        self.sent = 0
        self.outlines = []
        self.syncs = 0
        self.modules_sent = -1
        self.connected = False
        self.complained = False
        self.commit = _commit()
        self.stopped = threading.Event()
        self.turn = threading.Condition()
        self.wanted = 0            # how many times somebody asked for a call to the server now, and
        self.served = 0            # how many of them have been answered
        self.ending = False
        self.tried = False         # whether a first call to the server has ended, with an answer or without
        self.reported = ()
        self.reached = False       # whether the server has ever answered

    def say(self, text):
        if not self.quiet:
            print("[lupa] " + text, file=sys.stderr)

    def run(self):
        # A process that has loaded none of the application's own code is a supervisor, a reloader or
        # a helper of the interpreter. It would only show up as an instance that never does anything,
        # so it stays silent until it has something to watch.
        waited = 0
        while not self.stopped.is_set() and (not probes.application_modules() or _only_reloads()):
            waited += 1
            self.pause(INTERVAL / 8 if waited < 40 else INTERVAL)  # the program's own code usually comes within a moment
        while not self.stopped.is_set():
            wanted = self.wanted
            try:
                probes.tick()
                self.sync()
                while self.ending and probes.events_after(self.sent, 1):
                    self.sync()
                if self.outlines:
                    self.sync()  # someone is waiting for this answer: send it now, not in two seconds
                if not self.connected:
                    self.connected = True
                    self.say("connected to server as application '" + self.app + "'")
            except Exception as failure:
                if self.connected or not self.complained:
                    self.say(self.trouble(failure))
                self.connected = False
                self.complained = True
            with self.turn:
                self.served = wanted
                self.tried = True
                self.turn.notify_all()
            # A watch waiting for its module is placed within a quarter of a second of the import,
            # not at the next call to the server.
            for _ in range(8):
                if self.pause(INTERVAL / 8) or self.stopped.is_set():
                    break
                if probes.waiting():
                    try:
                        probes.tick()
                    except Exception:
                        pass

    def ask_first(self):
        """Fetches the watches before the first function of the program runs. Waits two seconds at most, and only once.
        Answers False while nothing of the program has been loaded."""
        if not self.tried and not self.stopped.is_set() and not _only_reloads():
            if not probes.application_modules():
                return False
            self.soon(2, lambda: self.tried)
        return True

    def finish(self):
        """Sends what was captured since the last call when the program ends: a short one is over before the next call."""
        if self.reached and not self.stopped.is_set() and (probes.events_after(self.sent, 1) or self.reported != _counts()):
            self.ending = True
            self.soon(2)
        self.stopped.set()

    def soon(self, seconds, enough=lambda: False):
        """Has the agent's own thread call the server now and waits for that. The program's thread never does it itself:
        it may hold the lock of a module it is importing, and a slow network must not hold it up longer than this."""
        with self.turn:
            self.wanted += 1
            mine = self.wanted
            self.turn.notify_all()
            self.turn.wait_for(lambda: self.served >= mine or enough() or self.stopped.is_set(), seconds)

    def pause(self, seconds):
        """Waits for the next call to the server, or until somebody wants one now."""
        with self.turn:
            return self.turn.wait_for(lambda: self.wanted > self.served, seconds)

    def trouble(self, failure):
        """One line for people about why the server cannot be used. The program itself goes on either way."""
        server = self.url[:-len("/agent/sync")]
        again = " Trying again every two seconds"
        if isinstance(failure, urllib.error.HTTPError) and failure.code == 401:
            return ("the server at " + server + " does not accept this agent key. The right one is in the server's output and in the file "
                    "agent-key of its data folder." + again)
        if not server.lower().startswith(("http://", "https://")):
            return "'" + server + "' is not a server address: it has to begin with http:// or https://, as in http://127.0.0.1:7400"
        reason = getattr(failure, "reason", failure)
        if isinstance(reason, socket.gaierror):
            return "there is no machine with the name in the server address " + server + "." + again
        if self.connected:
            return "lost the server at " + server + "." + again + " (" + str(reason) + ")"
        if isinstance(reason, ConnectionRefusedError):
            return "nothing answers at " + server + ". Is the Lupa server running there?" + again
        return "cannot reach the server at " + server + "." + again + " (" + str(reason) + ")"

    def sync(self):
        counts = _counts()
        reports = probes.reports() + [{"id": probe_id, "status": "FAILED", "hits": 0, "note": why} for probe_id, why in self.refused.items()]
        events = probes.events_after(self.sent, MAX_EVENTS_PER_SYNC)
        request = {"agent": self.agent, "app": self.app, "host": socket.gethostname(), "pid": os.getpid(), "language": "python",
                   "probes": reports, "masking": masking.rules_version(),
                   "events": [{key: item for key, item in event.items() if key != "sequence"} for event in events]}
        if self.commit:
            request["commit"] = self.commit
        if self.outlines:
            request["described"] = self.outlines
        modules = None
        self.syncs += 1
        if self.syncs <= 10 or self.syncs % 15 == 0:
            names = probes.application_modules()
            if len(names) != self.modules_sent:
                modules = names
                request["classes"] = names
        body = json.dumps(request).encode("utf-8")
        call = urllib.request.Request(self.url, data=body, method="POST",
                                      headers={"Content-Type": "application/json; charset=utf-8", "X-Lupa-Agent-Key": self.key})
        with urllib.request.urlopen(call, timeout=10) as answer:
            response = json.loads(answer.read().decode("utf-8"))
        if response.get("disconnect") is True:
            # Someone disconnected this instance from the web screen: drop every watch and stop calling.
            probes.shutdown()
            self.stopped.set()
            self.say("disconnected by the server; no watches remain")
            import lupa_agent
            lupa_agent._link = None
            return
        self.reported = counts
        self.reached = True
        if events:
            self.sent = events[-1]["sequence"]
        if self.outlines and "described" in request:
            self.outlines = []
        if modules is not None:
            self.modules_sent = len(modules)
        if response.get("sendClasses") is True:
            # The server has no names for this application, for example after its restart.
            self.modules_sent = -1
            self.syncs = 0
        for name in response.get("describe") or ():
            if len(self.outlines) < 5 and isinstance(name, str):
                self.outlines.append(probes.outline(name))
        if isinstance(response.get("masking"), dict):
            masking.apply(response["masking"])
        self.reconcile(response.get("probes") or ())

    def reconcile(self, wanted):
        """Creates the watches the server wants and this agent lacks; removes those it no longer wants."""
        ids = set()
        for spec in wanted:
            if not isinstance(spec, dict) or not spec.get("id"):
                continue
            probe_id = str(spec["id"])
            ids.add(probe_id)
            if probes.known(probe_id) or probe_id in self.refused:
                continue
            try:
                probes.create(probe_id, spec.get("kind") or "line", spec.get("class"), int(spec.get("line") or 0),
                              int(spec.get("endLine") or 0), [str(item) for item in spec.get("expr") or ()],
                              int(spec.get("maxHits") or 50), int(spec.get("ttl") or 600), spec.get("when") or None,
                              int(spec.get("rate") or 10))
            except ValueError as refused:
                self.refused[probe_id] = str(refused)
            except Exception as failure:
                self.refused[probe_id] = "the watch could not be placed: " + repr(failure)
        for report in probes.reports():
            if report["id"] not in ids:
                probes.remove(report["id"])
        self.refused = {probe_id: why for probe_id, why in self.refused.items() if probe_id in ids}


def _counts():
    return tuple((report["id"], report["hits"], report["status"]) for report in probes.reports())


def _only_reloads():
    """True in the parent process of Django's reloading development server, which serves no requests itself."""
    return "runserver" in sys.argv and "--noreload" not in sys.argv and os.environ.get("RUN_MAIN") != "true" \
        and "django" in sys.modules


def _commit():
    """The commit the application runs from: LUPA_COMMIT, or the Git checkout the program was started in."""
    named = (os.environ.get("LUPA_COMMIT") or "").strip().lower()
    if named:
        return named[:7] if len(named) >= 7 and all(char in "0123456789abcdef" for char in named) else ""
    try:
        folder = os.path.abspath(os.getcwd())
        for _ in range(12):
            git = os.path.join(folder, ".git")
            if os.path.isdir(git):
                with open(os.path.join(git, "HEAD"), encoding="utf-8") as head:
                    text = head.read().strip()
                if text.startswith("ref: "):
                    ref = text[5:]
                    path = os.path.join(git, *ref.split("/"))
                    if os.path.isfile(path):
                        with open(path, encoding="utf-8") as file:
                            text = file.read().strip()
                    else:
                        text = ""
                        with open(os.path.join(git, "packed-refs"), encoding="utf-8") as packed:
                            for line in packed:
                                if line.strip().endswith(" " + ref):
                                    text = line.split(" ")[0]
                return text[:7] if len(text) >= 7 and all(char in "0123456789abcdef" for char in text) else ""
            parent = os.path.dirname(folder)
            if parent == folder:
                break
            folder = parent
    except Exception:
        pass
    return ""
