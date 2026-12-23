"""What the agent tells the server, and when."""
import io
import json
import unittest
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


if __name__ == "__main__":
    unittest.main()
