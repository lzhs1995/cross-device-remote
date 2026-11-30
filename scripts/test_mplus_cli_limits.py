#!/usr/bin/env python3
"""Real argparse/dispatch regression for explicit single-model pool options.

Run standalone: python -BE scripts/test_mplus_cli_limits.py
Only final route functions are stubbed. No private config, remote requests,
Windows calls or subprocesses; HOME is not changed.
Both explicit pre-dispatch refusal and complete batch routing are permitted.
"""
import contextlib
import importlib
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))


class MplusCliLimits(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.resources = contextlib.ExitStack()
        cls.addClassCleanup(cls.resources.close)
        cls.task_root = Path(cls.resources.enter_context(
            tempfile.TemporaryDirectory(prefix="xdev-cli-limits-")))
        cls.task_home = cls.task_root / "home"
        cls.task_home.mkdir()
        cls.task_state = cls.task_root / "state"
        cls.task_state.mkdir()
        cls.config = cls.task_root / "config.json"
        cls.config.write_text(json.dumps({"state_dir": str(cls.task_state),
                                         "windows": {"mplus": "C:\\M\\Mplus.exe"}}),
                              encoding="utf-8")
        # Do not assign HOME or use the installed/private config. Patch Path.home
        # only inside this fixture and pass explicit synthetic state/config paths.
        cls.original_home = os.environ.get("HOME")
        cls.resources.enter_context(mock.patch.dict(os.environ, {
            "XDEV_CONFIG": str(cls.config), "WBAGENT_STATE": str(cls.task_state)}))
        cls.resources.enter_context(mock.patch.object(Path, "home", return_value=cls.task_home))
        for obj, name in ((socket, "socket"), (socket, "create_connection"),
                          (subprocess, "Popen"), (os, "system")):
            cls.resources.enter_context(mock.patch.object(
                obj, name, side_effect=AssertionError("network/process forbidden in CLI test")))
        cls.cli = importlib.import_module("xdev")
        cls.tools = importlib.import_module("xdev_tools")
        cls.batch = importlib.import_module("xdev_mplus_batch")
        cls.native = importlib.import_module("xdev_mplus_native")
        cls.core = importlib.import_module("xdev_core")
        if cls.core.CONFIG != cls.config:
            raise AssertionError("fixture must import xdev_core with its synthetic config")
        cls.model = cls.task_root / "model.inp"
        cls.model.write_text("ANALYSIS: PROCESSORS = 8;\nMODEL: y;\n", encoding="ascii")
        cls.out = str(cls.task_root / "results")

    def setUp(self):
        self.routes = contextlib.ExitStack()
        self.addCleanup(self.routes.close)
        self.legacy = self.routes.enter_context(mock.patch.object(self.tools, "mplus", return_value=61))
        self.pool = self.routes.enter_context(mock.patch.object(self.batch, "run", return_value=62))
        self.native_run = self.routes.enter_context(mock.patch.object(self.native, "run", return_value=63))
        self.resume = self.routes.enter_context(mock.patch.object(self.batch, "resume", return_value=64))

    def invoke(self, *options):
        return self.cli.main(["mplus", str(self.model), "--out", self.out, *options])

    def assert_pool_or_explicit_refusal(self, options, expected):
        diagnostic = io.StringIO()
        with contextlib.redirect_stdout(diagnostic), contextlib.redirect_stderr(diagnostic):
            try:
                rc = self.invoke(*options)
            except SystemExit as exc:
                rc = exc.code
        self.legacy.assert_not_called()
        self.native_run.assert_not_called()
        self.resume.assert_not_called()
        if rc == 2:
            self.assertTrue(diagnostic.getvalue().strip(),
                            "pre-dispatch refusal must explain itself")
            self.pool.assert_not_called()
        else:
            self.assertEqual(rc, 62, "explicit limits must be preserved or explicitly refused")
            self.pool.assert_called_once_with([str(self.model)], [], self.out, 3600, **expected)

    def test_legacy_without_pool_flags_is_unchanged(self):
        self.assertEqual(self.invoke("--max", "17", "--input", "shared.dat"), 61)
        self.legacy.assert_called_once_with(str(self.model), ["shared.dat"], self.out, 17)
        self.pool.assert_not_called()
        self.native_run.assert_not_called()

    def test_explicit_jobs_never_silently_selects_legacy(self):
        self.assert_pool_or_explicit_refusal(("--jobs", "1"), {"jobs": 1})

    def test_each_explicit_pool_option_preserved_or_refused_including_defaults(self):
        # Values equal to documented defaults are still explicit constraints.
        cases = (("--cpu-budget", "1", "cpu_budget", 1),
                 ("--mem-reserve-gib", "1.5", "mem_reserve_gib", 1.5),
                 ("--commit-reserve-gib", "2.0", "commit_reserve_gib", 2.0),
                 ("--model-mem-gib", "0.5", "model_mem_gib", 0.5),
                 ("--disk-reserve-gib", "2.0", "disk_reserve_gib", 2.0),
                 ("--model-timeout", "1", "model_timeout_s", 1),
                 ("--admission-wait", "1800", "admission_wait_s", 1800),
                 ("--priority", "Normal", "priority", "Normal"))
        for flag, text, key, value in cases:
            with self.subTest(flag=flag):
                self.pool.reset_mock()
                self.legacy.reset_mock()
                self.assert_pool_or_explicit_refusal((flag, text), {"jobs": None, key: value})

    def test_combined_review_reproducer_preserves_all_limits(self):
        self.assert_pool_or_explicit_refusal(
            ("--cpu-budget", "1", "--model-timeout", "1", "--jobs", "1", "--disk-reserve-gib", "100"),
            {"jobs": 1, "cpu_budget": 1, "model_timeout_s": 1, "disk_reserve_gib": 100.0})

    def test_equals_and_argparse_abbreviation_preserve_explicitness(self):
        for args, expected in ((("--priority=Normal",), {"priority": "Normal"}),
                               (("--cpu-bud", "1"), {"cpu_budget": 1})):
            with self.subTest(args=args):
                self.pool.reset_mock()
                self.legacy.reset_mock()
                self.assert_pool_or_explicit_refusal(args, {"jobs": None, **expected})

    def test_explicit_batch_and_multiple_inputs_keep_pool_route(self):
        self.assertEqual(self.invoke("--batch"), 62)
        self.pool.assert_called_once_with([str(self.model)], [], self.out, 3600, jobs=None)
        self.pool.reset_mock()
        self.assertEqual(self.cli.main(["mplus", str(self.model), "second.inp", "--out", self.out]), 62)
        self.pool.assert_called_once_with([str(self.model), "second.inp"], [], self.out, 3600, jobs=None)
        self.legacy.assert_not_called()

    def test_native_keeps_precedence_and_receives_explicit_default_for_rejection(self):
        self.assertEqual(self.invoke("--native", "binding.json", "--deadline", "120",
                                     "--jobs", "1", "--priority", "Normal"), 63)
        args, kwargs = self.native_run.call_args
        self.assertEqual(args, ([str(self.model)], [], self.out, 3600, "binding.json"))
        self.assertEqual(kwargs["priority"], "Normal")
        self.assertEqual(kwargs["deadline_s"], 120.0)
        self.assertEqual(kwargs["jobs"], 1)
        self.pool.assert_not_called()
        self.legacy.assert_not_called()

    def test_deadline_without_native_is_rejected_before_dispatch(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
            self.invoke("--deadline", "120", "--jobs", "1")
        self.assertEqual(caught.exception.code, 2)
        self.pool.assert_not_called()
        self.legacy.assert_not_called()
        self.native_run.assert_not_called()

    def test_resume_keeps_original_route_without_submission(self):
        self.assertEqual(self.cli.main(["mplus", "--resume", self.out, "--max", "19"]), 64)
        self.resume.assert_called_once_with(self.out, 19)
        self.pool.assert_not_called()
        self.native_run.assert_not_called()
        self.legacy.assert_not_called()

    def test_resume_rejects_conflicting_submission_or_pool_flags(self):
        for extra in (("--jobs", "1"), ("--cpu-budget", "2"), (str(self.model),)):
            with self.subTest(extra=extra):
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
                    self.cli.main(["mplus", "--resume", self.out, *extra])
                self.assertEqual(caught.exception.code, 2)
                self.resume.assert_not_called()
                self.pool.assert_not_called()

    def test_invalid_resource_type_fails_parse_without_dispatch(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
            self.invoke("--cpu-budget", "not-an-integer")
        self.assertEqual(caught.exception.code, 2)
        self.pool.assert_not_called()
        self.legacy.assert_not_called()

    def test_fixture_keeps_home_and_state_isolated(self):
        self.assertEqual(os.environ.get("HOME"), self.original_home)
        self.assertEqual(self.core.STATE, self.task_state)
        self.assertEqual(list(self.task_state.iterdir()), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
