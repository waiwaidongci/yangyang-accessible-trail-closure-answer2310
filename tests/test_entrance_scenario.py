from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from service.application import Application
from service.domain.workflow import ACTIONS, configure
from service.scenario import load_steps, play


class EntranceScenarioReplay(unittest.TestCase):
    def test_entrance_demo_replays_through_identification_actions(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "entrance.sqlite3"
        app = Application(path, configure, ACTIONS)
        fixture = Path(__file__).resolve().parents[1] / "fixtures/entrance-demo.json"
        results = play(app, load_steps(fixture))
        self.assertEqual(results["passed"], 9)
        actions = [step.action for step in load_steps(fixture)]
        self.assertTrue(all(action in ACTIONS for action in actions))
        # The session was closed at the end of the scenario.
        from service.errors import ServiceError
        with self.assertRaises(ServiceError) as error:
            app.dispatch("question-session-status", {"session": "visitor-1"})
        self.assertEqual(error.exception.code, "session_missing")


if __name__ == "__main__":
    unittest.main()
