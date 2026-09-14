import os
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from queue_state import default_queue, has_unfinished, load_queue, new_queue_item, save_queue


class TestNewQueueItem(unittest.TestCase):
    def test_has_expected_fields(self):
        item = new_queue_item("https://example.com/playlist")
        self.assertEqual(item["url"], "https://example.com/playlist")
        self.assertEqual(item["status"], "pending")
        self.assertIsNone(item["title"])
        self.assertIsNone(item["error"])
        self.assertIsNone(item["finished_at"])
        self.assertTrue(item["id"])

    def test_ids_are_unique(self):
        a = new_queue_item("https://example.com/a")
        b = new_queue_item("https://example.com/b")
        self.assertNotEqual(a["id"], b["id"])


class TestDefaultQueue(unittest.TestCase):
    def test_defaults(self):
        queue = default_queue()
        self.assertEqual(queue["fallback_lang"], "en")
        self.assertEqual(queue["queue_status"], "idle")
        self.assertEqual(queue["current_index"], 0)
        self.assertEqual(queue["items"], [])

    def test_custom_fallback_lang(self):
        queue = default_queue(fallback_lang="ar")
        self.assertEqual(queue["fallback_lang"], "ar")


class TestLoadSaveQueue(unittest.TestCase):
    def test_load_missing_file_returns_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "nested", "queue.json")
            self.assertEqual(load_queue(path), default_queue())

    def test_save_then_load_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "state", "queue.json")
            queue = default_queue(fallback_lang="es")
            queue["items"].append(new_queue_item("https://example.com/p1"))
            save_queue(path, queue)
            self.assertEqual(load_queue(path), queue)

    def test_save_creates_parent_directories(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "a", "b", "c", "queue.json")
            save_queue(path, default_queue())
            self.assertTrue(os.path.exists(path))

    def test_concurrent_saves_do_not_raise_and_leave_valid_json(self):
        # Reproduces the reviewer's stress scenario at a smaller, fast
        # scale: many threads hammering save_queue against the same
        # path used to race on a shared ".tmp" filename and raise
        # FileNotFoundError out of the worker thread.
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "state", "queue.json")
            num_threads = 8
            saves_per_thread = 50
            errors = []

            def worker(n):
                try:
                    for i in range(saves_per_thread):
                        queue = default_queue(fallback_lang="en")
                        queue["items"].append(
                            new_queue_item(f"https://example.com/t{n}-{i}")
                        )
                        save_queue(path, queue)
                except Exception as exc:  # noqa: BLE001 - want to catch anything
                    errors.append(exc)

            threads = [
                threading.Thread(target=worker, args=(n,)) for n in range(num_threads)
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=30)

            self.assertEqual(
                errors, [], f"save_queue raised in a worker thread: {errors!r}"
            )
            # The final file must still be valid, loadable JSON.
            loaded = load_queue(path)
            self.assertIn("items", loaded)
            self.assertEqual(len(loaded["items"]), 1)


class TestHasUnfinished(unittest.TestCase):
    def test_empty_queue_has_no_unfinished(self):
        self.assertFalse(has_unfinished(default_queue()))

    def test_pending_item_counts_as_unfinished(self):
        queue = default_queue()
        queue["items"].append(new_queue_item("https://example.com/p1"))
        self.assertTrue(has_unfinished(queue))

    def test_all_done_is_not_unfinished(self):
        queue = default_queue()
        item = new_queue_item("https://example.com/p1")
        item["status"] = "done"
        queue["items"].append(item)
        self.assertFalse(has_unfinished(queue))

    def test_running_counts_as_unfinished(self):
        queue = default_queue()
        item = new_queue_item("https://example.com/p1")
        item["status"] = "running"
        queue["items"].append(item)
        self.assertTrue(has_unfinished(queue))


if __name__ == "__main__":
    unittest.main()
