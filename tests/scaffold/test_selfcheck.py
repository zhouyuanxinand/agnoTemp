"""验证自检入口的固定分组、失败定位、环境隔离和退出码。"""

import io
import os
import subprocess
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from tests.__main__ import main
from tests.selfcheck import GROUPS


class SelfcheckTest(unittest.TestCase):
    def cli(self, *options):
        self.output = io.StringIO()
        with (
            patch("sys.argv", ["tests", "selfcheck", *options]),
            redirect_stdout(self.output),
            redirect_stderr(self.output),
        ):
            return main()

    def test_all_groups_are_explicit_and_fail_fast(self):
        with patch("tests.selfcheck._check") as check:
            self.assertEqual(self.cli(), 0)
            self.assertEqual([c.args[0] for c in check.call_args_list], list(GROUPS))
        with patch(
            "tests.selfcheck._check",
            side_effect=[None, subprocess.CalledProcessError(1, ["private-data"])],
        ):
            self.assertEqual(self.cli(), 1)
            self.assertIn("[失败] inputs", self.output.getvalue())
            self.assertNotIn("private-data", self.output.getvalue())

    def test_isolated_environment_and_targeted_selection(self):
        with (
            patch.dict(os.environ, MODEL_PROVIDER="azure", AGENT_API_KEY="synthetic"),
            patch("tests.selfcheck.subprocess.run") as run,
        ):
            self.assertEqual(self.cli("--group", "models"), 0)
            [call] = run.call_args_list
            self.assertIn("tests/test_azure.py", call.args[0])
            self.assertNotIn("tests/test_http.py", call.args[0])
            self.assertEqual(call.kwargs["env"]["MODEL_PROVIDER"], "local")
            self.assertNotIn("AGENT_API_KEY", call.kwargs["env"])

    def test_invalid_entry_never_starts_service(self):
        with patch("tests.scaffold.test_delivery.DeliveryTest.backend") as start:
            self.assertEqual(self.cli("--group", "project", "--entry", "../invalid"), 1)
            start.assert_not_called()
        with self.assertRaises(SystemExit) as error:
            self.cli("--group", "tools", "--entry", "unused")
        self.assertEqual(error.exception.code, 2)
