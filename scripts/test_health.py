"""离线核健康判断：历史缺回执不冒充在线，检查不改变原队列。"""
import contextlib
import importlib.util
import io
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch


class HealthTests(unittest.TestCase):
    NOW = 1800000000.0

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "queue").mkdir()
        (self.root / "results").mkdir()
        core = types.ModuleType("xdev_core")
        core.CFG = {"port": 18092}
        core.HERE = Path(__file__).resolve().parent
        core.STATE = self.root
        spec = importlib.util.spec_from_file_location("health_under_test", core.HERE / "xdev_health.py")
        self.client = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"xdev_core": core}):
            spec.loader.exec_module(self.client)

    def state(self, age=5, cursor=11, jobs=(10, 12, 13), dispatched=(10, 12), completed=()):
        (self.root / "last_seen").write_text(f"{self.NOW - age} after={cursor} peer=192.0.2.30\n", encoding="utf-8")
        for job in jobs:
            (self.root / "queue" / f"{job}.json").write_text('{}\n', encoding="utf-8")
        for job in completed:
            (self.root / "results" / f"{job}.json").write_text('{"rc":0}\n', encoding="utf-8")
        (self.root / "server.log").write_text("".join(f"2000-01-01T00:00:00Z DISPATCH id={job}\n" for job in dispatched), encoding="utf-8")

    def call(self, pids=("123",)):
        before = {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        output = io.StringIO()
        with patch.object(self.client, "_server_pids", return_value=list(pids)), \
                patch.object(self.client.time, "time", return_value=self.NOW), \
                contextlib.redirect_stdout(output):
            rc = self.client.health()
        after = {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        self.assertEqual(after, before, "health must preserve original queue, receipts, and cursor")
        return rc, output.getvalue()

    def test_stale_historical_dispatch_cannot_report_online(self):
        self.state(age=7200, jobs=(10,), dispatched=(10,))
        rc, out = self.call()
        self.assertEqual(rc, 3)
        self.assertIn("historical_unknown [10]", out)
        self.assertNotIn("XDEV_HEALTH OK", out)

    def test_stale_current_dispatch_is_unconfirmed_not_online(self):
        self.state(age=120)
        rc, out = self.call()
        self.assertEqual(rc, 3)
        self.assertIn("dispatched_unconfirmed [12]", out)
        self.assertIn("do not resubmit", out)

    def test_fresh_poll_classifies_history_current_and_waiting(self):
        self.state()
        rc, out = self.call()
        self.assertEqual(rc, 0)
        for marker in ("historical_unknown [10]", "dispatched_unconfirmed [12]", "waiting [13]"):
            self.assertIn(marker, out)
        self.assertNotIn("agent busy with a job", out)
        self.assertIn("does not prove background jobs are idle", out)

    def test_completed_receipt_is_excluded_from_unknown(self):
        self.state(completed=(10, 12))
        rc, out = self.call()
        self.assertEqual(rc, 0)
        self.assertIn("dispatched_unconfirmed -, waiting [13], historical_unknown -", out)

    def test_missing_or_partial_timestamp_fails_closed(self):
        self.state()
        for value in (None, "", "invalid after=11", "nan after=11", "inf after=11"):
            with self.subTest(value=value):
                seen = self.root / "last_seen"
                if value is None:
                    seen.unlink(missing_ok=True)
                else:
                    seen.write_text(value, encoding="utf-8")
                rc, out = self.call()
                self.assertEqual(rc, 3)
                self.assertIn("AGENT_STALE", out)

    def test_future_timestamp_is_not_fresh(self):
        self.state(age=-60)
        self.assertEqual(self.call()[0], 3)

    def test_legacy_poll_without_cursor_does_not_guess_history(self):
        self.state()
        (self.root / "last_seen").write_text(f"{self.NOW} peer=192.0.2.30\n", encoding="utf-8")
        rc, out = self.call()
        self.assertEqual(rc, 0)
        self.assertIn("historical_unknown -", out)
        self.assertIn("dispatched_unconfirmed [10, 12]", out)

    def test_server_down_takes_precedence_over_fresh_poll(self):
        self.state()
        rc, out = self.call(pids=())
        self.assertEqual(rc, 2)
        self.assertIn("SERVER_DOWN", out)

    def test_process_inspection_failure_never_means_server_down_or_starts_duplicate(self):
        self.state()
        for failure in (PermissionError("denied"), OSError("unavailable")):
            with self.subTest(failure=failure), patch.object(self.client.subprocess, "run", side_effect=failure), \
                    patch.object(self.client.subprocess, "Popen") as launch, \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(self.client.health(), 3)
                self.assertEqual(self.client.serve(), 3)
                self.assertIn("process_unverified", out.getvalue())
                self.assertNotIn("SERVER_DOWN", out.getvalue())
                launch.assert_not_called()

    def test_nonzero_ps_exit_is_unverified(self):
        with patch.object(self.client.subprocess, "run", return_value=types.SimpleNamespace(returncode=1, stdout="")):
            with self.assertRaises(self.client.ProcessUnverified):
                self.client._server_pids()

    def test_explicit_inflight_before_cursor_is_not_historical(self):
        self.state()
        with (self.root / "last_seen").open("a") as stream:
            stream.write(" inflight=10,12\n")
        rc, out = self.call()
        self.assertEqual(rc, 0)
        self.assertIn("reported_unconfirmed [10, 12]", out)
        self.assertIn("historical_unknown -", out)

    def test_health_surfaces_failed_rendezvous_proxy_without_claiming_windows_offline(self):
        self.state(age=1200)
        with (self.root / "server.log").open("a", encoding="utf-8") as stream:
            stream.write(
                "2026-12-18T06:00:00Z SERVE 0.0.0.0:18092 ttl=86400\n"
                "2026-12-18T06:31:55Z RENDEZVOUS http://192.0.2.10:18092 ts=1797575515 rc=1 "
                "proxyconnect tcp: dial tcp 127.0.0.1:51056: connect: connection refused\n"
            )
        rc_stale, out_stale = self.call(pids=("123",))
        self.assertEqual(rc_stale, 3)
        self.assertIn("rendezvous: FAILED rc=1", out_stale)
        self.assertIn("misreporting Windows offline", out_stale)
        rc_down, out_down = self.call(pids=())
        self.assertEqual(rc_down, 2)
        self.assertIn("rendezvous: FAILED rc=1", out_down)

    def test_serve_merges_tailscale_and_loopback_into_no_proxy(self):
        self.client.CFG["serve_args"] = ["--port", "18092"]
        env = self.client._merge_no_proxy({"NO_PROXY": "example.invalid,127.0.0.1"})
        for item in ("example.invalid", "127.0.0.1", "localhost", "::1", "100.64.0.0/10"):
            self.assertIn(item, env["NO_PROXY"].split(","))
        self.assertEqual(env["NO_PROXY"], env["no_proxy"])

    def test_serve_refuses_dead_loopback_proxy_before_spawning_daemon(self):
        import socket
        self.client.CFG["serve_args"] = ["--port", "18092"]
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        closed_port = sock.getsockname()[1]
        sock.close()
        output = io.StringIO()
        with patch.object(self.client, "_server_pids", return_value=[]), \
                patch.dict(self.client.os.environ, {"HTTPS_PROXY": f"http://127.0.0.1:{closed_port}"}, clear=False), \
                patch.object(self.client.subprocess, "Popen") as launch, \
                contextlib.redirect_stdout(output):
            rc = self.client.serve()
        self.assertEqual(rc, 2)
        self.assertIn("XDEV_SERVE_REFUSED dead local proxy", output.getvalue())
        launch.assert_not_called()

    def test_serve_restart_stale_rendezvous_heals_failed_proxy_server_only(self):
        self.client.CFG["serve_args"] = ["--port", "18092"]
        self.state(age=600)
        (self.root / "server.log").write_text(
            "2026-12-18T06:00:00Z SERVE 0.0.0.0:18092 ttl=86400\n"
            "2026-12-18T06:10:00Z RENDEZVOUS http://192.0.2.10:18092 ts=1797575000 rc=1 proxyconnect refused\n",
            encoding="utf-8",
        )
        fake_proc = types.SimpleNamespace(pid=999, returncode=None, poll=lambda: None)
        pid_calls = [["456"], []]
        output = io.StringIO()
        with patch.object(self.client, "_server_pids", side_effect=lambda: pid_calls.pop(0) if pid_calls else []), \
                patch.object(self.client, "_check_local_proxy_reachable", return_value=None), \
                patch.object(self.client.os, "kill") as killer, \
                patch.object(self.client.time, "sleep"), \
                patch.object(self.client.time, "time", return_value=self.NOW), \
                patch.object(self.client.subprocess, "Popen", return_value=fake_proc) as launch, \
                contextlib.redirect_stdout(output):
            rc = self.client.serve(restart_stale_rendezvous=True)
        self.assertEqual(rc, 0)
        killer.assert_called_once_with(456, self.client.signal.SIGTERM)
        launch.assert_called_once()
        self.assertIn("XDEV_SERVE started pid 999", output.getvalue())

        # Healthy RENDEZVOUS rc=0 server must NOT be restarted even if polling is stale
        (self.root / "server.log").write_text(
            "2026-12-18T06:00:00Z SERVE 0.0.0.0:18092 ttl=86400\n"
            "2026-12-18T06:10:00Z RENDEZVOUS http://192.0.2.10:18092 ts=1797575000 rc=0 \n",
            encoding="utf-8",
        )
        output2 = io.StringIO()
        with patch.object(self.client, "_server_pids", return_value=["456"]), \
                patch.object(self.client.os, "kill") as killer2, \
                patch.object(self.client.time, "time", return_value=self.NOW), \
                patch.object(self.client.subprocess, "Popen") as launch2, \
                contextlib.redirect_stdout(output2):
            rc2 = self.client.serve(restart_stale_rendezvous=True)
        self.assertEqual(rc2, 3)
        killer2.assert_not_called()
        launch2.assert_not_called()
        self.assertIn("XDEV_SERVE already running", output2.getvalue())


if __name__ == "__main__":
    unittest.main(verbosity=2)
