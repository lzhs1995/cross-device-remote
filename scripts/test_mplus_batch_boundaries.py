#!/usr/bin/env python3
"""Offline boundary regressions for Mplus ANALYSIS PROCESSORS parsing and output ownership.

No private config, network calls, Windows processes or Mplus execution.
Rendezvous points sit outside critical sections and hold the winning writer
until contenders observe active exclusion, avoiding artificial deadlocks.
"""
from concurrent.futures import ThreadPoolExecutor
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
import threading
import unittest
from unittest import mock


HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))


def _forbidden(*args, **kwargs):
    raise AssertionError("network/process forbidden in offline Mplus boundary tests")


class MplusBatchBoundariesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.resources = contextlib.ExitStack()
        cls.addClassCleanup(cls.resources.close)
        cls.root = Path(cls.resources.enter_context(
            tempfile.TemporaryDirectory(prefix="xdev-mplus-boundaries-")))
        cls.state = cls.root / "state"
        (cls.state / "files").mkdir(parents=True)
        cls.config = cls.root / "synthetic-config.json"
        cls.config.write_text(
            json.dumps({"state_dir": str(cls.state), "windows": {"mplus": r"C:\M\Mplus.exe"}}),
            encoding="utf-8",
        )
        cls.resources.enter_context(mock.patch.dict(os.environ, {
            "XDEV_CONFIG": str(cls.config), "WBAGENT_STATE": str(cls.state)}))
        for obj, name in ((socket, "socket"), (socket, "create_connection"),
                          (subprocess, "Popen"), (os, "system")):
            cls.resources.enter_context(mock.patch.object(obj, name, side_effect=_forbidden))
        cls.batch = importlib.import_module("xdev_mplus_batch")
        cls.native = importlib.import_module("xdev_mplus_native")
        cls.tasks = importlib.import_module("xdev_tasks")
        cls.owner = "f" * 32

    def _parse(self, text: str):
        try:
            return self.batch.inp_processors(text)
        except ValueError:
            return "REFUSED"

    def _make_binding(self, path: Path) -> dict:
        doc = {
            "schema": self.native.BINDING_SCHEMA,
            "work_root": r"C:\XW\work",
            "python": {
                "path": r"C:\XP\python.exe",
                "sha256": "d" * 64,
                "version": "3.12.7",
                "architecture": "AMD64",
                "psutil": {"version": "6.1.0", "path": r"C:\XP\Lib\site-packages\psutil"},
            },
            "driver": {"path": r"C:\XN\native_batch_driver.py", "sha256": self.native.PINS["driver"]},
            "adapter": {"path": r"C:\XN\general_batch_admission.py", "sha256": self.native.PINS["adapter"]},
            "backend": {"path": r"C:\XN\win_process.py", "sha256": self.native.PINS["backend"]},
            "engine": {"exe_path": r"C:\XM\Mplus.exe", "exe_sha256": "e" * 64},
            "admission": {
                "helper_module": r"C:\XN\host_admission_adapter.py",
                "provider_directory": r"C:\XN\providers",
                "registry": r"C:\XR\reservations.sqlite",
                "original_controller": "controller-1",
                "policy_id": "policy-1",
                "policy": {"schema": "host-measured-policy-v1", "host_id": "host-1",
                           "volume_reserve_bytes": {"C:\\": 20_000_000_000}},
                "external_evidence": {"path": r"C:\XN\window.json", "sha256": "f" * 64},
                "overhead": {"physical_bytes": 1, "commit_bytes": 1, "processors": 1, "volume_bytes": {"C:\\": 1}},
            },
            "model_budget": {"physical_bytes": 2 ** 30, "commit_bytes": 2 ** 30,
                             "output_budget_bytes": 2 ** 20, "temp_budget_bytes": 2 ** 20},
        }
        path.write_text(json.dumps(doc), encoding="utf-8")
        return self.native.load_binding(str(path))

    def test_inp_processors_analysis_only_and_ambiguous_refusal(self):
        examples = [
            ("analysis_real_over_title", "TITLE: previous PROCESSORS = 1;\nANALYSIS: PROCESSORS = 8;", 8),
            ("title_only_default", "TITLE: PROCESSORS = 8;\nMODEL: y;", 1),
            ("model_and_variable_ignored", "VARIABLE: NAMES = processors;\nMODEL: PROCESSORS = 8;", 1),
            ("quoted_filename_ignored", 'DATA: FILE="PROCESSORS = 1; fake.dat";\nANALYSIS: PROCESSORS=8;', 8),
            ("comment_ignored", "! PROCESSORS=99;\nANALYSIS: PROCESSORS=4;", 4),
            ("quoted_bang_not_comment", 'DATA: FILE="data!PROCESSORS = 1.dat";\nANALYSIS: PROCESSORS=8;', 8),
            ("n_m_contract", "ANALYSIS: PROCESSORS = 8(2);", 8),
            ("starts_modifier", "ANALYSIS: PROCESSORS ARE 8 (STARTS);", 8),
            ("is_syntax", "ANALYSIS: PROCESSORS IS 6;", 6),
            ("two_ints_syntax", "ANALYSIS: PROCESSORS = 4 2;", 4),
            ("interactive_proc_filename", "ANALYSIS: INTERACTIVE = proc.dat; PROCESSORS = 5;", 5),
            ("default_absent", "ANALYSIS: ESTIMATOR=ML;", 1),
            ("bare_outside_analysis", "PROC = 2;", 1),
            ("duplicate_refused", "ANALYSIS: PROCESSORS=2; PROCESSORS=8;", "REFUSED"),
            ("duplicate_equal_refused", "ANALYSIS: PROCESSORS=4; PROCESSORS=4;", "REFUSED"),
            ("ambiguous_second_section", "ANALYSIS: PROCESSORS=2;\nANALYSIS: PROCESSORS=8;", "REFUSED"),
            ("two_analysis_sections_refused", "ANALYSIS: ESTIMATOR=ML;\nANALYSIS: PROCESSORS=8;", "REFUSED"),
            ("zero_refused", "ANALYSIS: PROCESSORS=0;", "REFUSED"),
            ("bad_suffix_refused", "ANALYSIS: PROCESSORS=2garbage;", "REFUSED"),
            ("missing_semicolon_refused", "ANALYSIS: ESTIMATOR=MLR\nPROCESSORS=8;", "REFUSED"),
        ]
        self.assertIs(self.native.inp_processors, self.batch.inp_processors)
        for name, text, expected in examples:
            with self.subTest(name=name):
                self.assertEqual(self._parse(text), expected)

    def test_batch_and_native_plan_use_actual_analysis_processors(self):
        work = self.root / "plan-check"
        work.mkdir()
        inp = work / "m1.inp"
        inp.write_text("TITLE: previous PROCESSORS = 1;\nANALYSIS: PROCESSORS = 8;\nMODEL: y;\n", encoding="ascii")
        with self.assertRaises(ValueError):
            self.batch.plan([str(inp)], [], self.batch.limits(cpu_budget=1))
        pl = self.batch.plan([str(inp)], [], self.batch.limits(cpu_budget=8))
        self.assertEqual(pl["models"][0]["processors"], 8)
        bound = self._make_binding(work / "binding.json")
        _, nplan, _ = self.native.native_plan([str(inp)], [], bound, 60)
        self.assertEqual(nplan["models"][0]["request"]["processors"], 8)
        inp.write_text("ANALYSIS: PROCESSORS = 2; PROCESSORS = 8;\nMODEL: y;\n", encoding="ascii")
        with self.assertRaises(ValueError):
            self.native.native_plan([str(inp)], [], bound, 60)

    def test_concurrent_initial_run_claims_same_output_once(self):
        work = self.root / "concurrent-run"
        work.mkdir()
        inp = work / "m1.inp"
        inp.write_text("ANALYSIS: PROCESSORS = 1;\nMODEL: y;\n", encoding="ascii")
        out = work / "same-output"

        rendezvous = threading.Barrier(2)
        contender_done = threading.Event()
        seen_threads = set()
        seen_lock = threading.Lock()
        real_precheck = self.batch._output_precheck

        def synced_precheck(out_dir, models):
            tid = threading.get_ident()
            first_visit = False
            with seen_lock:
                if tid not in seen_threads:
                    seen_threads.add(tid)
                    first_visit = True
            if first_visit:
                self.assertFalse((out_dir / self.batch.MANIFEST).exists())
                self.assertFalse((out_dir / self.batch.CLAIM).exists())
                rendezvous.wait(timeout=10)
            return real_precheck(out_dir, models)

        submissions = []

        def fake_submit(files, command, name):
            with seen_lock:
                submissions.append(name)
            self.assertTrue(contender_done.wait(timeout=10))
            return {"ok": True, "state": "RUNNING"}

        fatal_poll = lambda man: {"ok": False, "fatal": True, "reason": "OFFLINE_STOP_AFTER_SUBMIT"}
        with mock.patch.object(self.batch, "_output_precheck", side_effect=synced_precheck), \
                mock.patch.object(self.tasks, "task_submit", side_effect=fake_submit), \
                mock.patch.object(self.batch, "_journal_owner", return_value=self.owner), \
                mock.patch.object(self.batch, "poll_once", side_effect=fatal_poll), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(self.batch.run, [str(inp)], [], str(out), 0) for _ in range(2)]
                for f in futures:
                    f.add_done_callback(lambda done: contender_done.set())
                codes = sorted(f.result(timeout=15) for f in futures)
        with mock.patch.object(self.tasks, "task_submit", side_effect=_forbidden), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            second_seq = self.batch.run([str(inp)], [], str(out), 0)

        self.assertEqual(len(submissions), 1)
        self.assertEqual(codes, [3, 7])
        self.assertEqual(second_seq, 3)
        manifest = json.loads((out / self.batch.MANIFEST).read_text(encoding="utf-8"))
        claim = json.loads((out / self.batch.CLAIM).read_text(encoding="utf-8"))
        self.assertEqual(manifest["batch"], submissions[0])
        self.assertEqual(claim["batch"], submissions[0])

    def test_concurrent_native_run_claims_same_output_once(self):
        work = self.root / "concurrent-native"
        work.mkdir()
        inp = work / "m1.inp"
        inp.write_text("ANALYSIS: PROCESSORS = 1;\nMODEL: y;\n", encoding="ascii")
        binding_path = work / "binding.json"
        self._make_binding(binding_path)
        out = work / "same-native-output"

        rendezvous = threading.Barrier(2)
        contender_done = threading.Event()
        seen_threads = set()
        seen_lock = threading.Lock()
        real_precheck = self.native._native_precheck

        def synced_precheck(out_dir, models):
            tid = threading.get_ident()
            first_visit = False
            with seen_lock:
                if tid not in seen_threads:
                    seen_threads.add(tid)
                    first_visit = True
            if first_visit:
                rendezvous.wait(timeout=10)
            return real_precheck(out_dir, models)

        submissions = []

        def fake_submit(files, command, name):
            with seen_lock:
                submissions.append(name)
            self.assertTrue(contender_done.wait(timeout=10))
            return {"ok": False, "stage": "push", "state": "UNKNOWN", "rc": 124, "reason": "NO_CONFIRMED_RECEIPT"}

        with mock.patch.object(self.native, "_native_precheck", side_effect=synced_precheck), \
                mock.patch.object(self.tasks, "task_submit", side_effect=fake_submit), \
                mock.patch.object(self.batch, "_journal_owner", return_value=self.owner), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(self.native.run, [str(inp)], [], str(out), 0, str(binding_path), deadline_s=60)
                           for _ in range(2)]
                for f in futures:
                    f.add_done_callback(lambda done: contender_done.set())
                codes = sorted(f.result(timeout=15) for f in futures)

        self.assertEqual(len(submissions), 1)
        self.assertEqual(codes, [3, 7])
        manifest = json.loads((out / self.batch.MANIFEST).read_text(encoding="utf-8"))
        claim = json.loads((out / self.batch.CLAIM).read_text(encoding="utf-8"))
        self.assertEqual(manifest["batch"], submissions[0])
        self.assertEqual(claim["batch"], submissions[0])

    def test_crash_after_claim_before_manifest_and_batch_mismatch_stay_fail_closed(self):
        work = self.root / "claim-crash"
        work.mkdir()
        inp = work / "m1.inp"
        inp.write_text("ANALYSIS: PROCESSORS = 1;\nMODEL: y;\n", encoding="ascii")

        # 1. Crash after claim written, before initial manifest persisted.
        crash_out = work / "crashed-out"
        with mock.patch.object(self.batch, "_save", side_effect=OSError("simulated disk crash")), \
                mock.patch.object(self.tasks, "task_submit", side_effect=_forbidden), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.batch.run([str(inp)], [], str(crash_out), 0), 3)
        self.assertTrue((crash_out / self.batch.CLAIM).is_file())
        self.assertFalse((crash_out / self.batch.MANIFEST).exists())
        claim_bytes = (crash_out / self.batch.CLAIM).read_bytes()

        with mock.patch.object(self.tasks, "task_submit", side_effect=_forbidden), \
                mock.patch.object(self.tasks, "task_status", side_effect=_forbidden), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.batch.run([str(inp)], [], str(crash_out), 0), 3)
            self.assertEqual(self.batch.resume(str(crash_out), 0), 7)
        self.assertEqual((crash_out / self.batch.CLAIM).read_bytes(), claim_bytes)
        self.assertFalse((crash_out / self.batch.MANIFEST).exists())

        # 2. Claim and manifest have mismatched batch IDs.
        mismatch_out = work / "mismatch-out"
        mismatch_out.mkdir()
        pl = self.batch.plan([str(inp)], [], self.batch.limits())
        man = {**pl, "task": {"name": pl["batch"], "remote_dir": pl["remote_dir"], "owner": self.owner},
               "results": {}, "states": {}, "seen": {}}
        (mismatch_out / self.batch.MANIFEST).write_text(json.dumps(man), encoding="utf-8")
        self.batch._claim_new_output(mismatch_out, "mb20260101-000000-" + "a" * 32, self.batch.SCHEMA)
        man_bytes = (mismatch_out / self.batch.MANIFEST).read_bytes()
        mismatch_claim_bytes = (mismatch_out / self.batch.CLAIM).read_bytes()

        with mock.patch.object(self.tasks, "task_submit", side_effect=_forbidden), \
                mock.patch.object(self.tasks, "task_status", side_effect=_forbidden), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.batch.run([str(inp)], [], str(mismatch_out), 0), 3)
            self.assertEqual(self.batch.resume(str(mismatch_out), 0), 7)
            with self.assertRaises(RuntimeError):
                self.batch._save(man, mismatch_out)
        self.assertEqual((mismatch_out / self.batch.MANIFEST).read_bytes(), man_bytes)
        self.assertEqual((mismatch_out / self.batch.CLAIM).read_bytes(), mismatch_claim_bytes)

    def test_legacy_manifest_adopted_and_concurrent_resume_collects_once(self):
        work = self.root / "resume-boundaries"
        work.mkdir()
        inp = work / "m1.inp"
        inp.write_text("ANALYSIS: PROCESSORS = 1;\nMODEL: y;\n", encoding="ascii")

        def write_legacy_manifest(directory: Path) -> dict:
            directory.mkdir()
            pl = self.batch.plan([str(inp)], [], self.batch.limits())
            man = {**pl, "task": {"name": pl["batch"], "remote_dir": pl["remote_dir"], "owner": self.owner},
                   "results": {}, "states": {}, "seen": {}}
            # Simulate pre-claim manifest on disk without _xdev_mplus_batch.claim.json.
            (directory / self.batch.MANIFEST).write_text(json.dumps(man, indent=1), encoding="utf-8")
            self.assertFalse((directory / self.batch.CLAIM).exists())
            return man

        done_poll = lambda man: {
            "ok": True, "now": 100, "runner": "0 final", "job": 1,
            "pool": {"finished": True, "shared_verified": True, "at": 100, "done": 1},
            "states": {"m1": {"owner": self.owner, "key": "m1", "state": "DONE", "rc": 0, "pid": 7, "start_utc": None}},
        }
        pulls = []
        pull_lock = threading.Lock()

        def fake_pull(remote, local):
            with pull_lock:
                pulls.append((remote, local))
            target = Path(local)
            target.mkdir(parents=True, exist_ok=True)
            (target / "m1.out").write_text("THE MODEL ESTIMATION TERMINATED NORMALLY\n", encoding="utf-8")
            return 0

        status_ok = lambda *a, **k: {"ok": True, "state": "DONE", "rc": 0, "binding_verified": True}

        with mock.patch.object(self.batch, "_journal_owner", return_value=self.owner), \
                mock.patch.object(self.tasks, "task_status", side_effect=status_ok), \
                mock.patch.object(self.tasks, "task_submit", side_effect=_forbidden), \
                mock.patch.object(self.tasks, "task_resume", side_effect=_forbidden), \
                mock.patch.object(self.batch, "pull_dir", side_effect=fake_pull), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            legacy_dir = work / "legacy-resume"
            legacy_man = write_legacy_manifest(legacy_dir)
            with mock.patch.object(self.batch, "poll_once", side_effect=done_poll):
                self.assertEqual(self.batch.resume(str(legacy_dir), 0), 0)
                self.assertEqual(len(pulls), 1)
                self.assertEqual(json.loads((legacy_dir / self.batch.CLAIM).read_text(encoding="utf-8"))["batch"],
                                 legacy_man["batch"])
                self.assertEqual(self.batch.resume(str(legacy_dir), 0), 0)
                self.assertEqual(len(pulls), 1)

            conc_dir = work / "concurrent-resume"
            conc_man = write_legacy_manifest(conc_dir)
            rendezvous = threading.Barrier(2)
            contender_done = threading.Event()
            real_lock = self.batch._batch_lock

            @contextlib.contextmanager
            def synced_lock(out_dir):
                rendezvous.wait(timeout=10)
                with real_lock(out_dir) as locked:
                    yield locked

            def held_poll(man):
                self.assertTrue(contender_done.wait(timeout=10))
                return done_poll(man)

            prior_pulls = len(pulls)
            with mock.patch.object(self.batch, "_batch_lock", side_effect=synced_lock), \
                    mock.patch.object(self.batch, "poll_once", side_effect=held_poll):
                with ThreadPoolExecutor(max_workers=2) as pool:
                    futures = [pool.submit(self.batch.resume, str(conc_dir), 0) for _ in range(2)]
                    for f in futures:
                        f.add_done_callback(lambda done: contender_done.set())
                    codes = sorted(f.result(timeout=15) for f in futures)

            self.assertEqual(codes, [0, 3])
            self.assertEqual(len(pulls) - prior_pulls, 1)
            persisted = json.loads((conc_dir / self.batch.MANIFEST).read_text(encoding="utf-8"))
            self.assertEqual(persisted["batch"], conc_man["batch"])
            self.assertEqual(persisted["results"]["m1"]["collect"]["status"], "COMPLETE")
            self.assertEqual(json.loads((conc_dir / self.batch.CLAIM).read_text(encoding="utf-8"))["batch"],
                             conc_man["batch"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
