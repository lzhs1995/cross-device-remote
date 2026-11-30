"""检查真实请求边界：重复提交、未知结果、终态复用和完整 UTF-8 载荷。"""

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

import xdev_clauder as client


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state = self.root / "state"
        self.state.mkdir()
        self.binding = {"session_name": "study", "port": 8787, "r_pid": 101,
                        "rstudio_pid": 100, "r_birth_utc": "2026-11-02T00:00:00Z", "binding_id": "testbinding"}
        client.write_new(self.state / "BINDING.json", self.binding)
        self.code = self.root / "worker.R"
        self.code.write_text('cat("中文 \' $HOME `literal`", "\\n")\n', encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def args(self, action="submit", **extra):
        value = dict(action=action, state=str(self.state), http_timeout=25, wait=55,
                     request_id="request1", job_id="job1", code_file=str(self.code), agent_id="test")
        value.update(extra)
        return argparse.Namespace(**value)

    def result(self, status="submitted", **extra):
        return {"returncode": 0, "rows": [{"status": "HTTP_RESPONSE",
                "response": {"success": True, "status": status, **extra}}]}

    def test_same_async_job_cannot_be_submitted_under_a_new_request_id(self):
        with patch.object(client, "invoke", return_value=self.result()) as transport:
            self.assertEqual(client.run(self.args()), 0)
            with self.assertRaises(FileExistsError):
                client.run(self.args(request_id="request2"))
            self.assertEqual(transport.call_count, 1)

    def test_unknown_http_outcome_keeps_permanent_submit_claim(self):
        result = {"returncode": 0, "rows": [{"status": "UNKNOWN_HTTP_OUTCOME"}]}
        with patch.object(client, "invoke", return_value=result) as transport:
            self.assertEqual(client.run(self.args()), 124)
            with self.assertRaises(FileExistsError):
                client.run(self.args(request_id="replay"))
            self.assertEqual(transport.call_count, 1)

    def test_sync_request_id_is_exclusive(self):
        with patch.object(client, "invoke", return_value=self.result()) as transport:
            self.assertEqual(client.run(self.args("execute")), 0)
            self.code.write_text('stop("different code")', encoding="utf-8")
            with self.assertRaises(FileExistsError):
                client.run(self.args("execute"))
            self.assertEqual(transport.call_count, 1)

    def test_arbitrary_r_text_is_preserved_without_shell_interpolation(self):
        payload = {"code": self.code.read_text(encoding="utf-8"), "async": True, "job_id": "job1"}
        script = client.request_script(self.binding, "r1", payload, 25)
        encoded = re.search(r"FromBase64String\('([A-Za-z0-9+/=]+)'\)", script)[1]
        self.assertEqual(json.loads(base64.b64decode(encoded)), payload)

    def test_unbound_poll_does_not_contact_windows(self):
        with patch.object(client, "invoke") as transport:
            with self.assertRaises(ValueError):
                client.run(self.args("poll"))
            transport.assert_not_called()

    def test_unicode_line_separators_inside_json_are_not_record_boundaries(self):
        row = {"status": "HTTP_RESPONSE", "response": {"output": "中文\u0085\u2028\u2029done"}}
        output = "diagnostic\nXDEV_JSON " + json.dumps(row, ensure_ascii=False) + "\n"
        result = client.save_response(self.root, 0, output, "", 42, 0.1)
        self.assertEqual(result["rows"], [row])
        self.assertEqual(client.read(self.root / "RAW_TRANSPORT.json")["stdout"], output)

    def test_malformed_json_preserves_raw_original_reply(self):
        output = 'XDEV_JSON {"incomplete":\n'
        with self.assertRaises(json.JSONDecodeError):
            client.save_response(self.root, 0, output, "diagnostic", 42, 0.1)
        raw = client.read(self.root / "RAW_TRANSPORT.json")
        self.assertEqual(raw["stdout"], output)
        self.assertEqual(raw["queue_id"], 42)
        self.assertFalse((self.root / "RESPONSE.json").exists())


class QueueReceiptTests(unittest.TestCase):
    """Exercise transport boundaries using archived stderr, never a real queue."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.request = self.root / "request"
        self.request.mkdir()
        self.remote = self.root / "remote"
        (self.remote / "results").mkdir(parents=True)
        config = self.root / "config.json"
        config.write_text(json.dumps({"state_dir": str(self.remote)}), encoding="utf-8")
        with patch.dict(os.environ, {"XDEV_CONFIG": str(config)}):
            import xdev_core
        self.core = xdev_core
        self.state_patch = patch.object(self.core, "STATE", self.remote)
        self.state_patch.start()
        self.root_patch = patch.object(self.core.wbagent, "ROOT", self.remote)
        self.root_patch.start()
        (self.remote / "secret").write_text("offline-test-key", encoding="utf-8")

    def tearDown(self):
        self.root_patch.stop()
        self.state_patch.stop()
        self.tmp.cleanup()

    def archived(self, text, stored_id=13765):
        if text is not None:
            (self.request / "queue.stderr").write_bytes(text.encode("utf-8"))
        if stored_id is not None:
            client.write_new(self.request / "QUEUE.json", {"job_id": stored_id})

    def remote_result(self, queue_id=13765, *, row=None, rc=0):
        if row is None:
            row = {"status": "HTTP_RESPONSE", "response": {"success": True, "status": "submitted"}}
        output = "XDEV_JSON " + json.dumps(row) + "\n"
        record = {"id": queue_id, "rc": rc, "out": base64.b64encode(output.encode()).decode(), "err": ""}
        record["mac"] = self.core.wbagent.sign("res", queue_id, record["rc"], record["out"], record["err"])
        client.write_new(self.remote / "results" / f"{queue_id}.json", record)
        return row

    def assert_rejected_without_replay(self):
        with patch.object(self.core, "run_ps", side_effect=AssertionError("must not resubmit")) as submit:
            with self.assertRaises((ValueError, FileNotFoundError)):
                client.reconcile(self.request)
            submit.assert_not_called()
        self.assertFalse((self.request / "late-result").exists())

    def seed_poll(self, *, success=True):
        self.state = self.root / "state"
        self.state.mkdir()
        binding = {"session_name": "study", "port": 8787, "r_pid": 101, "rstudio_pid": 100,
                   "binding_id": "original", "r_birth_utc": "2026-11-02T00:00:00Z"}
        client.write_new(self.state / "BINDING.json", binding)
        code = self.root / "worker.R"
        code.write_text("1+1", encoding="utf-8")
        self.poll_args = argparse.Namespace(action="poll", request_id="poll2", job_id="job1",
                                            http_timeout=25, wait=0, state=str(self.state))
        submit_args = argparse.Namespace(**{**vars(self.poll_args), "action": "submit", "request_id": "submit1",
                                            "code_file": str(code), "agent_id": "test"})
        response = {"status": "complete", "success": success}
        response.update({"output": "done"} if success else {"error": "model failed"})
        self.original_row = {"request_id": "poll1", "status": "HTTP_RESPONSE",
                             "response": response, "payload_sha256": hashlib.sha256(b'{"check_job": "job1"}').hexdigest()}
        def transport(script, *, on_queued, **kwargs):
            poll = submit.call_count == 2
            queue_id = 101 if poll else 100
            on_queued(queue_id)
            row = self.remote_result(queue_id, row=self.original_row if poll else None)
            return 0, "XDEV_JSON " + json.dumps(row) + "\n", "", queue_id
        with patch.object(self.core, "run_ps", side_effect=transport) as submit:
            self.assertEqual(client.run(submit_args), 0)
            first = argparse.Namespace(**{**vars(self.poll_args), "request_id": "poll1"})
            self.assertEqual(client.run(first), 0 if success else 3)
            self.assertEqual(submit.call_count, 2)
        self.terminal = self.state / "jobs" / "job1" / "TERMINAL.json"
        self.first_poll = self.state / "requests" / "poll1"
        self.signed_poll = self.remote / "results" / "101.json"
        return self.terminal.read_bytes()

    def cached_poll(self):
        with patch.object(self.core, "run_ps", side_effect=AssertionError("cache hit must not enqueue")) as submit:
            try:
                return client.run(self.poll_args)
            finally:
                submit.assert_not_called()
                self.assertFalse((self.state / "requests" / "poll2").exists())

    def test_complete_poll_is_cached_before_next_poll(self):
        before = self.seed_poll()
        with patch.object(self.core.wbagent, "read_result", wraps=self.core.wbagent.read_result) as signed:
            self.assertEqual(self.cached_poll(), 0)
            signed.assert_called_once_with(101)
        self.assertEqual(self.terminal.read_bytes(), before)

    def test_failed_async_is_not_success_or_resubmitted(self):
        before = self.seed_poll(success=False)
        self.assertEqual(self.cached_poll(), 3)
        self.assertEqual(self.terminal.read_bytes(), before)

    def test_cached_poll_waits_for_missing_or_invalid_original_signature(self):
        before = self.seed_poll()
        signed = self.signed_poll.read_bytes()
        self.signed_poll.unlink()
        self.assertEqual(self.cached_poll(), 124)
        record = json.loads(signed)
        record["mac"] = "invalid"
        self.signed_poll.write_text(json.dumps(record), encoding="utf-8")
        self.assertEqual(self.cached_poll(), 124)
        self.signed_poll.write_bytes(signed)
        self.assertEqual(self.cached_poll(), 0)
        self.assertEqual(self.terminal.read_bytes(), before)

    def test_cached_poll_rejects_changed_outcome_without_rewriting_it(self):
        self.seed_poll(success=False)
        for changes in ({"success": 0}, {"output": "new"}):
            with self.subTest(changes=changes):
                row = {**self.original_row, "response": {**self.original_row["response"], **changes}}
                raw = json.dumps(row).encode()
                self.terminal.write_bytes(raw)
                with self.assertRaises(ValueError):
                    self.cached_poll()
                self.assertEqual(self.terminal.read_bytes(), raw)

    def test_cached_poll_rejects_inconsistent_original_intent(self):
        self.seed_poll()
        path = self.first_poll / "INTENT.json"
        intent = client.read(path)
        for change in ({"request_id": "moved"}, {"job_id": "job2"}, {"payload": {"check_job": "job2"}}):
            with self.subTest(change=change):
                path.write_text(json.dumps({**intent, **change}), encoding="utf-8")
                with self.assertRaises(ValueError):
                    self.cached_poll()

    def test_legacy_poll_with_one_source_resolves_but_two_sources_remain_pending(self):
        self.seed_poll()
        legacy = dict(self.original_row)
        legacy.pop("request_id")
        self.terminal.write_text(json.dumps(legacy), encoding="utf-8")
        self.assertEqual(self.cached_poll(), 0)
        another = self.state / "requests" / "poll3"
        another.mkdir()
        intent = {**client.read(self.first_poll / "INTENT.json"), "request_id": "poll3"}
        client.write_new(another / "INTENT.json", intent)
        other_row = {**self.original_row, "request_id": "poll3"}
        client.write_new(another / "RESPONSE.json", other_row)
        (another / "queue.stderr").write_bytes(b"XDEV_QUEUED id=103\n")
        client.write_new(another / "QUEUE.json", {"job_id": 103})
        self.remote_result(103, row=other_row)
        self.assertEqual(self.cached_poll(), 124)
        self.terminal.write_text(json.dumps(other_row), encoding="utf-8")
        with patch.object(self.core.wbagent, "read_result", wraps=self.core.wbagent.read_result) as signed:
            self.assertEqual(self.cached_poll(), 0)
            signed.assert_called_once_with(103)

    def test_cached_poll_checks_signed_request_and_payload_against_original_intent(self):
        before = self.seed_poll()
        # Exercise a recovered request that has only its original queue marker.
        for name in ("RAW_TRANSPORT.json", "TRANSPORT.json", "RESPONSE.json"):
            (self.first_poll / name).unlink()
        for change in ({"request_id": "foreign"}, {"payload_sha256": "0" * 64}):
            with self.subTest(change=change):
                self.signed_poll.unlink()
                self.remote_result(101, row={**self.original_row, **change})
                with self.assertRaises(ValueError):
                    self.cached_poll()
                self.assertEqual(self.terminal.read_bytes(), before)
                archive = self.first_poll / "late-result"
                for receipt in archive.iterdir():
                    receipt.unlink()
                archive.rmdir()

    def test_reconcile_rejects_old_polluted_id_despite_available_result(self):
        self.archived("local diagnostic XDEV_QUEUED id=17\nXDEV_QUEUED id=13765\n", 17)
        self.remote_result(17)
        before = (self.request / "QUEUE.json").read_bytes()
        self.assert_rejected_without_replay()
        self.assertEqual((self.request / "QUEUE.json").read_bytes(), before)

    def test_reconcile_rejects_missing_log_or_unconfirmed_log(self):
        for text in [None, "", "XDEV_QUEUED id=13765", "XDEV_QUEUED id=13765_partial\n",
                     "diagnostic XDEV_QUEUED id=13765\n", "XDEV_QUEUED id=13765\nXDEV_QUEUED id=17\n"]:
            with self.subTest(text=text):
                for name in ("queue.stderr", "QUEUE.json"):
                    (self.request / name).unlink(missing_ok=True)
                self.archived(text)
                self.assert_rejected_without_replay()

    def test_legacy_complete_receipt_and_duplicate_same_id_reconcile(self):
        self.archived("diagnostic id=17\nXDEV_QUEUED id=13765\r\nXDEV_QUEUED id=13765\n")
        expected = self.remote_result()
        with patch.object(self.core, "run_ps", side_effect=AssertionError("must not resubmit")):
            result = client.reconcile(self.request)
            cached = client.reconcile(self.request)
        self.assertEqual(result["queue_id"], 13765)
        self.assertEqual(result["rows"], [expected])
        self.assertEqual(cached, result)

    def test_complete_log_recovers_interrupted_queue_json_write(self):
        self.archived("XDEV_QUEUED id=13765\n", None)
        expected = self.remote_result()
        with patch.object(self.core, "run_ps", side_effect=AssertionError("must not resubmit")):
            result = client.reconcile(self.request)
        self.assertEqual(result["queue_id"], 13765)
        self.assertEqual(result["rows"], [expected])

    def test_legacy_queue_receipt_truncated_at_any_byte_recovers_signed_result(self):
        self.archived("XDEV_QUEUED id=13765\n", None)
        expected = self.remote_result()
        path = self.request / "QUEUE.json"
        with patch.object(self.core, "run_ps", side_effect=AssertionError("must not resubmit")):
            for newline in (b"\n", b"\r\n"):
                original = newline.join((b"{", b'  "job_id": 13765', b"}", b""))
                for end in range(len(original) + 1):
                    with self.subTest(newline=newline, end=end):
                        partial = original[:end]
                        path.write_bytes(partial)
                        result = client.reconcile(self.request)
                        self.assertEqual(result["queue_id"], 13765)
                        self.assertEqual(result["rows"], [expected])
                        self.assertEqual(path.read_bytes(), partial)

    def test_foreign_or_impossible_queue_prefix_refused_even_with_signed_result(self):
        self.archived("XDEV_QUEUED id=13765\n", None)
        self.remote_result()
        path = self.request / "QUEUE.json"
        for invalid in (b'{\n  "job_id": 13766', b'{"job_id":13766}', b'{ "job', b'\xff', b'null'):
            with self.subTest(invalid=invalid):
                path.write_bytes(invalid)
                self.assert_rejected_without_replay()
                self.assertEqual(path.read_bytes(), invalid)

    def test_legacy_partial_receipt_waits_for_original_signed_result(self):
        self.archived("XDEV_QUEUED id=13765\n", None)
        path = self.request / "QUEUE.json"
        partial = b'{\r\n  "job_id": 137'
        path.write_bytes(partial)
        with patch.object(self.core, "run_ps", side_effect=AssertionError("must not resubmit")):
            result = client.reconcile(self.request)
            self.assertEqual((result["returncode"], result["queue_id"], result["rows"]), (124, 13765, []))
            self.assertFalse((self.request / "late-result").exists())
            expected = self.remote_result()
            self.assertEqual(client.reconcile(self.request)["rows"], [expected])
        self.assertEqual(path.read_bytes(), partial)

    def test_unknown_result_stays_on_original_id_without_replay(self):
        self.archived("XDEV_QUEUED id=13765\n")
        before = (self.request / "queue.stderr").read_bytes()
        with patch.object(self.core, "run_ps", side_effect=AssertionError("must not resubmit")) as submit:
            for _ in range(2):
                result = client.reconcile(self.request)
                self.assertEqual(result["returncode"], 124)
                self.assertEqual(result["queue_id"], 13765)
                self.assertEqual(result["rows"], [])
            submit.assert_not_called()
        self.assertEqual((self.request / "queue.stderr").read_bytes(), before)
        self.assertFalse((self.request / "late-result").exists())

    def test_unsigned_terminal_remains_unknown(self):
        self.archived("XDEV_QUEUED id=13765\n")
        self.remote_result()
        path = self.remote / "results" / "13765.json"
        record = client.read(path)
        record["mac"] = "invalid"
        path.write_text(json.dumps(record), encoding="utf-8")
        with patch.object(self.core, "run_ps", side_effect=AssertionError("must not resubmit")):
            result = client.reconcile(self.request)
        self.assertEqual(result["returncode"], 124)
        self.assertEqual(result["rows"], [])
        self.assertFalse((self.request / "late-result").exists())

    def test_unverified_cached_response_cannot_supply_terminal(self):
        self.archived("XDEV_QUEUED id=13765\n")
        client.write_new(self.request / "RESPONSE.json", {"status": "HTTP_RESPONSE", "response": {"success": True}})
        with patch.object(self.core, "run_ps", side_effect=AssertionError("must not resubmit")):
            result = client.reconcile(self.request)
        self.assertEqual(result["returncode"], 124)
        self.assertEqual(result["rows"], [])

    def test_cached_late_transport_queue_id_mismatch_is_rejected(self):
        self.archived("XDEV_QUEUED id=13765\n")
        self.remote_result()
        client.reconcile(self.request)
        path = self.request / "late-result" / "TRANSPORT.json"
        record = client.read(path)
        record["queue_id"] = 17
        path.write_text(json.dumps(record), encoding="utf-8")
        with patch.object(self.core, "run_ps", side_effect=AssertionError("must not resubmit")):
            with self.assertRaises(ValueError):
                client.reconcile(self.request)

    def test_cached_late_payload_must_match_signed_original(self):
        self.archived("XDEV_QUEUED id=13765\n")
        self.remote_result()
        client.reconcile(self.request)
        path = self.request / "late-result" / "TRANSPORT.json"
        record = client.read(path)
        record["stdout"] = 'XDEV_JSON {"status":"FORGED"}\n'
        record["rows"] = [{"status": "FORGED"}]
        path.write_text(json.dumps(record), encoding="utf-8")
        with patch.object(self.core, "run_ps", side_effect=AssertionError("must not resubmit")):
            with self.assertRaises(ValueError):
                client.reconcile(self.request)

    def test_empty_late_directory_recovers_original_signed_result(self):
        self.archived("XDEV_QUEUED id=13765\n")
        expected = self.remote_result()
        (self.request / "late-result").mkdir()
        with patch.object(self.core, "run_ps", side_effect=AssertionError("must not resubmit")):
            result = client.reconcile(self.request)
        self.assertEqual(result["rows"], [expected])
        self.assertEqual(client.read(self.request / "late-result" / "RESPONSE.json"), expected)

    def test_interruptions_after_each_published_part_resume_without_changing_prior_bytes(self):
        self.archived("XDEV_QUEUED id=13765\n")
        expected = self.remote_result()
        late = self.request / "late-result"
        publish = client.publish_cache_record
        for count in (1, 2, 3):
            with self.subTest(after_part=count):
                if late.exists():
                    for path in late.iterdir():
                        path.unlink()
                    late.rmdir()
                calls = []
                def interrupted(path, value):
                    publish(path, value)
                    calls.append(path.name)
                    if len(calls) == count:
                        raise KeyboardInterrupt("synthetic publication interruption")
                with patch.object(client, "publish_cache_record", side_effect=interrupted):
                    with self.assertRaises(KeyboardInterrupt):
                        client.reconcile(self.request)
                before = {p.name: p.read_bytes() for p in late.iterdir()}
                result = client.reconcile(self.request)
                self.assertEqual(result["rows"], [expected])
                self.assertEqual(before, {name: (late / name).read_bytes() for name in before})
                self.assertEqual(result, client.reconcile(self.request))

    def test_interrupted_temp_publication_exposes_no_partial_cache_record(self):
        self.archived("XDEV_QUEUED id=13765\n")
        expected = self.remote_result()
        with patch.object(client.os, "link", side_effect=KeyboardInterrupt("before atomic publication")):
            with self.assertRaises(KeyboardInterrupt):
                client.reconcile(self.request)
        self.assertEqual(list((self.request / "late-result").iterdir()), [])
        self.assertEqual(client.reconcile(self.request)["rows"], [expected])

    def test_malformed_signed_application_response_still_preserves_raw_bytes(self):
        self.archived("XDEV_QUEUED id=13765\n")
        self.remote_result()
        path = self.remote / "results" / "13765.json"
        record = client.read(path)
        record["out"] = base64.b64encode(b'XDEV_JSON {"incomplete":\n').decode()
        record["mac"] = self.core.wbagent.sign("res", 13765, record["rc"], record["out"], record["err"])
        path.write_text(json.dumps(record), encoding="utf-8")
        with self.assertRaises(json.JSONDecodeError):
            client.reconcile(self.request)
        raw = self.request / "late-result" / "RAW_TRANSPORT.json"
        self.assertEqual(client.read(raw)["stdout"], 'XDEV_JSON {"incomplete":\n')
        before = raw.read_bytes()
        with self.assertRaises(json.JSONDecodeError):
            client.reconcile(self.request)
        self.assertEqual(raw.read_bytes(), before)

    def test_two_terminal_observers_publish_same_terminal_without_collision(self):
        terminal = self.root / "jobs" / "job1" / "TERMINAL.json"
        terminal.parent.mkdir(parents=True)
        result = {"returncode": 0, "rows": [{"status": "HTTP_RESPONSE",
                  "response": {"success": True, "status": "complete"}}]}
        barrier = threading.Barrier(2, timeout=5)
        original = client.os.link
        failures, results = [], []
        def link(source, destination):
            if Path(destination) == terminal:
                barrier.wait()
            return original(source, destination)
        def observe():
            try:
                results.append(client.report(self.root, "result", result, "job1"))
            except BaseException as exc:
                failures.append(exc)
        with patch.object(client.os, "link", side_effect=link):
            threads = [threading.Thread(target=observe) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(8)
                self.assertFalse(thread.is_alive())
        self.assertEqual(failures, []); self.assertEqual(results, [0, 0])
        self.assertEqual(client.read(terminal), result["rows"][0])

    def test_partial_cache_mismatch_or_corruption_is_preserved_without_filling(self):
        self.archived("XDEV_QUEUED id=13765\n")
        self.remote_result()
        late = self.request / "late-result"
        late.mkdir()
        invalid = [b'{"queue_id":17}', b'{"incomplete":',
                   json.dumps({"queue_id": 13765, "returncode": 0, "stdout": "foreign", "stderr": ""}).encode()]
        for name in ("RAW_TRANSPORT.json", "TRANSPORT.json", "RESPONSE.json"):
            for raw in invalid:
                with self.subTest(name=name, raw=raw):
                    path = late / name
                    path.write_bytes(raw)
                    with self.assertRaises(ValueError):
                        client.reconcile(self.request)
                    self.assertEqual({p.name: p.read_bytes() for p in late.iterdir()}, {name: raw})
                    path.unlink()

    def test_two_observers_wait_for_complete_cache_and_return_identical_result(self):
        self.archived("XDEV_QUEUED id=13765\n")
        self.remote_result()
        entered, release, second_started = threading.Event(), threading.Event(), threading.Event()
        publish = client.publish_cache_record
        results, failures, published = [], [], []
        def delayed(path, value):
            published.append(path.name)
            if len(published) == 1:
                entered.set()
                if not release.wait(5):
                    raise RuntimeError("synthetic observer synchronization")
            publish(path, value)
        def observe(second=False):
            try:
                if second:
                    second_started.set()
                results.append(client.reconcile(self.request))
            except BaseException as exc:
                failures.append(exc)
        with patch.object(client, "publish_cache_record", side_effect=delayed):
            first = threading.Thread(target=observe)
            second = threading.Thread(target=observe, args=(True,))
            first.start()
            try:
                self.assertTrue(entered.wait(5))
                second.start()
                self.assertTrue(second_started.wait(5))
            finally:
                release.set()
                first.join(5)
                if second.ident is not None:
                    second.join(5)
        self.assertFalse(first.is_alive()); self.assertFalse(second.is_alive())
        self.assertEqual(failures, [])
        self.assertEqual(len(results), 2); self.assertEqual(results[0], results[1])
        self.assertEqual(published, ["RAW_TRANSPORT.json", "TRANSPORT.json", "RESPONSE.json"])

    def test_original_partial_success_completes_without_creating_second_archive(self):
        self.archived("XDEV_QUEUED id=13765\n")
        expected = self.remote_result()
        record = self.core.wbagent.read_result(13765)
        raw = {"queue_id": 13765, "returncode": 0, "stdout": base64.b64decode(record["out"]).decode(),
               "stderr": "", "elapsed_seconds": 1.5, "at_utc": "original"}
        client.write_new(self.request / "RAW_TRANSPORT.json", raw)
        before = (self.request / "RAW_TRANSPORT.json").read_bytes()
        result = client.reconcile(self.request)
        self.assertEqual(result["rows"], [expected])
        self.assertEqual(before, (self.request / "RAW_TRANSPORT.json").read_bytes())
        self.assertFalse((self.request / "late-result").exists())

    def test_two_existing_response_archives_are_refused_without_changes(self):
        self.archived("XDEV_QUEUED id=13765\n")
        expected = self.remote_result()
        client.reconcile(self.request)
        client.write_new(self.request / "RESPONSE.json", expected)
        before = {str(p): p.read_bytes() for p in self.request.rglob("*.json")}
        with self.assertRaisesRegex(ValueError, "ambiguous original response"):
            client.reconcile(self.request)
        self.assertEqual(before, {str(p): p.read_bytes() for p in self.request.rglob("*.json")})

    def test_wait_receipt_preserved_and_invoke_result_uses_observers_archive(self):
        self.archived("XDEV_QUEUED id=13765\n")
        client.save_response(self.request, 124, "", "", 13765, 5.0)
        before = {p.name: p.read_bytes() for p in self.request.glob("*.json")}
        self.remote_result()
        result = client.reconcile(self.request)
        repeated = client.save_response(self.request, result["returncode"], result["stdout"],
                                        result["stderr"], result["queue_id"], 9.0)
        self.assertEqual(repeated, result)
        self.assertEqual(before, {name: (self.request / name).read_bytes() for name in before})
        self.assertFalse((self.request / "RESPONSE.json").exists())

    def test_cli_two_processes_read_same_recovered_result_without_resubmission(self):
        self.archived("XDEV_QUEUED id=13765\n")
        self.remote_result()
        state = self.root / "state"
        requests = state / "requests"
        requests.mkdir(parents=True)
        self.request.rename(requests / "r1")
        self.request = requests / "r1"
        jobs = state / "jobs" / "job1"
        jobs.mkdir(parents=True)
        client.write_new(self.request / "INTENT.json", {"job_id": "job1"})
        result_path = self.remote / "results" / "13765.json"
        record = client.read(result_path)
        row = {"status": "HTTP_RESPONSE", "response": {"success": True, "status": "complete"}}
        record["out"] = base64.b64encode(("XDEV_JSON " + json.dumps(row) + "\n").encode()).decode()
        record["mac"] = self.core.wbagent.sign("res", 13765, record["rc"], record["out"], record["err"])
        result_path.write_text(json.dumps(record), encoding="utf-8")
        (self.request / "late-result").mkdir()
        env = {**os.environ, "XDEV_CONFIG": str(self.root / "config.json"), "PYTHONDONTWRITEBYTECODE": "1"}
        argv = [sys.executable, "-B", str(Path(client.__file__).with_name("xdev.py")),
                "rstudio", "result", "--state", str(state), "--request-id", "r1"]
        processes = [subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env) for _ in range(2)]
        try:
            for process in processes:
                stdout, stderr = process.communicate(timeout=15)
                self.assertEqual(process.returncode, 0, stderr.decode())
                self.assertIn(b"XDEV_RSTUDIO complete", stdout)
        finally:
            for process in processes:
                if process.poll() is None:
                    process.kill(); process.wait()
        self.assertFalse((self.remote / "queue").exists())
        self.assertEqual(client.read(jobs / "TERMINAL.json"), row)

    def test_invoke_callback_persists_original_id_before_wait(self):
        def transport(*args, on_queued=None, **kwargs):
            self.assertIsNotNone(on_queued)
            on_queued(13765)
            self.assertEqual(client.read(self.request / "QUEUE.json")["job_id"], 13765)
            return 124, "", "", 13765
        with patch.object(self.core, "run_ps", side_effect=transport) as submit:
            result = client.invoke(self.request, "# synthetic", 1, 1)
        self.assertEqual(submit.call_count, 1)
        self.assertEqual(result["queue_id"], 13765)

    def bind_fixture(self, *, rc=0):
        state = self.root / "state"
        self.request = state / "requests" / "bind"
        self.request.mkdir(parents=True)
        binding = {"binding_id": "b1", "session_name": "study", "r_pid": 101,
                   "rstudio_pid": 100, "port": 8787}
        identity = {"r_birth_utc": "2026-11-02T00:00:00Z", "identity_seconds": 0.4}
        client.write_new(state / "BIND_INTENT.json", binding)
        self.archived("XDEV_QUEUED id=13765\n")
        self.remote_result(row={"status": "BOUND", "identity": identity}, rc=rc)
        args = argparse.Namespace(action="result", state=str(state), request_id="bind",
                                  http_timeout=25, wait=0)
        return args, state / "BINDING.json", {**binding, **identity}

    def test_failed_signed_bind_never_activates_binding(self):
        args, path, _ = self.bind_fixture(rc=3)
        self.assertEqual(client.run(args), 3)
        self.assertFalse(path.exists())

    def test_recovered_bind_refuses_conflicting_existing_binding(self):
        args, path, expected = self.bind_fixture()
        client.write_new(path, {**expected, "binding_id": "other"})
        before = path.read_bytes()
        with self.assertRaises(ValueError):
            client.run(args)
        self.assertEqual(path.read_bytes(), before)

    def test_two_collectors_can_activate_same_signed_bind(self):
        args, path, expected = self.bind_fixture()
        original = client.reconcile
        joined = threading.Barrier(2, timeout=10)
        def reconcile(directory):
            result = original(directory)
            joined.wait()
            return result
        from concurrent.futures import ThreadPoolExecutor
        with patch.object(client, "reconcile", side_effect=reconcile), ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(client.run, args) for _ in range(2)]
            self.assertEqual([f.result(timeout=15) for f in futures], [0, 0])
        self.assertEqual(client.read(path), expected)
        self.assertFalse((self.remote / "queue").exists())

    def test_signed_response_preserves_nested_boolean_types(self):
        for index, success in enumerate((True, False), start=1):
            queue_id = 13765 + index
            self.request = self.root / str(queue_id)
            self.request.mkdir()
            self.archived(f"XDEV_QUEUED id={queue_id}\n", queue_id)
            self.remote_result(queue_id, row={"status": "HTTP_RESPONSE",
                               "response": {"status": "complete", "success": success}})
            client.reconcile(self.request)
            late = self.request / "late-result"
            for name in ("RESPONSE.json", "TRANSPORT.json", "RAW_TRANSPORT.json"):
                with self.subTest(success=success, name=name):
                    path = late / name
                    before = path.read_bytes()
                    changed = json.loads(before)
                    if name == "RAW_TRANSPORT.json":
                        changed["returncode"] = False
                    else:
                        row = changed if name == "RESPONSE.json" else changed["rows"][0]
                        row["response"]["success"] = int(success)
                    path.write_text(json.dumps(changed), encoding="utf-8")
                    with self.assertRaises(ValueError):
                        client.reconcile(self.request)
                    self.assertEqual(client.read(path), changed)
                    path.write_bytes(before)

    def test_atomic_publication_rejects_existing_numeric_substitute(self):
        path = self.root / "record.json"
        client.write_new(path, {"values": [0, 1]})
        before = path.read_bytes()
        with self.assertRaises(ValueError):
            client.publish_cache_record(path, {"values": [False, True]})
        self.assertEqual(path.read_bytes(), before)

    def test_terminal_correlates_job_and_outcome_across_distinct_polls(self):
        path = self.root / "jobs" / "job1" / "TERMINAL.json"
        path.parent.mkdir(parents=True)
        response = {"job_id": "job1", "status": "complete", "output": "old", "success": True}
        def report(request_id, response):
            row = {"status": "HTTP_RESPONSE", "request_id": request_id, "response": response}
            return client.report(self.root, "result", {"returncode": 0, "rows": [row]}, "job1")
        self.assertEqual(report("poll1", response), 0)
        before = path.read_bytes()
        self.assertEqual(report("poll2", response), 0)
        for field, different in (("job_id", "job2"), ("output", "new"), ("success", 1)):
            with self.subTest(field=field):
                with self.assertRaises(ValueError):
                    report("poll3", {**response, field: different})
        self.assertEqual(path.read_bytes(), before)

    def test_original_queue_marker_survives_interrupted_receipt_encoding(self):
        expected = self.remote_result()
        def transport(*args, on_queued, **kwargs):
            on_queued(13765)
            self.fail("injected receipt interruption did not fire")
        def interrupted(value, stream, **kwargs):
            stream.write('{"job_id":')
            stream.flush()
            raise KeyboardInterrupt("interrupted during receipt encoding")
        with patch.object(self.core, "run_ps", side_effect=transport) as submit:
            with patch.object(client.json, "dump", side_effect=interrupted):
                with self.assertRaises(KeyboardInterrupt):
                    client.invoke(self.request, "# fixture", 1, 1)
            self.assertFalse((self.request / "QUEUE.json").exists())
            self.assertEqual(client.reconcile(self.request)["rows"], [expected])
            submit.assert_called_once()

    def test_invoke_rejects_returned_id_disagreement(self):
        def transport(*args, on_queued=None, **kwargs):
            on_queued(13765)
            return 124, "", "", 17
        with patch.object(self.core, "run_ps", side_effect=transport) as submit:
            with self.assertRaises(ValueError):
                client.invoke(self.request, "# synthetic", 1, 1)
        self.assertEqual(submit.call_count, 1)
        self.assertEqual(client.read(self.request / "QUEUE.json")["job_id"], 13765)
        self.assertFalse((self.request / "RESPONSE.json").exists())

    def test_invoke_without_callback_cannot_claim_stderr_or_returned_number(self):
        def transport(*args, on_queued=None, **kwargs):
            return 124, "", "XDEV_QUEUED id=13765\n", 13765
        with patch.object(self.core, "run_ps", side_effect=transport) as submit:
            with self.assertRaises(ValueError):
                client.invoke(self.request, "# synthetic", 1, 1)
        self.assertEqual(submit.call_count, 1)
        self.assertFalse((self.request / "QUEUE.json").exists())

    def test_interrupted_callback_submission_reconciles_without_second_run(self):
        def transport(*args, on_queued=None, **kwargs):
            on_queued(13765)
            raise TimeoutError("interrupted after enqueue")
        with patch.object(self.core, "run_ps", side_effect=transport) as submit:
            with self.assertRaises(TimeoutError):
                client.invoke(self.request, "# synthetic", 1, 1)
            for _ in range(2):
                result = client.reconcile(self.request)
                self.assertEqual(result["returncode"], 124)
                self.assertEqual(result["queue_id"], 13765)
            self.assertEqual(submit.call_count, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
