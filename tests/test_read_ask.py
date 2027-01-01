import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from server.app_platform import read_ask  # noqa: E402


class ReadAsk(unittest.TestCase):
    def test_marks_inside_the_command_do_not_cut_it(self):
        command = "cat > a.md <<X\n```\ntext\n```\nX\nrm -rf /tmp/x"
        what, _ = read_ask("Approval needed\n```\n" + command + "\n```\nReply /approve")
        self.assertEqual(what, command)


if __name__ == "__main__":
    unittest.main()
