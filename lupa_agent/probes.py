"""Watches lines, blocks and exceptions in running Python code.

Built on ``sys.monitoring`` (Python 3.12 and newer). A watch switches line events on only for the
functions it touches, and a line that nobody watches is switched off again the first time it runs,
so code without a watch runs as it always did. Removing or expiring a watch switches its events off.
Nothing here may ever change what the application does: every failure is swallowed.
"""
import collections
import datetime
import gc
import hashlib
import inspect
import itertools
import os
import sys
import sysconfig
import threading
import time
import types

from . import masking, values

NEARBY = 8               # a watch on a line without code moves to the next line with code within this many
MAX_BLOCK_LINES = 60
MAX_EVENTS = 2000
MAX_CALLS = 10_000       # calls a block watch keeps apart at the same time

_mon = getattr(sys, "monitoring", None)
_tool = None
_lock = threading.RLock()
_probes = {}             # id -> Probe
_line_table = {}         # (code, line) -> tuple of probes; replaced as a whole, never changed in place
_start_table = {}        # code -> tuple of probes, for functions written on one line
_enter_table = {}        # code -> tuple of block probes that cover it
_error_files = {}        # file name as the code objects spell it -> probe
_events = collections.deque(maxlen=MAX_EVENTS)
_sequence = 0
_run_numbers = itertools.count(1)
_busy = threading.local()
_main_alias = None
_waiting = ()            # watches whose module, or whose function, does not exist yet
_first = None            # called once, just before the first call into the application's own code


def supported():
    return _mon is not None


def _claim_tool():
    global _tool
    if _tool is not None:
        return True
    for candidate in (4, 3):
        try:
            _mon.use_tool_id(candidate, "lupa")
        except ValueError:
            continue
        _tool = candidate
        _mon.register_callback(_tool, _mon.events.LINE, _on_line)
        _mon.register_callback(_tool, _mon.events.PY_START, _on_start)
        _mon.register_callback(_tool, _mon.events.PY_RETURN, _on_return)
        _mon.register_callback(_tool, _mon.events.PY_UNWIND, _on_unwind)
        _mon.register_callback(_tool, _mon.events.RAISE, _on_raise)
        return True
    return False


class Probe:
    def __init__(self, probe_id, kind, module, line, end_line, paths, max_hits, ttl, when, rate):
        self.id = probe_id
        self.kind = kind
        self.module = module
        self.line = line
        self.end_line = end_line
        self.paths = paths
        self.condition = when
        self.max_hits = max_hits
        self.rate = rate
        self.deadline = time.monotonic() + ttl
        self.status = "PENDING"
        self.note = ""
        self.hits = 0
        self.skipped = 0
        self.codes = set()
        self.code = ""              # stands for the code the watch is placed on
        self.runs = {}              # for a block: which run each call that is going on belongs to, by its frame
        self.begins = {}            # function -> the line that begins a new run, when the block is only a part of it
        self._second = 0
        self._in_second = 0
        self._guard = threading.Lock()

    def short(self):
        return self.module.rsplit(".", 1)[-1]

    def try_hit(self):
        """Counts one hit if the watch is still alive and within its rate. True if it may be reported."""
        with self._guard:
            if self.status != "ACTIVE":
                return False
            now = time.monotonic()
            if now > self.deadline:
                self.status = "EXPIRED"
                return False
            second = int(now)
            if second != self._second:
                self._second, self._in_second = second, 0
            if self._in_second >= self.rate:
                self.skipped += 1
                return False
            self._in_second += 1
            self.hits += 1
            if self.hits >= self.max_hits:
                self.status = "EXPIRED"
            return True


# ---- finding the code of a module ----

def module_named(name):
    """The loaded module a watch names; a script run directly is known by its file name."""
    module = sys.modules.get(name)
    if module is None and name == _main_name():
        module = sys.modules.get("__main__")
    if module is None or not _file_of(module):
        return None
    # A module is listed from the moment its import begins. Until the import has finished, some of
    # its functions do not exist yet, so it counts as not loaded.
    return None if getattr(getattr(module, "__spec__", None), "_initializing", False) else module


