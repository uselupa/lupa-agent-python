import asyncio
import sys
import unittest

from lupa_agent import masking, probes

from . import target

NEEDS = "the engine needs sys.monitoring, which came with Python 3.12"


@unittest.skipUnless(probes.supported(), NEEDS)
class ProbesTest(unittest.TestCase):
    def setUp(self):
        masking.reset()
        self.ids = []
        self.addCleanup(self.remove_all)
        self.start = probes.events_after(0, 10 ** 6)[-1]["sequence"] if probes.events_after(0, 10 ** 6) else 0

    def remove_all(self):
        for probe_id in self.ids:
            probes.remove(probe_id)

    def watch(self, kind="line", line=0, end=0, paths=(), hits=5, when=None, rate=100, module="tests.target"):
        probe_id = "t" + str(len(self.ids)) + self.id()
        self.ids.append(probe_id)
        return probes.create(probe_id, kind, module, line, end, list(paths), hits, 60, when, rate)

    def captured(self, probe):
        return [(event["location"], event["text"]) for event in probes.events_after(self.start, 10 ** 6) if event["probe"] == probe.id]

    def test_a_line_reports_the_variables_arriving_at_it(self):
        probe = self.watch(line=target.line_of("work"))
        self.assertEqual(target.work(), 60)
        (location, text), = self.captured(probe)
        self.assertEqual(location, "target:" + str(target.line_of("work")))
        self.assertIn('user=User{name="ayla", password=***}', text)
        self.assertIn("items=list(size=3)[10, 20, 30]", text)
        self.assertIn("api_key=***", text)
        self.assertNotIn("total=", text, "the line has not run yet when it is reported")

    def test_the_body_of_a_class_is_not_listed_as_a_function(self):
        scope = {"__name__": "tests.target"}
        source = "class Box:\n    size = 3\n    def open(self):\n        return 1\ndef make():\n    class Inner:\n        def go(self):\n            return 2\n    return Inner\n"
        exec(compile(source, target.__file__, "exec"), scope)
        names = {method["name"] for method in probes.outline("tests.target")["methods"]}
        self.assertIn("make.Inner.go", names)
        self.assertIn("Box.open", names)
        self.assertNotIn("make.Inner", names)

    def test_paths_choose_what_is_reported(self):
        probe = self.watch(line=target.line_of("work"), paths=["user.name", "user.password", "items.size()", "absent"])
        target.work()
        self.assertEqual(self.captured(probe)[0][1], 'user.name="ayla"  user.password=***  items.size()=3  absent=<no variable \'absent\' here>')

    def test_a_condition_decides(self):
        probe = self.watch(line=target.line_of("nested"), when="k == 5 && n >= 3")
        target.outer(2)
        target.outer(3)
        self.assertEqual([text for _, text in self.captured(probe)], ["k=5  n=3"])

    def test_one_line_functions_and_lambdas_report_when_they_start(self):
        one = self.watch(line=target.one.__code__.co_firstlineno)
        double = self.watch(line=target.double.__code__.co_firstlineno)
        target.one(3)
        target.double(4)
        self.assertEqual([text for _, text in self.captured(one)], ["x=3"])
        self.assertEqual([text for _, text in self.captured(double)], ["x=4"])

    def test_a_lambda_body_is_marked_so_it_reads_apart_from_the_assignment(self):
        probe = self.watch(line=target.line_of("lambda"), hits=100)
        for _ in range(3):
            target.order([1, 2])
        captured = self.captured(probe)
        assignments = [(location, text) for location, text in captured if "items=" in text]
        bodies = [(location, text) for location, text in captured if "i=" in text]
        self.assertEqual(len(assignments), 3)
        self.assertEqual(len(bodies), 6)
        self.assertEqual({location for location, _ in assignments}, {"target:" + str(target.line_of("lambda"))})
        self.assertEqual({location for location, _ in bodies}, {"target.lambda:" + str(target.line_of("lambda"))})

    def test_a_lambda_in_a_method_and_one_on_two_lines_are_marked(self):
        member = self.watch(line=target.line_of("member_lambda"), hits=100)
        split = self.watch(line=target.line_of("split_lambda"), end=target.line_of("split_body"), hits=100)
        target.Counter().tick()
        target.pair()
        member_locations = [location for location, _ in self.captured(member)]
        self.assertIn("target.lambda:" + str(target.line_of("member_lambda")), member_locations)
        self.assertIn("target:" + str(target.line_of("member_lambda")), member_locations)
        split_locations = [location for location, _ in self.captured(split)]
        self.assertIn("target.lambda:" + str(target.line_of("split_body")), split_locations)
        self.assertNotIn("target:" + str(target.line_of("split_body")), split_locations)

    def test_a_module_level_lambda_is_marked(self):
        probe = self.watch(line=target.double.__code__.co_firstlineno, hits=100)
        target.double(4)
        self.assertEqual([location for location, _ in self.captured(probe)],
                         ["target.lambda:" + str(target.double.__code__.co_firstlineno)])

    def test_a_generator_expression_adds_nothing_to_the_location(self):
        probe = self.watch(line=target.line_of("genexpr"), hits=100)
        self.assertEqual(target.genexpr_sum([1, 2]), 6)
        locations = {location for location, _ in self.captured(probe)}
        self.assertEqual(locations, {"target:" + str(target.line_of("genexpr"))})

    def test_generators_and_async_functions(self):
        generator = self.watch(line=target.line_of("generator"))
        coroutine = self.watch(line=target.line_of("async"))
        self.assertEqual(list(target.gen(3)), [0, 1, 2])
        self.assertEqual(asyncio.run(target.aio(1)), 2)
        self.assertEqual([text for _, text in self.captured(generator)], ["n=3  i=0", "n=3  i=1", "n=3  i=2"])
        self.assertEqual([text for _, text in self.captured(coroutine)], ["v=1  w=2"])

    def test_a_block_reports_each_line_that_runs(self):
        first = target.work.__code__.co_firstlineno
        probe = self.watch(line=first + 1, end=target.line_of("work") + 1, hits=50)
        target.work()
        lines = [int(location.split(":")[1]) for location, _ in self.captured(probe)]
        self.assertEqual(lines, list(range(first + 1, target.line_of("work") + 2)))
        self.assertIn("lines of the block", probe.note)

    def test_a_watch_ends_after_its_hits_and_goes_quiet(self):
        probe = self.watch(line=target.line_of("nested"), hits=2)
        for _ in range(5):
            target.outer(1)
        self.assertEqual(len(self.captured(probe)), 2)
        self.assertEqual(probe.status, "EXPIRED")

    def test_the_rate_is_kept(self):
        probe = self.watch(line=target.line_of("nested"), hits=1000, rate=3)
        for _ in range(200):
            target.outer(1)
        self.assertLessEqual(len(self.captured(probe)), 6, "200 calls take less than two seconds")
        self.assertGreater(probe.skipped, 0)

    def test_a_line_without_code_moves_to_the_next_or_is_refused(self):
        moved = self.watch(line=target.work.__code__.co_firstlineno)
        self.assertEqual(moved.status, "ACTIVE")
        self.assertIn("watching line " + str(target.work.__code__.co_firstlineno + 1), moved.note)
        nowhere = self.watch(line=10000)
        self.assertEqual(nowhere.status, "LINE_NOT_FOUND")
        waiting = self.watch(line=3, module="tests.not_imported_yet")
        self.assertEqual(waiting.status, "PENDING")

    def test_an_exception_is_reported_once_with_every_function_it_leaves(self):
        probe = self.watch(kind="exception")
        self.assertEqual(target.swallow(), 1)
        for number in (1, 2):
            with self.assertRaises(KeyError) as raised:
                target.through(number)
            self.assertEqual(raised.exception.args, ("missing",), "the exception itself is passed on untouched")
        found = self.captured(probe)
        self.assertEqual([location.split(":")[0] for location, _ in found], ["target.fail", "target.through"] * 2)
        self.assertEqual(found[0][1], "KeyError: 'missing' | n=1  data=dict(size=1){a=1}")
        self.assertEqual(probe.hits, 2, "one exception is one hit, and one caught inside is none")

    def test_removing_a_watch_switches_everything_off(self):
        line = self.watch(line=target.line_of("work"))
        errors = self.watch(kind="exception")
        self.remove_all()
        self.ids = []
        self.assertEqual((probes._line_table, probes._start_table, probes._error_files), ({}, {}, {}))
        self.assertEqual(sys.monitoring.get_events(probes._tool), 0)
        self.assertEqual(sys.monitoring.get_local_events(probes._tool, target.work.__code__), 0)
        target.work()
        self.assertEqual(self.captured(line) + self.captured(errors), [])

    def test_requests_that_make_no_sense_are_refused(self):
        for arguments in (dict(line=0), dict(line=5, end=200), dict(line=5, end=5), dict(kind="exception", when="a > 1"),
                          dict(line=5, paths=["a b"]), dict(line=5, when="a"), dict(kind="sideways", line=5)):
            with self.assertRaises(ValueError, msg=str(arguments)):
                self.watch(**arguments)
        self.watch(kind="exception")
        with self.assertRaises(ValueError):
            self.watch(kind="exception")

    def test_the_outline_lists_functions_with_their_lines(self):
        methods = {method["name"]: method for method in probes.outline("tests.target")["methods"]}
        self.assertEqual(methods["work"]["params"], [])
        self.assertEqual(methods["outer"]["params"], ["n"])
        self.assertIn("User.__init__", methods)
        self.assertEqual(methods["work"]["end"], target.line_of("work") + 1)
        self.assertIn("error", probes.outline("tests.not_imported_yet"))
        self.assertIn("tests.target", probes.application_modules())
        self.assertNotIn("unittest", probes.application_modules())


if __name__ == "__main__":
    unittest.main()
