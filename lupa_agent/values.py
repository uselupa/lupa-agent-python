"""Turns captured values into short text without running application code.

``str()`` and ``repr()`` are only used on well-known built-in and standard-library value types.
Application objects are written attribute by attribute, read straight from the instance, so that
looking at a value cannot run a property, a ``__repr__`` or a database query. A subclass of a
built-in container or text type is read through the built-in type's own methods, never through
what the subclass wrote. Attributes with sensitive names are masked without being read, and text
is scrubbed of secrets. Web requests of Django, Starlette and FastAPI are written as what people
look for in them: the method, the path and the submitted values.
"""
import collections
import enum
import re
import types

from . import masking

MAX_TEXT = 200
MAX_VALUE = 500
MAX_FIELDS = 12
MAX_ELEMENTS = 5

_NUMBERS = (int, float, bool, complex)
# Standard-library value types whose str() is known to have no side effects, by module and name.
_PLAIN = frozenset((
    ("decimal", "Decimal"), ("fractions", "Fraction"), ("uuid", "UUID"),
    ("datetime", "datetime"), ("datetime", "date"), ("datetime", "time"), ("datetime", "timedelta"),
    ("datetime", "timezone"), ("pathlib", "PosixPath"), ("pathlib", "WindowsPath"),
    ("pathlib", "PurePosixPath"), ("pathlib", "PureWindowsPath"), ("pathlib._local", "PosixPath"),
    ("pathlib._local", "WindowsPath"), ("pathlib._local", "PurePosixPath"), ("pathlib._local", "PureWindowsPath"),
    ("ipaddress", "IPv4Address"), ("ipaddress", "IPv6Address"),
))
_SEQUENCES = (list, tuple, set, frozenset, collections.deque)
_MAPPINGS = (dict, collections.OrderedDict, collections.defaultdict, collections.Counter)
_NOT_DATA = (types.ModuleType, types.FunctionType, types.BuiltinFunctionType, types.MethodType, type)


class Missing:
    """What a path gives when it cannot be followed, with the reason."""

    def __init__(self, why):
        self.why = why


def fmt(value):
    text = _fmt(value, 1)
    return text if len(text) <= MAX_VALUE else text[:MAX_VALUE] + "..."


def _clip(text):
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + "..."


def _fmt(value, depth):
    kind = type(value)
    if value is None:
        return "None"
    if kind is Missing:
        return "<" + value.why + ">"
    if kind is str:
        return '"' + _clip(masking.scrub(value)) + '"'
    if kind in _NUMBERS:
        return _clip(repr(value))
    if kind in (bytes, bytearray, memoryview):
        return kind.__name__ + "(len=" + str(len(value)) + ")"
    if isinstance(value, enum.Enum):
        try:
            return str(object.__getattribute__(value, "_name_"))
        except Exception:
            return kind.__name__ + "(not read)"
    if (kind.__module__, kind.__qualname__) in _PLAIN:
        return _clip(masking.scrub(str(value)))
    # An application's own text, number or container type: read with the built-in type's methods,
    # which cannot run anything the subclass wrote.
    if isinstance(value, str):
        return '"' + _clip(masking.scrub(str.__str__(value))) + '"'
    if isinstance(value, (bytes, bytearray)):
        return kind.__name__ + "(len=" + str(bytes.__len__(value) if isinstance(value, bytes) else bytearray.__len__(value)) + ")"
    for number in (int, float, complex):
        if isinstance(value, number):
            return _clip(number.__repr__(value))
    if isinstance(value, _SEQUENCES + (dict,)):
        return _container(value, depth)
    summary = _request(value, kind, depth)
    if summary is not None:
        return summary
    if isinstance(value, _NOT_DATA):
        return kind.__name__ + " " + str(getattr(value, "__name__", "?")) if kind is not type else "class " + value.__name__
    if depth <= 0:
        return kind.__name__ + "@" + format(id(value) & 0xFFFFFFFF, "x")
    return _fields(value, depth)


_WSGI_KEYS = ("REQUEST_METHOD", "PATH_INFO", "QUERY_STRING", "CONTENT_TYPE", "REMOTE_ADDR")