def waiting():
    """True while some watch is waiting for its module to be imported."""
    return any(probe.status == "PENDING" for probe in list(_probes.values()))


def main_is(name):
    """Said by the launcher, which knows what it is about to run as the main program."""
    global _main_alias
    _main_alias = name


def _main_name():
    if _main_alias is not None:
        return _main_alias
    main = sys.modules.get("__main__")
    path = _file_of(main) if main is not None else None
    spec = getattr(main, "__spec__", None)
    if spec is not None and spec.name != "__main__":
        return spec.name[:-len(".__main__")] if spec.name.endswith(".__main__") else spec.name
    return os.path.splitext(os.path.basename(path))[0] if path else "__main__"


def _file_of(module):
    path = getattr(module, "__file__", None)
    return path if isinstance(path, str) and path.endswith(".py") else None


def _spellings(path):
    return {path, os.path.abspath(path), os.path.realpath(path)}


def codes_of(module):
    """Every function body written in the module's file, found through the functions alive right now."""
    names = _spellings(_file_of(module))
    found = {}

    def walk(code):
        if code in found:
            return
        found[code] = bool(code.co_flags & inspect.CO_OPTIMIZED)  # the body of a class is code too, but no function
        for constant in code.co_consts:
            if type(constant) is types.CodeType:
                walk(constant)

    for candidate in gc.get_objects():
        if type(candidate) is types.FunctionType:
            code = candidate.__code__
            if code.co_filename in names:
                walk(code)
    return [code for code, function in found.items() if function]


def lines_of(code):
    """(lines a line event can arrive at, whether the body sits on the line of its def)."""
    lines = {line for _, _, line in code.co_lines() if line}
    if lines == {code.co_firstlineno}:
        return lines, True       # def f(): return x, or a lambda: reported when the function starts
    lines.discard(code.co_firstlineno)
    return lines, False


# ---- creating and removing ----

def create(probe_id, kind, module_name, line, end_line, expressions, max_hits, ttl, when, rate):
    """Makes a watch and places it. Raises ValueError with a sentence for people when it is refused."""
    if not _claim_tool():
        raise ValueError("another tool is using every monitoring slot of this Python process")
    kind = kind or "line"
    if kind not in ("line", "exception"):
        raise ValueError("unknown kind '" + str(kind) + "'")
    if not module_name:
        raise ValueError("a watch needs the module it applies to")
    block = kind == "line" and end_line and end_line > line
    if kind == "line":
        if line < 1:
            raise ValueError("a line watch needs a line")
        if end_line and (end_line <= line or end_line - line > MAX_BLOCK_LINES):
            raise ValueError("'endLine' must be after 'line' and at most " + str(MAX_BLOCK_LINES) + " lines away")
    elif when:
        raise ValueError("a condition applies to a line, not to an exception watch")
    paths = [values.Path(text) for text in expressions or ()]
    condition = values.Condition(when) if when else None
    probe = Probe(probe_id, kind, module_name, line if kind == "line" else 0, end_line if block else 0, paths,
                  max(1, min(1000, int(max_hits))), max(1, min(3600, int(ttl))), condition, max(1, min(100, int(rate))))
    with _lock:
        if kind == "exception" and any(other.kind == "exception" and other.module == module_name and other.status in ("ACTIVE", "PENDING")
                                       for other in _probes.values()):
            raise ValueError("this module already has an exception watch")
        _probes[probe_id] = probe
        _place(probe)
        _rebuild()
    return probe


