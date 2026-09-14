import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import subtitle_engine


class TestIsOnline(unittest.TestCase):
    def test_online_when_socket_connects(self):
        with patch("subtitle_engine.socket.create_connection") as mock_connect:
            mock_connect.return_value.close.return_value = None
            self.assertTrue(subtitle_engine.is_online())

    def test_offline_when_socket_raises(self):
        with patch(
            "subtitle_engine.socket.create_connection", side_effect=OSError("no route")
        ):
            self.assertFalse(subtitle_engine.is_online())


class TestArchivePaths(unittest.TestCase):
    def test_same_url_gives_same_paths(self):
        a1, b1 = subtitle_engine._archive_paths("https://example.com/p1")
        a2, b2 = subtitle_engine._archive_paths("https://example.com/p1")
        self.assertEqual(a1, a2)
        self.assertEqual(b1, b2)

    def test_different_urls_give_different_paths(self):
        a1, _ = subtitle_engine._archive_paths("https://example.com/p1")
        a2, _ = subtitle_engine._archive_paths("https://example.com/p2")
        self.assertNotEqual(a1, a2)

    def test_manual_and_auto_paths_differ(self):
        manual, auto = subtitle_engine._archive_paths("https://example.com/p1")
        self.assertNotEqual(manual, auto)
        self.assertTrue(manual.endswith("_manual.txt"))
        self.assertTrue(auto.endswith("_auto.txt"))


if __name__ == "__main__":
    unittest.main()
