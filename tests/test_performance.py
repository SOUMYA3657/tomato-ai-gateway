"""Regression tests for Windows deadline handling and the repeatability gate."""

import asyncio
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from app import WindowsSocketLoop
from scripts import load


class Performance(unittest.TestCase):
    def test_timer_release_on_error_and_unsupported_build(self):
        loop = WindowsSocketLoop()
        self.addCleanup(loop.close)
        with (
            patch("app.sys.platform", "win32"),
            patch("app.sys.getwindowsversion", create=True) as version,
            patch("ctypes.WinDLL", create=True) as library,
            patch.object(asyncio.SelectorEventLoop, "run_forever", side_effect=RuntimeError),
        ):
            version.return_value.build = 18363
            with self.assertRaises(RuntimeError):
                loop.run_forever()
            library.assert_not_called()

            version.return_value.build = 22621
            timer = library.return_value
            timer.timeBeginPeriod.return_value = 0
            with self.assertRaises(RuntimeError):
                loop.run_forever()
            timer.timeBeginPeriod.assert_called_once_with(1)
            timer.timeEndPeriod.assert_called_once_with(1)

            timer.timeBeginPeriod.return_value = 1
            with self.assertRaises(RuntimeError):
                loop.run_forever()
            timer.timeEndPeriod.assert_called_once_with(1)

    def test_one_slow_trial_fails_even_when_average_passes(self):
        output = io.StringIO()
        runs = [{"overhead_p95_ms": x} for x in (30.0, 50.0, 25.0)]
        with (
            patch("sys.argv", ["load", "--trials", "3", "--check"]),
            patch.object(load, "trial", side_effect=runs),
            redirect_stdout(output),
            redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit) as caught,
        ):
            load.main()
        self.assertEqual(caught.exception.code, 1)
        report = json.loads(output.getvalue())
        self.assertEqual(report["trials"], runs)
        self.assertEqual(report["worst_overhead_p95_ms"], 50.0)
        self.assertFalse(report["all_below_50_ms"])