def _place(probe):
    module = module_named(probe.module)
    if module is None:
        probe.status, probe.note = "PENDING", "module is not loaded yet; the watch applies when it loads"
        return
    codes = codes_of(module)
    if probe.kind == "exception":
        probe.codes = set(codes)
        probe.status, probe.note = "ACTIVE", ""
        return
    last = probe.end_line or probe.line
    wanted = {}
    for code in codes:
        lines, on_def = lines_of(code)
        for line in lines:
            if probe.line <= line <= last:
                wanted.setdefault(line, []).append((code, on_def))
    note = ""
    if not wanted and not probe.end_line:
        # No code on the line itself: move to the next line with code, as long as it is close.
        nearest = None
        for code in codes:
            lines, on_def = lines_of(code)
            for line in lines:
                if probe.line < line <= probe.line + NEARBY and (nearest is None or line < nearest):
                    nearest = line
        if nearest is not None:
            for code in codes:
                lines, on_def = lines_of(code)
                if nearest in lines:
                    wanted.setdefault(nearest, []).append((code, on_def))
            note = "line " + str(probe.line) + " has no code; watching line " + str(nearest)
    if not wanted:
        probe.status = "LINE_NOT_FOUND"
        probe.note = "There is no code inside a function on line " + str(probe.line) + (" to " + str(last) if probe.end_line else "") \
            + ". Check it against the version that is running."
        return
    probe.placed = wanted
    probe.codes = {code for places in wanted.values() for code, _ in places}
    probe.code = _mark(probe.codes)
    if probe.end_line:
        for code in probe.codes:
            lines, _ = lines_of(code)
            if min(lines) < probe.line:
                probe.begins[code] = min(line for line in lines if line >= probe.line)
    probe.status = "ACTIVE"
    probe.note = note if note else "watching " + str(len(wanted)) + " lines of the block" if probe.end_line else ""


def _mark(codes):
    """A short text that stands for some functions and the lines they are on. The server compares it between instances:
    when it differs, a line number means other code there. Another Python version numbers lines in its own way."""
    text = hashlib.sha256()
    for code in sorted(codes, key=lambda one: (one.co_firstlineno, one.co_qualname)):
        plain = [item for item in code.co_consts if type(item) in (str, int, float, bool)]
        lines = [line for _, _, line in code.co_lines() if line]
        text.update(repr((code.co_qualname, lines, code.co_names, code.co_varnames, plain)).encode("utf-8", "replace"))
    return "python" + ".".join(map(str, sys.version_info[:2])) + ":" + text.hexdigest()[:12]


def remove(probe_id):
    with _lock:
        probe = _probes.pop(probe_id, None)
        if probe is not None:
            probe.status = "EXPIRED"
            _rebuild()


def tick():
    """Called every couple of seconds: places waiting watches, ends the ones whose time is up."""
    with _lock:
        changed = False
        now = time.monotonic()
        for probe in _probes.values():
            if probe.status == "PENDING" and module_named(probe.module) is not None:
                _place(probe)
                changed = True
            elif probe.status == "ACTIVE" and now > probe.deadline:
                probe.status = "EXPIRED"
                changed = True
            elif probe.status == "EXPIRED" and probe.codes:
                changed = True
        if changed:
            _rebuild()


def before_first_call(ask):
    """Has `ask` called before the first function of the application runs. A short script calls its functions long
    before the agent's own thread has spoken to the server, so the watches are asked for at that moment.
    While `ask` answers False it is called again."""
    global _first
    _roots()  # read now: it imports, and later that could wait for a module the program is importing
    if _claim_tool():
        _first = ask
        with _lock:
            _rebuild()


def _arrives(code, frame):
    """A function is called for the first time while the agent still waits: the last moment to put a watch on it."""
    global _first
    ask = _first
    if ask is not None and code.co_name != "<module>" and _is_application(code.co_filename):
        _first = None            # a call that comes while the server is asked goes on at once
        try:
            if ask() is False:
                _first = ask     # a start-up file of the interpreter, not the program yet
        except Exception:
            _own_failure()
    if not _waiting or code.co_name == "<module>":
        return
    name = frame.f_globals.get("__name__")
    name = _main_name() if name == "__main__" else name
    for probe in _waiting:
        if probe.module == name and module_named(name) is not None:
            # Only for the lines of this very function: others in the file may not be defined yet.
            if probe.kind == "exception" or any(probe.line <= line <= (probe.end_line or probe.line) for line in lines_of(code)[0]):
                tick()
                return