def _container(container, depth):
    kind = type(container)
    text = kind.__name__
    base = next(known for known in (dict,) + _SEQUENCES if isinstance(container, known))
    try:
        size = base.__len__(container)
        text += "(size=" + str(size) + ")"
        if size == 0:
            return text
        mapping = base is dict
        if mapping and dict.__contains__(container, "wsgi.input"):
            # A WSGI environment also carries the variables of the process itself, which is where
            # database addresses and keys live. Only what describes the request is shown.
            return text + "{" + ", ".join(key + "=" + _fmt(dict.get(container, key), 0) for key in _WSGI_KEYS if dict.__contains__(container, key)) + ", ...}"
        parts = []
        for shown, element in enumerate(dict.items(container) if mapping else base.__iter__(container)):
            if shown == MAX_ELEMENTS:
                parts.append("...")
                break
            if mapping:
                key, item = element
                named = type(key) is str
                parts.append((_clip(key) if named else _fmt(key, 0)) + "="
                             + (masking.MASK if named and masking.hidden(key) else _fmt(item, depth)))
            else:
                parts.append(_fmt(element, depth))
        return text + ("{" if mapping else "[") + ", ".join(parts) + ("}" if mapping else "]")
    except RuntimeError:
        return text + "<changed while it was read>"  # another thread modified it


def attributes(value):
    """The instance's own attributes, read without running any of its code: (name, value) pairs."""
    found = []
    try:
        own = object.__getattribute__(value, "__dict__")
        if type(own) is dict:
            found.extend(item for item in list(own.items()) if type(item[0]) is str)
    except Exception:
        pass
    for klass in type(value).__mro__:
        slots = klass.__dict__.get("__slots__", ())
        for name in (slots,) if type(slots) is str else slots if type(slots) in (tuple, list) else ():
            member = klass.__dict__.get(name)
            if type(member) is types.MemberDescriptorType:
                try:
                    found.append((name, member.__get__(value)))
                except AttributeError:
                    pass  # declared but not set
    return [(name, item) for name, item in found if not (name.startswith("__") and name.endswith("__"))]


def _request(value, kind, depth):
    """A web request written as its method, its path and what was submitted; None for anything else."""
    module = kind.__module__ or ""
    names = [base.__name__ for base in kind.__mro__]
    if module.startswith("django.") and "HttpRequest" in names:
        stored = dict(attributes(value))
        parts = [name + "=" + _fmt(stored.get(name), 0) for name in ("method", "path") if name in stored]
        for label, name in (("GET", "GET"), ("POST", "_post")):
            if isinstance(stored.get(name), dict) and dict.__len__(stored[name]):
                parts.append(label + "=" + _fmt(stored[name], max(depth, 1)))
        return kind.__name__ + "{" + ", ".join(parts) + "}"
    if module.startswith(("starlette.", "fastapi.")) and "HTTPConnection" in names:
        scope = dict(attributes(value)).get("scope")
        if type(scope) is dict:
            parts = [name + "=" + _fmt(scope.get(name), 0) for name in ("method", "path") if name in scope]
            if type(scope.get("query_string")) is bytes and scope["query_string"]:
                parts.append('query="' + _clip(masking.scrub(scope["query_string"].decode("latin-1"))) + '"')
            return kind.__name__ + "{" + ", ".join(parts) + "}"
    if module.startswith("django.db.models") and "QuerySet" in names:
        # Reading a query set would run its query. What it has already fetched is shown; nothing is fetched for it.
        stored = dict(attributes(value))
        model = getattr(stored.get("model"), "__name__", "?")
        rows = stored.get("_result_cache")
        return kind.__name__ + "{model=" + str(model) + ", " + ("not run yet" if rows is None else "rows=" + _fmt(rows, max(depth, 1))) + "}"
    return None


def _fields(value, depth):
    parts = []
    # What a class keeps for itself, under names that start with an underscore, comes after the rest.
    for name, item in sorted(attributes(value), key=lambda pair: pair[0].startswith("_")):
        if len(parts) == MAX_FIELDS:
            parts.append("...")
            break
        parts.append(name + "=" + (masking.MASK if masking.hidden(name) else _fmt(item, depth - 1)))
    return type(value).__name__ + "{" + ", ".join(parts) + "}"


# ---- read-only paths such as order.total, items[0].price or items.size() ----

