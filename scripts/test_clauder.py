"""检查真实请求边界：重复提交、未知结果、终态复用和完整 UTF-8 载荷。"""

import argparse
import base64
import json
import os
from pathlib import Path
import re
import tempfile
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

    def test_complete_poll_is_cached_before_next_poll(self):
        with patch.object(client, "invoke", return_value=self.result()):
            client.run(self.args())
        with patch.object(client, "invoke", return_value=self.result("complete", output="done")) as transport:
            self.assertEqual(client.run(self.args("poll", request_id="poll1")), 0)
            self.assertEqual(client.run(self.args("poll", request_id="poll2")), 0)
            self.assertEqual(transport.call_count, 1)

    def test_failed_async_is_not_success_or_resubmitted(self):
        result = {"returncode": 0, "rows": [{"status": "HTTP_RESPONSE",
                  "response": {"status": "complete", "success": False, "error": "model failed"}}]}
        with patch.object(client, "invoke", return_value=self.result()):
            client.run(self.args())
        with patch.object(client, "invoke", return_value=result) as transport:
            self.assertEqual(client.run(self.args("poll", request_id="poll1")), 3)
            self.assertEqual(client.run(self.args("poll", request_id="poll2")), 3)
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

    def remote_result(self, queue_id=13765):
        row = {"status": "HTTP_RESPONSE", "response": {"success": True, "status": "submitted"}}
        output = "XDEV_JSON " + json.dumps(row) + "\n"
        record = {"id": queue_id, "rc": 0, "out": base64.b64encode(output.encode()).decode(), "err": ""}
        record["mac"] = self.core.wbagent.sign("res", queue_id, record["rc"], record["out"], record["err"])
        client.write_new(self.remote / "results" / f"{queue_id}.json", record)
        return row

    def assert_rejected_without_replay(self):
        with patch.object(self.core, "run_ps", side_effect=AssertionError("must not resubmit")) as submit:
            with self.assertRaises((ValueError, FileNotFoundError)):
                client.reconcile(self.request)
            submit.assert_not_called()
        self.assertFalse((self.request / "late-result").exists())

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
