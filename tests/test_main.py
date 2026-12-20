import os
import sys
import unittest

# Adjusting path to ensure 'app' is importable
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.main import get_hello_message


class TestMain(unittest.TestCase):
    def test_get_hello_message(self):
        """Test that the greeting message is correct."""
        self.assertEqual(get_hello_message(), "Hello, SwarmForge Studio!")


if __name__ == "__main__":
    unittest.main()
