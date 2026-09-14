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


if __name__ == "__main__":
    unittest.main()
