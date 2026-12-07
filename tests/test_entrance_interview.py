import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from service.application import Application
from service.domain.workflow import ACTIONS, REPLAY_ACTIONS, configure
from service.errors import ServiceError


class InterviewCase(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "interview.sqlite3"
        self.app = Application(self.path, configure, ACTIONS, REPLAY_ACTIONS)
        fixture = Path(__file__).resolve().parents[1] / "fixtures/entrance-examples.json"
        self.case = json.loads(fixture.read_text())
        self.define(self.case)

    def call(self, action, data):
        return self.app.dispatch(action, data)[0]

    def define(self, payload):
        return self.call("define-entrance-scenario", {
            "scenario": payload["scenario"],
            "landmarks": payload["landmarks"],
            "entrances": payload["entrances"],
        })

    def open(self, session="call-1", scenario=None):
        return self.call("open-question-session",
                         {"session": session, "scenario": scenario or self.case["scenario"]})

    def answer(self, session, landmark, visible):
        return self.call("record-landmark-answer",
                         {"session": session, "landmark": landmark, "visible": visible})

    def correct(self, session, landmark, visible):
        return self.call("correct-landmark-answer",
                         {"session": session, "landmark": landmark, "visible": visible})


class ScenarioDefinitionTests(InterviewCase):
    def test_scenario_persists_and_revision_moves_forward(self):
        result = self.define(self.case)
        self.assertEqual((result["entrances"], result["landmarks"]), (5, 4))
        again = self.define(self.case)
        self.assertEqual(again["generation"], result["generation"] + 1)

    def test_unknown_landmark_in_visibility_is_rejected(self):
        bad = json.loads(json.dumps(self.case))
        bad["entrances"][0]["visible"].append("ghost")
        with self.assertRaises(ServiceError) as error:
            self.define(bad)
        self.assertEqual(error.exception.status, 422)

    def test_duplicate_entrance_is_rejected(self):
        bad = json.loads(json.dumps(self.case))
        bad["entrances"].append(dict(bad["entrances"][0]))
        with self.assertRaises(ServiceError) as error:
            self.define(bad)
        self.assertEqual(error.exception.status, 422)

    def test_opening_unknown_scenario_fails(self):
        with self.assertRaises(ServiceError) as error:
            self.call("open-question-session", {"session": "x", "scenario": "missing"})
        self.assertEqual(error.exception.code, "scenario_missing")

    def test_duplicate_session_is_conflict(self):
        self.open("dup")
        with self.assertRaises(ServiceError) as error:
            self.open("dup")
        self.assertEqual(error.exception.status, 409)


class TreeMetricsTests(InterviewCase):
    def test_metrics_report_average_and_maximum_to_the_end(self):
        metrics = self.call("entrance-tree-metrics",
                            {"scenario": self.case["scenario"]})
        self.assertEqual(set(metrics),
                         {"scenario", "generation", "average", "maximum",
                          "entrances", "landmarks", "total_weight"})
        self.assertEqual(metrics["total_weight"], 100)
        self.assertGreaterEqual(metrics["maximum"], 1)
        self.assertLessEqual(metrics["average"], metrics["maximum"])
        # Every entrance is distinguishable in this fixture, so identifying one
        # always needs at least one question and never more than the maximum.
        self.assertLessEqual(metrics["maximum"], len(self.case["landmarks"]))

    def test_indistinguishable_twins_metric_is_zero_questions(self):
        self.define(self.case["twin_scenario"])
        metrics = self.call("entrance-tree-metrics",
                            {"scenario": self.case["twin_scenario"]["scenario"]})
        self.assertEqual(metrics["average"], 0.0)
        self.assertEqual(metrics["maximum"], 0)


class InterviewFlowTests(InterviewCase):
    def test_open_returns_first_recommended_question(self):
        opened = self.open()
        self.assertEqual(opened["status"], "ask")
        self.assertIn(opened["landmark"], self.case["landmarks"])
        self.assertEqual(opened["questions_asked"], 0)
        self.assertEqual(len(opened["candidates"]), 5)
        # Readback while waiting repeats the same question without counting.
        again = self.call("next-entrance-question", {"session": "call-1"})
        self.assertEqual(again["landmark"], opened["landmark"])
        self.assertEqual(again["questions_asked"], 0)

    def test_full_dialogue_identifies_entrance_and_returns_route(self):
        self.open()
        first = self.call("next-entrance-question", {"session": "call-1"})["landmark"]
        # Drive the session using the true visibility of the "north" entrance.
        truth = next(row for row in self.case["entrances"] if row["entrance"] == "north")
        status = None
        for landmark in self.case["landmarks"]:
            view = self.call("next-entrance-question", {"session": "call-1"})
            if view["status"] != "ask":
                status = view
                break
            asked = view["landmark"]
            status = self.answer("call-1", asked, asked in truth["visible"])
        self.assertEqual(status["status"], "identified")
        self.assertEqual(status["entrance"], "north")
        self.assertEqual(status["route"], "route-north")

    def test_repeated_answer_is_a_retry_and_not_counted(self):
        self.open()
        first = self.call("next-entrance-question", {"session": "call-1"})["landmark"]
        one = self.answer("call-1", first, True)
        retry = self.answer("call-1", first, True)
        self.assertEqual(retry["outcome"], "retried")
        self.assertEqual(retry["questions_asked"], 1)
        self.assertEqual(one["questions_asked"], 1)
        # The retry persisted no extra asked landmark.
        saved = self.call("question-session-status", {"session": "call-1"})
        self.assertEqual(saved["asked"], [first])

    def test_late_correction_rejudges_from_the_original_questions(self):
        self.open()
        first = self.call("next-entrance-question", {"session": "call-1"})["landmark"]
        second_view = self.answer("call-1", first, True)
        self.assertEqual(second_view["questions_asked"], 1)
        second = second_view["landmark"]
        self.answer("call-1", second, False)
        before = self.call("question-session-status", {"session": "call-1"})
        candidates_before = list(before["candidates"])
        # A delayed correction flips the very first answer; the whole path is
        # re-judged against the original questions, with no new question count.
        corrected = self.correct("call-1", first, False)
        self.assertTrue(corrected["corrected"])
        self.assertEqual(corrected["questions_asked"], before["questions_count"])
        self.assertNotEqual(corrected["candidates"], candidates_before)
        # Reapplying the same value is idempotent and reported as not changed.
        same = self.correct("call-1", first, False)
        self.assertFalse(same["corrected"])

    def test_correcting_an_unasked_question_is_conflict(self):
        self.open()
        with self.assertRaises(ServiceError) as error:
            self.correct("call-1", "tower", True)
        self.assertEqual(error.exception.code, "question_not_asked")

    def test_contradictory_answers_trigger_handoff(self):
        # Build a scenario where claiming an unseen landmark removes everyone.
        payload = {
            "scenario": "tight",
            "landmarks": ["pond"],
            "entrances": [
                {"entrance": "one", "weight": 6, "visible": ["pond"], "route": "r1"},
                {"entrance": "two", "weight": 4, "visible": ["pond"], "route": "r2"},
            ],
        }
        self.define(payload)
        self.open("tight-call", "tight")
        view = self.answer("tight-call", "pond", False)
        self.assertEqual(view["status"], "handoff")
        self.assertEqual(view["candidates"], [])
        self.assertIn("indistinguishable", view)

    def test_twin_entrances_are_handed_to_rangers(self):
        self.define(self.case["twin_scenario"])
        self.open("twin-call", self.case["twin_scenario"]["scenario"])
        view = self.call("next-entrance-question", {"session": "twin-call"})
        self.assertEqual(view["status"], "handoff")
        self.assertEqual(sorted(view["indistinguishable"]), ["lower", "upper"])
        self.assertEqual(view["questions_asked"], 0)

    def test_session_survives_application_restart(self):
        self.open("persist")
        first = self.call("next-entrance-question", {"session": "persist"})["landmark"]
        self.answer("persist", first, True)
        restarted = Application(self.path, configure, ACTIONS, REPLAY_ACTIONS)
        row = restarted.dispatch("question-session-status",
                                 {"session": "persist"})[0]
        self.assertEqual(row["asked"], [first])
        self.assertEqual(row["answers"], {first: True})

    def test_close_removes_session(self):
        self.open("closing")
        closed = self.call("close-question-session", {"session": "closing"})
        self.assertTrue(closed["closed"])
        with self.assertRaises(ServiceError) as error:
            self.call("next-entrance-question", {"session": "closing"})
        self.assertEqual(error.exception.code, "session_missing")

    def test_non_boolean_answer_is_unprocessable(self):
        self.open()
        first = self.call("next-entrance-question", {"session": "call-1"})["landmark"]
        with self.assertRaises(ServiceError) as error:
            self.call("record-landmark-answer",
                      {"session": "call-1", "landmark": first, "visible": "yes"})
        self.assertEqual(error.exception.status, 422)

    def test_idempotency_key_makes_a_retried_write_apply_once(self):
        payload = {"scenario": self.case["scenario"],
                   "landmarks": self.case["landmarks"],
                   "entrances": self.case["entrances"]}
        first, replayed_one = self.app.dispatch("define-entrance-scenario", payload, "key-1")
        second, replayed_two = self.app.dispatch("define-entrance-scenario", payload, "key-1")
        self.assertFalse(replayed_one)
        self.assertTrue(replayed_two)
        self.assertEqual(first["generation"], second["generation"])
        # A different payload on the same key is a conflict.
        with self.assertRaises(ServiceError) as error:
            self.app.dispatch("define-entrance-scenario",
                              {**payload, "landmarks": ["pond"]}, "key-1")
        self.assertEqual(error.exception.status, 409)


if __name__ == "__main__":
    unittest.main()
