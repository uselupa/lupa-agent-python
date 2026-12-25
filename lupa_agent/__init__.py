"""Lupa agent for Python: watch lines, blocks and exceptions in a running program, without restarting it.

    import lupa_agent
    lupa_agent.start(server="http://lupa.internal:7400", app="orders", key="...")

or, without touching the code, ``python -m lupa_agent your_script.py`` with LUPA_SERVER, LUPA_APP and
LUPA_AGENT_KEY in the environment. Needs Python 3.12 or newer and nothing but the standard library.
"""
import atexit
import os
import sys
import threading

__version__ = "0.42.0"

_link = None
_settings = None


def start(server=None, app=None, key=None, mask=(), show=(), pii=True, quiet=False, launched=False):
    """Connects this process to a Lupa server. Answers one sentence; never raises, never stops the program."""
    global _link, _settings
    try:
        server = server or os.environ.get("LUPA_SERVER")
        if not server:
            return _say("Lupa is off: no server address (pass server=... or set LUPA_SERVER)", quiet)
        if _link is not None:
            return "Lupa is already running"
        from . import probes
        if not probes.supported():
            return _say("Lupa is off: it needs Python 3.12 or newer, this is " + sys.version.split()[0], quiet)
        from . import link, masking
        extra = list(mask) + [name for name in (os.environ.get("LUPA_MASK") or "").replace(":", ",").split(",") if name]
        masking.add_names(extra)
        masking.show_only(list(show) + [name for name in (os.environ.get("LUPA_SHOW") or "").replace(":", ",").split(",") if name])
        masking.scrub_personal(pii and os.environ.get("LUPA_PII") != "show")
        app = app or os.environ.get("LUPA_APP") or "app"
        key = key or os.environ.get("LUPA_AGENT_KEY")
        _settings = (server, app, key, quiet)
        if launched:
            # The program has not begun yet: nothing of it may run before the watches are known.
            probes.before_first_call(lambda: _link is not None and _link.ask_first())
        _begin()
        atexit.register(_finish)
        if hasattr(os, "register_at_fork"):
            os.register_at_fork(after_in_child=_after_fork)
        return _say("Lupa: connecting to " + server + " as application '" + app + "'", quiet)
    except Exception as failure:
        return _say("Lupa is off: " + repr(failure), quiet)


def _begin():
    global _link
    from . import link
    _link = link.Link(*_settings)
    threading.Thread(target=_link.run, name="lupa-server-link", daemon=True).start()


def _finish():
    try:
        if _link is not None:
            _link.finish()
    except Exception:
        pass


def _after_fork():
    # A worker made by fork has none of the parent's threads: it gets a link, and a name, of its own.
    try:
        from . import probes
        probes.after_fork()
        _begin()
    except Exception:
        pass


def stop():
    """Removes every watch and stops calling the server."""
    global _link
    if _link is not None:
        _link.stopped.set()
        _link = None
        from . import probes
        probes.shutdown()


def _say(text, quiet):
    if not quiet:
        print("[lupa] " + text, file=sys.stderr)
    return text