_SEGMENT = re.compile(r"\.([A-Za-z_]\w*)(\(\))?|\[(-?\d+)\]|\[\"([^\"]*)\"\]|\['([^']*)'\]")
_HEAD = re.compile(r"[A-Za-z_]\w*")


class Path:
    """A path parsed once and read on every hit. Reading never calls application code."""

    def __init__(self, text):
        self.text = text.strip()
        head = _HEAD.match(self.text)
        if not head:
            raise ValueError("'" + text + "' is not a path such as order.total or items[0].price")
        self.head = head.group()
        self.steps = []
        at = head.end()
        while at < len(self.text):
            step = _SEGMENT.match(self.text, at)
            if not step:
                raise ValueError("'" + text + "' is not a path such as order.total or items[0].price")
            name, call, index, key1, key2 = step.groups()
            if name is not None and call and name not in ("size", "length", "isEmpty"):
                raise ValueError("only size(), length() and isEmpty() can be called in a path: " + text)
            self.steps.append(("call", name) if call else ("attr", name) if name is not None
                              else ("index", int(index)) if index is not None else ("key", key1 if key1 is not None else key2))
            at = step.end()

    def hidden(self):
        return masking.hidden(self.head) or any(kind in ("attr", "key") and masking.hidden(str(what)) for kind, what in self.steps)

    def read(self, names):
        if self.head not in names:
            return Missing("no variable '" + self.head + "' here")
        value = names[self.head]
        for kind, what in self.steps:
            if value is None:
                return Missing("None before " + str(what))
            if kind == "attr":
                if type(value) in _MAPPINGS and what in value:
                    value = value[what]
                    continue
                for name, item in attributes(value):
                    if name == what:
                        value = item
                        break
                else:
                    return Missing("no attribute '" + what + "' stored on " + type(value).__name__)
            elif kind == "call":
                if not (type(value) in _SEQUENCES or type(value) in _MAPPINGS or type(value) in (str, bytes)):
                    return Missing(type(value).__name__ + " is not read")
                value = len(value) == 0 if what == "isEmpty" else len(value)
            elif kind == "index":
                if type(value) not in (list, tuple, collections.deque) or not -len(value) <= what < len(value):
                    return Missing("no position " + str(what))
                value = value[what]
            else:
                if type(value) not in _MAPPINGS or what not in value:
                    return Missing("no key '" + str(what) + "'")
                value = value[what]
        return value


_COMPARISON = re.compile(r"\s*(\S+?)\s*(==|!=|>=|<=|>|<)\s*(-?\d+(?:\.\d+)?|\"[^\"]*\"|true|false|null|True|False|None)\s*")


class Condition:
    """Comparisons joined with &&, such as total > 100 && status == "PAID". It only reads."""

    def __init__(self, text):
        self.parts = []
        for part in text.split("&&"):
            match = _COMPARISON.fullmatch(part)
            if not match:
                raise ValueError("a condition is comparisons joined with &&, for example total > 100 && "
                                 "status == \"PAID\" or customer != null")
            path, operator, constant = match.groups()
            if constant in ("null", "None"):
                expected = None
            elif constant in ("true", "True", "false", "False"):
                expected = constant.lower() == "true"
            elif constant.startswith('"'):
                expected = constant[1:-1]
            else:
                expected = float(constant)
            if operator not in ("==", "!=") and type(expected) is not float:
                raise ValueError("'" + operator + "' compares numbers; use == or != with " + constant)
            self.parts.append((Path(path), operator, expected))

    def holds(self, names):
        for path, operator, expected in self.parts:
            actual = path.read(names)
            if type(actual) is Missing:
                return False
            negate = operator == "!="
            if expected is None or actual is None:
                if not ((operator == "==" or negate) and ((actual is expected) != negate)):
                    return False
            elif type(expected) is float:
                if type(actual) not in (int, float) or actual != actual:
                    return False
                if not {"==": actual == expected, "!=": actual != expected, ">": actual > expected,
                        ">=": actual >= expected, "<": actual < expected, "<=": actual <= expected}[operator]:
                    return False
            elif type(expected) is bool:
                if type(actual) is not bool or ((actual == expected) == negate):
                    return False
            else:
                text = actual if type(actual) is str else str(object.__getattribute__(actual, "_name_")) if isinstance(actual, enum.Enum) else None
                if text is None or ((text == expected) == negate):
                    return False
        return True
