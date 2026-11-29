import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app


class TestApi(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = patch("app.notify")
        patcher.start()
        self.addCleanup(patcher.stop)

    def make(self, run_job):
        return app.Api(state_dir=self.tmp.name, run_job=run_job)

    def done(self, *args):
        return {"status": "done", "error": None, "path": "/d/f", "note": None}

    def test_runs_added_items_and_persists_them(self):
        api = self.make(self.done)
        self.assertEqual(api.add([
            {"url": "https://a.com/1", "quality": 720, "folder": "../x"},
            {"url": "--exec=bad"},
        ]), 1)
        api._worker.join(5)
        saved = self.make(self.done).get_state()["items"]
        self.assertEqual([i["status"] for i in saved], ["done"])
        self.assertEqual(saved[0]["quality"], 720)
        self.assertNotIn("/", saved[0]["folder"])

    def test_stop_keeps_item_pending(self):
        def stopped(item, dest, browser, stop, on_progress):
            stop.set()
            return {"status": "stopped", "error": None, "path": None, "note": None}

        api = self.make(stopped)
        api.add([{"url": "https://a.com/1"}, {"url": "https://a.com/2"}])
        api._worker.join(5)
        state = api.get_state()
        self.assertFalse(state["running"])
        self.assertEqual({i["status"] for i in state["items"]}, {"pending"})

    def test_crash_becomes_error_and_retry_runs_again(self):
        calls = []

        def flaky(*args):
            calls.append(1)
            if len(calls) == 1:
                raise OSError("disk full")
            return self.done()

        api = self.make(flaky)
        api.add([{"url": "https://a.com/1"}])
        api._worker.join(5)
        item = api.get_state()["items"][0]
        self.assertEqual((item["status"], item["error"]), ("error", "disk full"))
        api.retry(item["id"])
        api._worker.join(5)
        self.assertEqual(api.get_state()["items"][0]["status"], "done")

    def test_settings_reject_unknown_values(self):
        api = self.make(self.done)
        settings = api.set_settings(
            {"browser": "evil", "theme": "dark", "dest": "/", "channel": "@me"})
        self.assertEqual(
            (settings["browser"], settings["theme"], settings["channel"]),
            ("", "dark", "@me"))
        self.assertNotEqual(settings["dest"], "/")


if __name__ == "__main__":
    unittest.main()
