"""The captures of a block watch say which call they belong to."""
import asyncio
import collections
import threading
import unittest

from lupa_agent import masking, probes

from . import calls


@unittest.skipUnless(probes.supported(), "the engine needs sys.monitoring, which came with Python 3.12")
class RunsTest(unittest.TestCase):
    def setUp(self):
        masking.reset()
        events = probes.events_after(0, 10 ** 6)
        self.start = events[-1]["sequence"] if events else 0

    def watch(self, function, skip=0, last=None):
        lines, _ = probes.lines_of(function.__code__)
        self.first = min(lines) + skip
        self.probe = probes.create(self.id(), "line", "tests.calls", self.first, last or max(lines), [], 1000, 60, None, 100)
        self.addCleanup(probes.remove, self.id())

    def runs(self):
        """For each run, in the order they began: the lines, counted from the first watched one, and the texts."""
        found = collections.OrderedDict()
        for event in probes.events_after(self.start, 10 ** 6):
            if event["probe"] == self.id():
                found.setdefault(event["run"], []).append((int(event["location"].split(":")[1]) - self.first, event["text"]))
        return list(found.values())

    def lines(self):
        return [[line for line, _ in run] for run in self.runs()]

    def test_three_threads_at_once_are_three_runs_with_their_own_values(self):
        self.watch(calls.handle)
        together = threading.Barrier(3)
        threads = [threading.Thread(target=calls.handle, args=(order, together)) for order in (1, 2, 3)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(self.lines(), [[0, 1, 2, 3, 4]] * 3)
        self.assertEqual(sorted({text.split("  ")[0] for _, text in run}.pop() for run in self.runs()), ["order=1", "order=2", "order=3"])
        self.assertTrue(all(len({text.split("  ")[0] for _, text in run}) == 1 for run in self.runs()))

    def test_lambdas_and_comprehensions_stay_in_the_run_of_their_function(self):
        self.watch(calls.lambda_first)
        calls.lambda_first([1, 2, 3])
        calls.lambda_first([4, 5])
        self.assertEqual(len(self.runs()), 2)

    def test_a_function_that_calls_itself_has_one_run_for_each_call(self):
        self.watch(calls.down)
        self.assertEqual(calls.down(3), 6)
        self.assertEqual(self.lines(), [[0, 1, 2]] * 3)

    def test_calls_that_began_before_the_watch_are_not_put_together(self):
        begun = [calls.numbers(order) for order in range(1, 9)]
        for one in begun:
            next(one)
        self.watch(calls.numbers)
        while begun:
            list(begun.pop())  # ends the call and frees its frame, which the next one may get
        self.assertEqual(self.lines(), [[2, 3]] * 8)
        self.assertTrue(all(len({text.split("  ")[0] for _, text in run}) == 1 for run in self.runs()))

    def test_coroutines_that_take_turns_keep_their_runs(self):
        self.watch(calls.fetch)

        async def main():
            return await asyncio.gather(calls.fetch(1), calls.fetch(2), calls.fetch(3))
        self.assertEqual(asyncio.run(main()), [11, 22, 33])
        self.assertEqual([sorted(set(run)) for run in self.lines()], [[0, 1, 2, 3, 4]] * 3)
        self.assertTrue(all(len({text.split("  ")[0] for _, text in run}) == 1 for run in self.runs()))

    def test_generators_that_take_turns_keep_their_runs(self):
        self.watch(calls.numbers)
        self.assertEqual(list(zip(calls.numbers(1), calls.numbers(5))), [(1, 5), (2, 10)])
        self.assertEqual(len(self.runs()), 2)

    def test_the_whole_function_is_one_run_and_the_body_of_its_loop_one_for_each_pass(self):
        self.watch(calls.looped)
        calls.looped(3)
        self.assertEqual(len(self.runs()), 1)
        probes.remove(self.id())
        self.start = probes.events_after(0, 10 ** 6)[-1]["sequence"]
        self.watch(calls.looped, skip=2, last=self.first + 3)
        calls.looped(3)
        self.assertEqual(self.lines(), [[0, 1]] * 3)

    def test_a_call_that_began_before_the_watch_is_one_run(self):
        running = calls.numbers(1)
        next(running)
        self.watch(calls.numbers)
        self.assertEqual(list(running), [2])
        self.assertEqual(len(self.runs()), 1)

    def test_each_error_is_a_run(self):
        probe = probes.create(self.id(), "exception", "tests.calls", 0, 0, [], 1000, 60, None, 100)
        self.addCleanup(probes.remove, probe.id)
        for order in (1, 2):
            with self.assertRaises(ValueError):
                calls.fails(order)
        self.first = 0
        self.assertEqual(len(self.runs()), 2)

    def test_what_is_remembered_about_calls_has_an_end(self):
        self.watch(calls.looped)
        self.probe.runs.update((-number, number) for number in range(1, probes.MAX_CALLS + 1))
        calls.looped(1)
        self.assertLessEqual(len(self.probe.runs), probes.MAX_CALLS)
        self.assertEqual(len(self.runs()), 1)

    def mark(self, source):
        space = {}
        exec(compile(source, "orders.py", "exec"), space)
        return probes._mark({space["f"].__code__})

    def test_the_mark_changes_with_the_code_and_its_place_and_only_then(self):
        source = "def f(a):\n    b = a + 1\n    return b\n"
        self.assertEqual(self.mark(source), self.mark(source))
        self.assertNotEqual(self.mark(source), self.mark("\n" * 6 + source))
        self.assertNotEqual(self.mark(source), self.mark(source.replace("+ 1", "+ 2")))
        self.watch(calls.looped)
        first = self.probe.code
        other = probes.create(self.id() + "2", "line", "tests.calls", self.first, 0, [], 10, 60, None, 100)
        self.addCleanup(probes.remove, other.id)
        self.assertEqual(first, other.code, "a watch that is there already does not change it")


if __name__ == "__main__":
    unittest.main()
