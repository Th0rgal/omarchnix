"""Queue parsing and lock-gated dispatch regression tests."""
import importlib.util
import json
import os
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("sync", Path(__file__).with_name("orb-agent-sync.py"))
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)


class PendingTests(unittest.TestCase):
    def setUp(self):
        self.item = dict(kind="secret", id="request-1", tier="read", target="KEY",
                         risk="routine", reason="needed", digest="abc", request={})

    def test_queue_contract(self):
        self.assertEqual(sync.pending_items({"items": [self.item]})[0]["id"], "request-1")
        for invalid in ({}, {"items": None}, {"items": [self.item, self.item]},
                        {"items": [dict(self.item, digest=None)]},
                        {"items": [dict(self.item, kind="unknown")]}):
            with self.assertRaises(ValueError):
                sync.pending_items(invalid)

    def test_locked_never_queries_or_approves(self):
        with patch.object(sync, "approvals_unlocked", return_value=False), patch.object(sync, "locald_rpc") as rpc:
            self.assertEqual(sync.cmd_pending_update([]), 0)
            self.assertEqual(sync.cmd_pending_approve(["secret", "request-1", "abc"]), 1)
            rpc.assert_not_called()

    def test_changed_request_and_lock_during_read_refuse(self):
        for digest, states in (("old", [True, True]), ("abc", [True, False])):
            with patch.object(sync, "approvals_unlocked", side_effect=states), \
                 patch.object(sync, "locald_rpc", return_value={"items": [self.item]}) as rpc, \
                 patch.object(sync, "send_notification"):
                self.assertEqual(sync.cmd_pending_approve(["secret", "request-1", digest]), 1)
                rpc.assert_called_once_with("pending_requests_list", {})

    def test_approve_exact_contract_and_server_result(self):
        with patch.object(sync, "approvals_unlocked", return_value=True), \
             patch.object(sync, "locald_rpc", side_effect=[{"items": [self.item]}, {"state": "approved"}]) as rpc, \
             patch.object(sync, "cmd_pending_update"), patch("builtins.print") as output:
            self.assertEqual(sync.cmd_pending_approve(["secret", "request-1", "abc"]), 0)
            self.assertEqual(rpc.call_args.args, ("pending_requests_approve", {
                "kind": "secret", "id": "request-1", "expected_digest": "abc"}))
            self.assertEqual(json.loads(output.call_args.args[0]), {"state": "approved"})

    def test_failed_refresh_does_not_clear_queue(self):
        with patch.object(sync, "approvals_unlocked", return_value=True), \
             patch.object(sync, "locald_rpc", side_effect=RuntimeError()), patch.object(sync, "notification_rpc") as notify:
            self.assertEqual(sync.cmd_pending_update([]), 1)
            notify.assert_not_called()

    def test_scope_is_present_without_secret_contents(self):
        item = dict(self.item, request={"project_id": "source", "target_project_id": "dest",
                    "ttl_hours": 24, "all_projects": True, "value": "never-display"})
        detail = sync.pending_items({"items": [item]})[0]["detail"]
        for expected in ("project_id: source", "target_project_id: dest", "ttl_hours: 24", "all_projects: True"):
            self.assertIn(expected, detail)
        self.assertNotIn("never-display", detail)

    def test_core_bug_guards_keep_cards_but_refuse_dispatch(self):
        blocked = [dict(self.item, tier=tier) for tier in ("write", "delete", "move", "unknown")]
        for units in (["first", "second"], "first", None, {}, 1):
            blocked.append(dict(self.item, kind="privilege", request={"allowed_units": units}))
        for item in blocked:
            with self.subTest(item=item):
                projected = sync.pending_items({"items": [item]})
                self.assertEqual(len(projected), 1)
                self.assertFalse(projected[0]["canApprove"])
                if "allowed_units" in item["request"]:
                    self.assertIn("allowed_units: " + json.dumps(item["request"]["allowed_units"]), projected[0]["detail"])
                with patch.object(sync, "approvals_unlocked", return_value=True), \
                     patch.object(sync, "locald_rpc", return_value={"items": [item]}) as rpc, \
                     patch.object(sync, "send_notification"):
                    self.assertEqual(sync.cmd_pending_approve([item["kind"], item["id"], item["digest"]]), 1)
                    rpc.assert_called_once_with("pending_requests_list", {})
        for request in ({}, {"allowed_units": []}, {"allowed_units": ["single"]}):
            item = dict(self.item, kind="privilege", request=request)
            self.assertTrue(sync.pending_items({"items": [item]})[0]["canApprove"])

    def test_open_orb_is_lock_gated(self):
        with patch.object(sync, "approvals_unlocked", return_value=False), \
             patch.object(sync, "focus_or_spawn_orb") as launch:
            self.assertEqual(sync.main(["pending-open"]), 1)
            launch.assert_not_called()

    def test_locald_stale_digest_error_is_not_retried(self):
        with patch.object(sync, "approvals_unlocked", return_value=True), \
             patch.object(sync, "locald_rpc", side_effect=[{"items": [self.item]}, RuntimeError("stale digest")]) as rpc, \
             patch.object(sync, "send_notification"), patch("builtins.print") as output:
            self.assertEqual(sync.cmd_pending_approve(["secret", "request-1", "abc"]), 1)
            self.assertEqual(rpc.call_count, 2)
            output.assert_not_called()

    def test_http_rpc_wire_and_private_discovery(self):
        received = []
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                received.append((self.path, self.headers.get("X-Orb-Token"),
                                 json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"result":{"items":[]}}')

        with HTTPServer(("127.0.0.1", 0), Handler) as server, tempfile.TemporaryDirectory() as directory:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                with patch.dict(os.environ, XDG_RUNTIME_DIR=directory):
                    path = Path(directory) / "orb-locald.json"
                    path.write_text(json.dumps({"port": server.server_port, "token": "x" * 32}))
                    path.chmod(0o644)
                    with self.assertRaises(RuntimeError):
                        sync.locald_rpc("pending_requests_list", {})
                    path.chmod(0o600)
                    self.assertEqual(sync.locald_rpc("pending_requests_list", {}), {"items": []})
                    path.unlink()
                    path.symlink_to("missing")
                    with self.assertRaises(OSError):
                        sync.locald_rpc("pending_requests_list", {})
            finally:
                server.shutdown()
                thread.join()
        self.assertEqual(received, [("/__orb_rpc", "x" * 32,
                                    {"command": "pending_requests_list", "args": {}})])

    def test_decision_countdown_formatting(self):
        self.assertEqual(
            sync.format_decision_countdown(True, "pause", 1252, now_epoch=1000),
            "4m12s → auto: pause",
        )
        self.assertEqual(
            sync.format_decision_countdown(True, "retry", 1045, now_epoch=1000),
            "45s → auto: retry",
        )
        self.assertEqual(
            sync.format_decision_countdown(True, "retry", 1000, now_epoch=1000),
            "0s → auto: retry",
        )
        self.assertEqual(
            sync.format_decision_countdown(True, "retry", 950, now_epoch=1000),
            "0s → auto: retry",
        )
        self.assertEqual(
            sync.format_decision_countdown(True, "continue", 4661, now_epoch=1000),
            "1h01m01s → auto: continue",
        )
        # Non-reversible decisions always show blocked, never an autonomous countdown.
        self.assertEqual(
            sync.format_decision_countdown(False, "deploy", 1252, now_epoch=1000),
            "Needs you · blocked",
        )
        self.assertEqual(
            sync.format_decision_countdown(False, "deploy", 900, now_epoch=1000),
            "Needs you · blocked",
        )

    def test_decision_and_needs_you_queue_projection(self):
        rev_decision = {
            "kind": "decision",
            "id": "dec-rev-1",
            "mission_id": "mission-42",
            "requester_label": "Build Agent",
            "question": "Retry flaky integration test?",
            "options": ["retry", "pause"],
            "default_choice": "pause",
            "reversible": True,
            "due_epoch": 1252,
            "digest": "d1" * 32,
        }
        irrev_decision = {
            "kind": "decision",
            "id": "dec-irrev-1",
            "mission_id": "mission-99",
            "question": "Drop staging database?",
            "options": ["drop", "abort"],
            "default_choice": "abort",
            "reversible": False,
            "due_epoch": 1252,
        }
        blocker_needs_you = {
            "kind": "needs_you",
            "id": "ny-1",
            "mission_id": "mission-7",
            "status": "awaiting_user",
            "summary": "Should I target staging or prod?",
            "requester_label": "Deploy Agent",
        }
        noisy_completed = {
            "kind": "needs_you",
            "id": "ny-noise",
            "mission_id": "mission-8",
            "status": "awaiting_user",
            "summary": "Finished refactoring tests.",
        }
        projected = sync.pending_items(
            {"items": [rev_decision, irrev_decision, blocker_needs_you, noisy_completed]},
            now_epoch=1000,
        )
        self.assertEqual([i["id"] for i in projected], ["dec-rev-1", "dec-irrev-1", "ny-1"])
        self.assertEqual(projected[0]["countdownText"], "4m12s → auto: pause")
        self.assertTrue(projected[0]["reversible"])
        self.assertTrue(projected[0]["canProceedNow"])
        self.assertFalse(projected[0]["canApprove"])
        self.assertEqual(projected[1]["countdownText"], "Needs you · blocked")
        self.assertFalse(projected[1]["reversible"])
        self.assertFalse(projected[1]["canProceedNow"])
        self.assertEqual(projected[2]["countdownText"], "Needs you · blocked")
        self.assertFalse(projected[2]["canProceedNow"])

        # Malformed decisions raise ValueError.
        for bad in (
            dict(rev_decision, options=[]),
            dict(rev_decision, options=["retry", "retry"]),
            dict(rev_decision, default_choice="unoffered"),
            dict(rev_decision, question="   "),
            dict(rev_decision, reversible="yes"),
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    sync.pending_items({"items": [bad]})

    def test_non_reversible_guard_blocks_proceed_now_but_allows_explicit_choice(self):
        irrev = {
            "kind": "decision",
            "id": "dec-irrev",
            "mission_id": "mission-99",
            "question": "Publish crate?",
            "options": ["publish", "cancel"],
            "default_choice": "cancel",
            "reversible": False,
            "due_epoch": 100,
            "digest": "a" * 64,
        }
        rev = {
            "kind": "decision",
            "id": "dec-rev",
            "mission_id": "mission-42",
            "question": "Retry build?",
            "options": ["retry", "pause"],
            "default_choice": "pause",
            "reversible": True,
            "due_epoch": 9999999999,
            "digest": "b" * 64,
        }

        # Non-reversible: "Let agent proceed now" MUST fail closed before mutating RPC.
        with patch.object(sync, "approvals_unlocked", return_value=True), \
             patch.object(sync, "locald_rpc", return_value={"items": [irrev]}) as rpc, \
             patch.object(sync, "send_notification"):
            self.assertEqual(sync.cmd_pending_proceed(["dec-irrev", "a" * 64]), 1)
            rpc.assert_called_once_with("pending_requests_list", {})

        # Non-reversible: explicit offered choice succeeds even after due_epoch.
        with patch.object(sync, "approvals_unlocked", return_value=True), \
             patch.object(sync, "locald_rpc", side_effect=[{"items": [irrev]}, {"state": "answered", "choice": "cancel"}]) as rpc, \
             patch.object(sync, "cmd_pending_update"), patch("builtins.print") as output:
            self.assertEqual(sync.cmd_pending_decide(["dec-irrev", "cancel", "a" * 64]), 0)
            self.assertEqual(rpc.call_args.args, ("pending_decision_answer", {
                "id": "dec-irrev", "choice": "cancel", "expected_digest": "a" * 64, "mission_id": "mission-99",
            }))
            self.assertEqual(json.loads(output.call_args.args[0])["choice"], "cancel")

        # Reversible: "Let agent proceed now" dispatches default_choice with proceed_now=True.
        with patch.object(sync, "approvals_unlocked", return_value=True), \
             patch.object(sync, "locald_rpc", side_effect=[{"items": [rev]}, {"state": "answered", "choice": "pause"}]) as rpc, \
             patch.object(sync, "cmd_pending_update"), patch("builtins.print"):
            self.assertEqual(sync.cmd_pending_proceed(["dec-rev", "b" * 64]), 0)
            self.assertEqual(rpc.call_args.args, ("pending_decision_answer", {
                "id": "dec-rev", "choice": "pause", "proceed_now": True,
                "expected_digest": "b" * 64, "mission_id": "mission-42",
            }))

        # Reversible: unoffered option and past-deadline answer are rejected before mutation.
        expired_rev = dict(rev, due_epoch=100)
        with patch.object(sync, "approvals_unlocked", return_value=True), \
             patch.object(sync, "locald_rpc", return_value={"items": [rev]}) as rpc, \
             patch.object(sync, "send_notification"):
            self.assertEqual(sync.cmd_pending_decide(["dec-rev", "not-offered", "b" * 64]), 1)
            rpc.assert_called_once_with("pending_requests_list", {})
        with patch.object(sync, "approvals_unlocked", return_value=True), \
             patch.object(sync, "locald_rpc", return_value={"items": [expired_rev]}) as rpc, \
             patch.object(sync, "send_notification"):
            self.assertEqual(sync.cmd_pending_decide(["dec-rev", "retry", "b" * 64]), 1)
            rpc.assert_called_once_with("pending_requests_list", {})

    def test_focus_afk_toggle_and_lockscreen_guard(self):
        # Locked session refuses decision-mode reads and toggles without touching locald.
        with patch.object(sync, "approvals_unlocked", return_value=False), \
             patch.object(sync, "locald_rpc") as rpc:
            self.assertEqual(sync.cmd_decision_mode(["toggle"]), 1)
            self.assertEqual(sync.cmd_decision_mode(["afk"]), 1)
            self.assertEqual(sync.cmd_decision_mode(["get"]), 1)
            self.assertEqual(sync.cmd_pending_decide(["dec-1", "retry"]), 1)
            self.assertEqual(sync.cmd_pending_proceed(["dec-1"]), 1)
            rpc.assert_not_called()

        # Toggle from Focus (300s) -> AFK (0s).
        with tempfile.TemporaryDirectory() as tmpdir, \
             patch.dict(os.environ, XDG_STATE_HOME=tmpdir), \
             patch.object(sync, "approvals_unlocked", return_value=True), \
             patch.object(sync, "locald_rpc", side_effect=[
                 {"decisionAutoMode": "focus", "decisionTimeoutSeconds": 300},
                 {"decisionAutoMode": "afk", "decisionTimeoutSeconds": 0},
             ]) as rpc, \
             patch.object(sync, "notification_rpc") as notify, \
             patch.object(sync, "cmd_pending_update") as refresh, \
             patch("builtins.print") as output:
            self.assertEqual(sync.cmd_decision_mode(["toggle"]), 0)
            self.assertEqual(rpc.call_args_list[0].args, ("decision_mode_get", {}))
            self.assertEqual(rpc.call_args_list[1].args, ("decision_mode_set", {
                "decisionAutoMode": "afk", "decisionTimeoutSeconds": 0,
            }))
            notify.assert_called_once_with("setDecisionMode", "afk", "0")
            refresh.assert_called_once_with([])
            payload = json.loads(output.call_args.args[0])
            self.assertEqual(payload, {"decisionAutoMode": "afk", "decisionTimeoutSeconds": 0, "afk": True})
            state_file = Path(tmpdir) / "omarchy" / "agents" / "decision-mode.json"
            self.assertEqual(os.stat(state_file).st_mode & 0o777, 0o600)

        # Toggle from AFK (0s) -> Focus (300s).
        with tempfile.TemporaryDirectory() as tmpdir, \
             patch.dict(os.environ, XDG_STATE_HOME=tmpdir), \
             patch.object(sync, "approvals_unlocked", return_value=True), \
             patch.object(sync, "locald_rpc", side_effect=[
                 {"decisionAutoMode": "afk", "decisionTimeoutSeconds": 0},
                 {"decisionAutoMode": "focus", "decisionTimeoutSeconds": 300},
             ]) as rpc, \
             patch.object(sync, "notification_rpc") as notify, \
             patch.object(sync, "cmd_pending_update"), \
             patch("builtins.print") as output:
            self.assertEqual(sync.cmd_decision_mode(["toggle"]), 0)
            self.assertEqual(rpc.call_args_list[1].args, ("decision_mode_set", {
                "decisionAutoMode": "focus", "decisionTimeoutSeconds": 300,
            }))
            notify.assert_called_once_with("setDecisionMode", "focus", "300")
            payload = json.loads(output.call_args.args[0])
            self.assertEqual(payload, {"decisionAutoMode": "focus", "decisionTimeoutSeconds": 300, "afk": False})

        # Lock during toggle read aborts before mutating RPC.
        with patch.object(sync, "approvals_unlocked", side_effect=[True, False]), \
             patch.object(sync, "locald_rpc", return_value={"decisionAutoMode": "focus"}) as rpc:
            self.assertEqual(sync.cmd_decision_mode(["toggle"]), 1)
            rpc.assert_called_once_with("decision_mode_get", {})

    def test_pending_update_syncs_queue_decision_mode(self):
        queue = {
            "items": [self.item],
            "decisionAutoMode": "afk",
            "decisionTimeoutSeconds": 0,
        }
        with tempfile.TemporaryDirectory() as tmpdir, \
             patch.dict(os.environ, XDG_STATE_HOME=tmpdir), \
             patch.object(sync, "approvals_unlocked", return_value=True), \
             patch.object(sync, "locald_rpc", return_value=queue), \
             patch.object(sync, "notification_rpc") as notify:
            self.assertEqual(sync.cmd_pending_update([]), 0)
            self.assertEqual(notify.call_args_list[0].args[0], "syncApprovals")
            self.assertEqual(notify.call_args_list[1].args, ("setDecisionMode", "afk", "0"))


if __name__ == "__main__":
    unittest.main()
