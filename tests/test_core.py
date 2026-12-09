"""最小测试集：python -m unittest discover -s tests -v"""

from __future__ import annotations

import unittest

from hello.core import greet


class TestGreet(unittest.TestCase):
    def test_default(self) -> None:
        self.assertEqual(greet(), "Hello, world!")

    def test_name(self) -> None:
        self.assertEqual(greet("DSH"), "Hello, DSH!")

    def test_blank_falls_back(self) -> None:
        self.assertEqual(greet("   "), "Hello, world!")


if __name__ == "__main__":
    unittest.main()
