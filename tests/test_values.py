import collections
import datetime
import decimal
import enum
import unittest

from lupa_agent import masking, values


class Status(enum.Enum):
    PAID = 1


class Customer:
    def __init__(self):
        self.name = "Ayla"
        self.password = "hunter2"
        self.email = "ayla@example.com"
        self._cache = 1


class Order:
    def __init__(self):
        self.id = 17
        self.total = 144.0
        self.customer = Customer()
        self.tags = ["gift", "vip"]


class Slotted:
    __slots__ = ("x", "y")

    def __init__(self):
        self.x = 1


class Explosive:
    """Looking at a value must never run the program's own code."""

    def __init__(self):
        self.fuse = 3

    def __repr__(self):
        raise RuntimeError("__repr__ was called")

    __str__ = __repr__

    @property
    def detonate(self):
        raise RuntimeError("a property was read")

    def __getattribute__(self, name):
        if name not in ("__class__", "__dict__"):
            raise RuntimeError("__getattribute__ was called for " + name)
        return object.__getattribute__(self, name)


class LoudDict(dict):
    def items(self):
        raise RuntimeError("the subclass's items was called")

    def __len__(self):
        raise RuntimeError("the subclass's __len__ was called")

    def __iter__(self):
        raise RuntimeError("the subclass's __iter__ was called")


class LoudText(str):
    def __str__(self):
        raise RuntimeError("the subclass's __str__ was called")


class ValuesTest(unittest.TestCase):
    def setUp(self):
        masking.reset()

    def test_simple_values(self):
        self.assertEqual(values.fmt(None), "None")
        self.assertEqual(values.fmt(42), "42")
        self.assertEqual(values.fmt(1.5), "1.5")
        self.assertEqual(values.fmt(True), "True")
        self.assertEqual(values.fmt("hello"), '"hello"')
        self.assertEqual(values.fmt(Status.PAID), "PAID")
        self.assertEqual(values.fmt(decimal.Decimal("12.50")), "12.50")
        self.assertEqual(values.fmt(datetime.date(2026, 12, 11)), "2026-12-11")
        self.assertEqual(values.fmt(b"secret-bytes"), "bytes(len=12)")

    def test_objects_field_by_field_with_secrets_masked(self):
        self.assertEqual(values.fmt(Customer()), 'Customer{name="Ayla", password=***, email="***", _cache=1}')

    def test_nested_objects_are_named_not_opened(self):
        text = values.fmt(Order())
        self.assertTrue(text.startswith("Order{id=17, total=144.0, customer=Customer@"), text)
        self.assertIn('tags=list(size=2)["gift", "vip"]', text)
        self.assertNotIn("hunter2", text)

    def test_slots_are_read_and_unset_ones_skipped(self):
        self.assertEqual(values.fmt(Slotted()), "Slotted{x=1}")

    def test_the_programs_own_code_is_never_run(self):
        self.assertEqual(values.fmt(Explosive()), "Explosive{fuse=3}")
        self.assertEqual(values.fmt(LoudDict(a=1, password="x")), "LoudDict(size=2){a=1, password=***}")
        self.assertEqual(values.fmt(LoudText("hello")), '"hello"')
        self.assertEqual(values.fmt([Explosive()]), "list(size=1)[Explosive{fuse=3}]")

    def test_containers_show_size_and_first_elements(self):
        self.assertEqual(values.fmt(list(range(9))), "list(size=9)[0, 1, 2, 3, 4, ...]")
        self.assertEqual(values.fmt([]), "list(size=0)")
        self.assertEqual(values.fmt((1, "a")), 'tuple(size=2)[1, "a"]')
        self.assertEqual(values.fmt({"user": "ayla", "api_key": "k-123"}), 'dict(size=2){user="ayla", api_key=***}')
        self.assertEqual(values.fmt(collections.deque([1, 2])), "deque(size=2)[1, 2]")

    def test_long_text_is_cut(self):
        text = values.fmt("x" * 1000)
        self.assertLess(len(text), 220)
        self.assertTrue(text.endswith('..."'))

    def test_a_wsgi_environment_shows_the_request_not_the_process(self):
        environ = {"wsgi.input": object(), "REQUEST_METHOD": "POST", "PATH_INFO": "/orders/", "QUERY_STRING": "",
                   "DATABASE_URL": "postgres://admin:s3cr3t@db/shop", "HOME": "/root"}
        text = values.fmt(environ)
        self.assertIn('REQUEST_METHOD="POST"', text)
        self.assertIn('PATH_INFO="/orders/"', text)
        self.assertNotIn("DATABASE_URL", text)
        self.assertNotIn("HOME", text)

    def test_paths(self):
        names = {"order": Order(), "items": [10, 20, 30], "cfg": {"mode": "fast"}, "nothing": None}
        read = lambda text: values.Path(text).read(names)
        self.assertEqual(read("order.id"), 17)
        self.assertEqual(read("order.customer.name"), "Ayla")
        self.assertEqual(read("items[1]"), 20)
        self.assertEqual(read("items[-1]"), 30)
        self.assertEqual(read("items.size()"), 3)
        self.assertEqual(read('cfg["mode"]'), "fast")
        self.assertEqual(read("cfg.mode"), "fast")
        for missing in ("absent", "order.absent", "items[9]", "nothing.x", 'cfg["absent"]'):
            self.assertIsInstance(read(missing), values.Missing, missing)
        self.assertTrue(values.Path("order.customer.password").hidden())
        self.assertFalse(values.Path("order.total").hidden())

    def test_paths_cannot_call_the_programs_methods(self):
        for text in ("order.explode()", "order.total + 1", "__import__('os')", "", "a b"):
            with self.assertRaises(ValueError, msg=text):
                values.Path(text)

    def test_conditions(self):
        names = {"order": Order(), "count": 3, "status": Status.PAID, "nothing": None, "flag": True}
        holds = lambda text: values.Condition(text).holds(names)
        self.assertTrue(holds("order.id >= 17 && order.total < 200"))
        self.assertFalse(holds("order.id > 17"))
        self.assertTrue(holds('order.customer.name == "Ayla"'))
        self.assertTrue(holds('status == "PAID"'))
        self.assertTrue(holds("nothing == null"))
        self.assertTrue(holds("order != None"))
        self.assertTrue(holds("flag == true"))
        self.assertFalse(holds("count == 3 && flag == false"))
        self.assertFalse(holds("absent == 1"))
        self.assertFalse(holds('count == "3"'))
        for refused in ("count", "count > 1 || flag == true", 'order.customer.name > "A"', "count == open('x')"):
            with self.assertRaises(ValueError, msg=refused):
                values.Condition(refused)


if __name__ == "__main__":
    unittest.main()