def _is_application(path):
    if not path.endswith(".py"):
        return False
    real = os.path.realpath(path)
    return not (real.startswith(_own_folder) or real.startswith(_roots()) or "site-packages" in real or "dist-packages" in real)


def _rebuild():
    """Brings the tables and the switched-on events in line with the watches that are alive."""
    global _line_table, _start_table, _enter_table, _error_files, _waiting
    lines, starts, enters, errors, per_code = {}, {}, {}, {}, {}
    for probe in _probes.values():
        if probe.status != "ACTIVE":
            if probe.status == "EXPIRED":
                probe.codes = set()
                probe.runs = {}
            continue
        if probe.kind == "exception":
            module = module_named(probe.module)
            if module is not None:
                for name in _spellings(_file_of(module)):
                    errors[name] = probe
            continue
        if probe.end_line:
            for code in probe.codes:
                enters[code] = enters.get(code, ()) + (probe,)
                per_code[code] = per_code.get(code, 0) | _mon.events.PY_START | _mon.events.PY_RETURN
        for line, places in probe.placed.items():
            for code, on_def in places:
                if on_def:
                    starts[code] = starts.get(code, ()) + ((probe, line),)
                    per_code[code] = per_code.get(code, 0) | _mon.events.PY_START
                else:
                    lines[(code, line)] = lines.get((code, line), ()) + (probe,)
                    per_code[code] = per_code.get(code, 0) | _mon.events.LINE
    previous = {code for code, _ in _line_table} | set(_start_table) | set(_enter_table)
    _line_table, _start_table, _enter_table, _error_files = lines, starts, enters, errors
    for code in previous - set(per_code):
        _mon.set_local_events(_tool, code, 0)
    for code, wanted in per_code.items():
        _mon.set_local_events(_tool, code, wanted)
    _waiting = tuple(probe for probe in _probes.values() if probe.status == "PENDING")
    _mon.set_events(_tool, (_mon.events.PY_UNWIND | _mon.events.RAISE if errors else 0)
                    | (_mon.events.PY_START if _waiting or _first else 0))
    _mon.restart_events()  # lines switched off earlier may be watched now


# ---- what runs inside the application's own threads ----

def _own_failure():
    """A failure of the agent itself is swallowed; with LUPA_DEBUG=1 it is also written out."""
    if os.environ.get("LUPA_DEBUG") == "1":
        import traceback
        traceback.print_exc()


def _locals_of(frame):
    code = frame.f_code
    found = frame.f_locals
    names = {}
    for name in code.co_varnames + code.co_cellvars + code.co_freevars:
        if name in found and not name.startswith(".") and type(found[name]) is not types.ModuleType:
            names[name] = found[name]
    return names


def _scope_of(frame):
    """Marks a capture made inside a lambda body as .lambda, matching Java's Class.lambda,
    so the line that hands the lambda over reads apart from the body running. Other scopes add nothing."""
    return ".lambda" if frame.f_code.co_name == "<lambda>" else ""


def _render(probe, names):
    if probe.paths:
        return "  ".join(path.text + "=" + (masking.MASK if path.hidden() else values.fmt(path.read(names))) for path in probe.paths)
    if not names:
        return "(no local variables visible)"
    return "  ".join(name + "=" + (masking.MASK if masking.hidden(name) else values.fmt(item)) for name, item in names.items())


