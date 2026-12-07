from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from service.application import Application
from service.domain.workflow import ACTIONS, REPLAY_ACTIONS, configure
from service.http_api import ApiServer


class EntranceHttpFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        app = Application(Path(directory.name) / "entrance-api.sqlite",
                          configure, ACTIONS, REPLAY_ACTIONS)
        cls.api = ApiServer(("127.0.0.1", 0), app)
        cls.addClassCleanup(cls.api.server_close)
        worker = Thread(target=cls.api.serve_forever, kwargs={"poll_interval": 0.02},
                        daemon=True)
        worker.start()
        cls.addClassCleanup(worker.join, 2)
        cls.addClassCleanup(cls.api.shutdown)

    def post(self, action, payload, key=None):
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Idempotency-Key"] = key
        conn = HTTPConnection(*self.api.server_address, timeout=3)
        self.addCleanup(conn.close)
        conn.request("POST", f"/v1/actions/{action}",
                     json.dumps(payload).encode("utf-8"), headers)
        response = conn.getresponse()
        return response.status, json.loads(response.read())

    def test_entrance_workflow_over_http(self):
        scenario = {
            "scenario": "http-park",
            "landmarks": ["pond", "tower"],
            "entrances": [
                {"entrance": "north", "weight": 70, "visible": ["pond"], "route": "rn"},
                {"entrance": "south", "weight": 30, "visible": ["tower"], "route": "rs"},
            ],
        }
        first = self.post("define-entrance-scenario", scenario, "park-1")
        replay = self.post("define-entrance-scenario", scenario, "park-1")
        self.assertEqual(first, (200, {"result": {"scenario": "http-park", "generation": 1,
                                                  "entrances": 2, "landmarks": 2},
                                       "replayed": False}))
        self.assertEqual(replay[1]["replayed"], True)
        self.assertEqual(replay[1]["result"]["generation"], 1)

        metrics = self.post("entrance-tree-metrics", {"scenario": "http-park"})[1]["result"]
        self.assertEqual(metrics["maximum"], 1)

        opened = self.post("open-question-session",
                           {"session": "v1", "scenario": "http-park"})[1]["result"]
        self.assertEqual(opened["status"], "ask")

        answered = self.post("record-landmark-answer",
                             {"session": "v1", "landmark": opened["landmark"],
                              "visible": True})[1]["result"]
        self.assertEqual(answered["status"], "identified")
        self.assertEqual(answered["entrance"], "north")
        self.assertEqual(answered["route"], "rn")

    def test_business_validation_returns_422(self):
        status, body = self.post("define-entrance-scenario",
                                 {"scenario": "bad", "landmarks": [], "entrances": []})
        self.assertEqual(status, 422)
        self.assertEqual(body["error"]["code"], "invalid_action_input")


if __name__ == "__main__":
    unittest.main()
