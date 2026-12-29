"""Code for the engine tests to watch. Line numbers are looked up, not written down."""


class User:
    def __init__(self):
        self.name = "ayla"
        self.password = "hunter2"


def one(x): return x + 1


double = lambda x: x * 2  # noqa: E731


def order(items):
    rate = lambda i: i * 2   # mark: lambda
    return [rate(i) for i in items]


class Counter:
    def tick(self):
        inc = lambda: setattr(self, "n", getattr(self, "n", 0) + 1)   # mark: member_lambda
        inc()


def pair():
    total = lambda x: (   # mark: split_lambda
        x * 2)            # mark: split_body
    return total(5)


def genexpr_sum(items):
    return sum(i * 2 for i in items)   # mark: genexpr


def work():
    user = User()
    items = [10, 20, 30]
    cfg = {"mode": "fast", "api_key": "k"}
    total = sum(items)   # mark: work
    return total


def outer(n):
    def inner(k):
        r = k * n        # mark: nested
        return r
    return inner(5)


def gen(n):
    for i in range(n):
        yield i          # mark: generator


async def aio(v):
    w = v + 1
    return w             # mark: async


def swallow():
    try:
        raise ValueError("inside")
    except ValueError:
        return 1


def fail(n):
    data = {"a": n}
    return data["missing"]


def through(n):
    return fail(n)


def line_of(mark):
    with open(__file__, encoding="utf-8") as source:
        for number, text in enumerate(source, 1):
            if text.rstrip().endswith("# mark: " + mark):
                return number
    raise LookupError(mark)