def _enter(probe, frame):
    """A call begins. Its frame stays the same object until it ends, also across an await or a yield."""
    if len(probe.runs) >= MAX_CALLS:
        for key in list(probe.runs)[:MAX_CALLS // 10]:
            probe.runs.pop(key, None)
    run = probe.runs[id(frame)] = next(_run_numbers)
    return run


def _run_of(probe, frame, line):
    """The run a line of a block belongs to: one call of the function, or one pass when the block is a part of it, as in a loop."""
    code = frame.f_code
    if code.co_name.startswith("<"):
        # A lambda or a generator expression belongs to the call it is written in, while that call is the one running it.
        owner = code.co_qualname
        while owner.rsplit(".", 1)[-1].startswith("<"):
            owner = owner.rsplit(".", 1)[0]
        outer = frame.f_back
        while outer is not None:
            if outer.f_code.co_qualname == owner and outer.f_code in probe.codes:
                return probe.runs.get(id(outer)) or _enter(probe, outer)
            outer = outer.f_back
    if probe.begins.get(code) == line:
        return _enter(probe, frame)
    return probe.runs.get(id(frame)) or _enter(probe, frame)


def _record(probe, location, text):
    global _sequence
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    with _lock:
        _sequence += 1
        event = {"sequence": _sequence, "time": stamp, "probe": probe.id, "location": location, "text": text}
        if _busy.run:
            event["run"] = _busy.run  # captures with the same number belong together
        _events.append(event)


def _report(probes, frame, line):
    if getattr(_busy, "on", False):
        return
    _busy.on = True
    try:
        names = None
        for probe in probes:
            if probe.status != "ACTIVE":
                continue
            _busy.run = _run_of(probe, frame, line) if probe.end_line else 0
            if names is None:
                names = _locals_of(frame)
            if probe.condition is not None and not probe.condition.holds(names):
                continue
            if probe.try_hit():
                _record(probe, probe.short() + _scope_of(frame) + ":" + str(line), _render(probe, names))
    except Exception:
        _own_failure()  # the application must keep running exactly as before
    finally:
        _busy.on = False


def _on_line(code, line):
    probes = _line_table.get((code, line))
    if probes is None:
        return _mon.DISABLE
    _report(probes, sys._getframe(1), line)


def _on_start(code, offset):
    if (_waiting or _first) and not getattr(_busy, "on", False):
        _busy.on = True
        try:
            _arrives(code, sys._getframe(1))
        except Exception:
            _own_failure()
        finally:
            _busy.on = False
    placed, entered = _start_table.get(code), _enter_table.get(code)
    if placed is None and entered is None:
        return _mon.DISABLE
    frame = sys._getframe(1)
    try:
        for probe in entered or ():
            _enter(probe, frame)
    except Exception:
        _own_failure()
    for probe, line in placed or ():
        _report((probe,), frame, line)


def _on_return(code, offset, value):
    """A call has ended. Its frame may be used again at once, also for a call that began before the watch was set and so
    was never seen to begin: that one must not go on in the run of this one."""
    entered = _enter_table.get(code)
    if entered is None:
        return _mon.DISABLE
    try:
        key = id(sys._getframe(1))
        for probe in entered:
            probe.runs.pop(key, None)
    except Exception:
        _own_failure()


def _describe(error):
    kind = type(error)
    name = kind.__qualname__ if kind.__module__ == "builtins" else kind.__module__ + "." + kind.__qualname__
    # str() of an exception is only safe when the class did not write its own
    if kind.__str__ is BaseException.__str__ or kind.__module__ == "builtins":
        try:
            message = masking.scrub(str(error))
            return name + ": " + (message if len(message) <= 300 else message[:300] + "...") if message else name
        except Exception:
            return name
    first = error.args[0] if error.args and type(error.args[0]) is str else None
    if first:
        return name + ": " + masking.scrub(first)[:300]
    # A class with its own way of describing itself is not asked; what the exception stores says enough.
    stored = [(key, item) for key, item in values.attributes(error) if type(item) in (str, int, float, bool)][:4]
    return name + ("{" + ", ".join(key + "=" + (masking.MASK if masking.hidden(key) else values.fmt(item)) for key, item in stored) + "}" if stored else "")


def _on_raise(code, offset, error):
    _busy.raises = getattr(_busy, "raises", 0) + 1


def _on_unwind(code, offset, error):
    # One exception is one hit, however many functions it leaves. The interpreter announces a raise
    # in every function an exception arrives in, so an exception that is still on its way is the one
    # seen last time, exactly one raise later. Anything else is a new exception, even if it happens
    # to sit at the same place in memory. Nothing has to keep the exception, or its frames, alive.
    raises = getattr(_busy, "raises", 0)
    if getattr(_busy, "flying", None) != (id(error), raises - 1):
        _busy.counted = None
    _busy.flying = (id(error), raises)
    probe = _error_files.get(code.co_filename)
    if probe is None or not isinstance(error, Exception) or isinstance(error, (StopIteration, StopAsyncIteration)):
        return
    if getattr(_busy, "on", False):
        return
    _busy.on = True
    try:
        counted = getattr(_busy, "counted", None)
        if counted is None:
            if not probe.try_hit():
                return
            _busy.counted = probe
            _busy.error_run = next(_run_numbers)
        elif counted is not probe:
            return                       # another module's watch counted this one
        frame = sys._getframe(1)
        names = _locals_of(frame)
        text = "  ".join(name + "=" + (masking.MASK if masking.hidden(name) else values.fmt(item)) for name, item in names.items())
        _busy.run = _busy.error_run
        _record(probe, probe.short() + "." + code.co_name + ":" + str(frame.f_lineno), _describe(error) + (" | " + text if text else ""))
    except Exception:
        _own_failure()  # the exception the application raised continues on its way untouched
    finally:
        _busy.on = False


# ---- what the server asks about ----

def reports():
    with _lock:
        return [{"id": probe.id, "status": probe.status, "hits": probe.hits, "note": probe.note, "code": probe.code} for probe in _probes.values()]


def known(probe_id):
    return probe_id in _probes


def events_after(sequence, limit):
    with _lock:
        return [event for event in _events if event["sequence"] > sequence][:limit]


_library_roots = None
_own_folder = os.path.dirname(os.path.realpath(__file__)) + os.sep


def _roots():
    global _library_roots
    if _library_roots is None:
        paths = sysconfig.get_paths()
        _library_roots = tuple({os.path.realpath(paths[key]) + os.sep for key in ("stdlib", "platstdlib", "purelib", "platlib") if key in paths})
    return _library_roots


def application_modules():
    """Names of the loaded modules that are the application's own, without the standard library and installed packages."""
    names = []
    for name, module in list(sys.modules.items()):
        path = _file_of(module) if module is not None else None
        if not path or name.startswith("lupa_agent"):
            continue
        real = os.path.realpath(path)
        if real.startswith(_own_folder):
            continue  # the agent's own start-up file
        if real.startswith(_roots()) or "site-packages" in real or "dist-packages" in real:
            continue
        names.append(_main_name() if name == "__main__" else name)
    return sorted(set(names))[:5000]


def outline(name):
    """The functions of a module, with parameters and lines, for people to pick from."""
    module = module_named(name)
    if module is None:
        return {"class": name, "error": "this module is not loaded in the application right now"}
    try:
        methods = []
        for code in sorted(codes_of(module), key=lambda item: item.co_firstlineno):
            if code.co_name.startswith("<") and code.co_name != "<lambda>" or len(methods) == 200:
                continue
            lines, on_def = lines_of(code)
            if not lines:
                continue
            owner = code.co_qualname.replace(".<locals>", "").rsplit(".", 1)
            count = code.co_argcount + code.co_kwonlyargcount
            methods.append({"name": (owner[0] + "." if len(owner) == 2 else "") + code.co_name,
                            "params": list(code.co_varnames[:count]), "line": min(lines), "end": max(lines)})
        return {"class": name, "methods": methods}
    except Exception as failure:
        return {"class": name, "error": "the module could not be described: " + repr(failure)}


def after_fork():
    """In a process made by fork: a lock another thread held at that moment would never be released."""
    global _lock
    _lock = threading.RLock()
    for probe in list(_probes.values()):
        probe._guard = threading.Lock()


def shutdown():
    with _lock:
        for probe in _probes.values():
            probe.status = "EXPIRED"
        if _tool is not None:
            _rebuild()
