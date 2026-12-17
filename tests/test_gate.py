import contextlib
import io
import json
from pathlib import Path
import tempfile
from subprocess import CompletedProcess, TimeoutExpired
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import gate


def impact(active="a", restored="b", shortfall=0, removed=None):
    return {
        "status": "blocked" if shortfall else "reapproval_required" if removed else "ready_for_review",
        "active_baseline_sha256": active * 64,
        "restored_baseline_sha256": restored * 64,
        "removed_handoff_checks": removed or [],
        "rollback_slack": {
            "option": "parallel-validation", "minimum_seconds": 120,
            "restored_seconds": 120 - shortfall, "shortfall_seconds": shortfall,
        },
    }


class GateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.approval = {"reviewer": "Fictional reviewer", "binding": gate.approval_binding(impact())}

    def test_exact_and_mismatched_approvals(self):
        cases = [
            (impact(), self.approval, "approved", []),
            (impact(), None, "reapproval_required", []),
            (impact(restored="c", removed=["Site B optics"]), self.approval, "reapproval_required",
             ["restored_baseline_sha256", "impact_sha256"]),
            (impact(active="c"), self.approval, "stale_approval",
             ["active_baseline_sha256", "impact_sha256"]),
        ]
        for report, approval, status, fields in cases:
            with self.subTest(status=status):
                decision = gate.evaluate(report, approval)
                self.assertEqual(decision["status"], status)
                self.assertEqual(decision["changed_binding_fields"], fields)

    def test_policy_change_requires_reapproval(self):
        report = impact()
        report["rollback_slack"]["minimum_seconds"] = 90
        verdict = gate.evaluate(report, self.approval)
        self.assertEqual(verdict["status"], "reapproval_required")
        self.assertIn("minimum_slack_seconds", verdict["changed_binding_fields"])

    def test_shortfall_overrides_even_exact_approval(self):
        report = impact(shortfall=300)
        decision = gate.evaluate(report, {"reviewer": "Fictional reviewer", "binding": gate.approval_binding(report)})
        self.assertEqual(decision["status"], "blocked")
        self.assertIn("Shortfall: 5 min 0 sec", gate.markdown(decision))

    def test_explicit_approval_can_cover_removed_optics(self):
        report = impact(restored="d", removed=["Site B optics"])
        verdict = gate.evaluate(report, {"reviewer": "Fictional reviewer", "binding": gate.approval_binding(report)})
        self.assertEqual(verdict["status"], "approved")
        self.assertIn("- Site B optics", gate.markdown(verdict))

    def test_approval_validation_and_duplicate_keys(self):
        path = self.root / "approval.json"
        path.write_text(json.dumps(self.approval), encoding="utf-8")
        self.assertEqual(gate.read_approval(path), self.approval)
        for value in ['{"reviewer":"a","reviewer":"b","binding":{}}',
                      '{"reviewer":" ","binding":{}}',
                      '{"reviewer":"a","binding":{"active_baseline_sha256":"bad"}}']:
            with self.subTest(value=value):
                path.write_text(value, encoding="utf-8")
                with self.assertRaises(ValueError):
                    gate.read_approval(path)

    def test_cli_exports_reports_and_preserves_existing_output(self):
        output = self.root / "result"
        approval = self.root / "approval.json"
        args = ["--analyzer", str(self.root / "analyzer.py"), "--active", str(self.root / "active"),
                "--restore", str(self.root / "restore"), "--recovery-option", "parallel-validation",
                "--minimum-slack-seconds", "120"]
        with patch.object(gate, "fresh_impact", return_value=impact()):
            self.assertEqual(gate.main(["draft", *args, "--reviewer", "Named reviewer", "--output", str(approval)]), 0)
            with contextlib.redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(gate.main(["check", *args, "--approval", str(approval), "--output", str(output)]), 0)
            self.assertEqual(json.loads(stdout.getvalue()), json.loads((output / "verdict.json").read_bytes()))
            self.assertIn("**APPROVED**", (output / "receipt.md").read_text())
            with contextlib.redirect_stderr(io.StringIO()) as stderr:
                self.assertEqual(gate.main(["check", *args, "--output", str(output)]), 2)
            self.assertIn("output must be new", stderr.getvalue())
            self.assertIn("**APPROVED**", (output / "receipt.md").read_text())

    def test_analyzer_exit_must_match_its_verdict(self):
        args = SimpleNamespace(
            analyzer=self.root / "analyzer.py", active=self.root / "active",
            restore=self.root / "restore", recovery_option="parallel-validation",
            minimum_slack_seconds=120,
        )
        ready = impact()
        blocked = impact(shortfall=300)
        cases = [
            (0, ready, ""),
            (1, blocked, ""),
            (1, ready, "inconsistent analyzer verdict"),
            (0, {"status": "unknown"}, "inconsistent analyzer verdict"),
            (2, {}, "Restore Impact Analyzer rejected the inputs: stale inputs"),
        ]
        for code, report, error in cases:
            with self.subTest(code=code, error=error):
                response = CompletedProcess([], code, json.dumps(report), "stale inputs")
                with patch.object(gate.subprocess, "run", return_value=response) as invoke:
                    if error:
                        with self.assertRaisesRegex(ValueError, error):
                            gate.fresh_impact(args)
                    else:
                        self.assertEqual(gate.fresh_impact(args), report)
                    command = invoke.call_args.args[0]
                    self.assertIn("-I", command)
                    self.assertEqual(command[command.index("--minimum-slack-seconds") + 1], "120")
                    self.assertEqual(command[command.index("--restore") + 1], str(args.restore))

    def test_invalid_analyzer_input_does_not_create_output(self):
        args = ["check", "--analyzer", str(self.root / "analyzer.py"), "--active", str(self.root / "active"),
                "--restore", str(self.root / "restore"), "--recovery-option", "parallel-validation",
                "--minimum-slack-seconds", "120", "--output", str(self.root / "report")]
        failures = [ValueError("stale Restore Guard evidence"), TimeoutExpired("analyzer.py", 90)]
        for error in failures:
            with self.subTest(error=error), patch.object(gate, "fresh_impact", side_effect=error):
                with contextlib.redirect_stderr(io.StringIO()) as stderr:
                    self.assertEqual(gate.main(args), 2)
                self.assertIn("Invalid approval gate input", stderr.getvalue())
                self.assertFalse((self.root / "report").exists())

    def test_blocked_restore_cannot_be_drafted(self):
        output = self.root / "blocked-approval.json"
        args = ["draft", "--analyzer", str(self.root / "analyzer.py"), "--active", str(self.root / "active"),
                "--restore", str(self.root / "restore"), "--recovery-option", "parallel-validation",
                "--minimum-slack-seconds", "120", "--reviewer", "Fictional reviewer", "--output", str(output)]
        with patch.object(gate, "fresh_impact", return_value=impact(shortfall=300)):
            with contextlib.redirect_stderr(io.StringIO()) as stderr:
                self.assertEqual(gate.main(args), 2)
            self.assertIn("without a rollback shortfall", stderr.getvalue())
            self.assertFalse(output.exists())

    def test_report_error_removes_partial_output(self):
        output = self.root / "result"
        write_text = Path.write_text

        def fail_json(path, data, **kwargs):
            if path.name == "verdict.json":
                raise OSError("simulated write failure")
            return write_text(path, data, **kwargs)

        decision = gate.evaluate(impact(), self.approval)
        with patch.object(Path, "write_text", fail_json):
            with self.assertRaisesRegex(OSError, "simulated write failure"):
                gate.write_reports(output, decision)
        self.assertFalse(output.exists())

    def test_receipt_identifies_changed_approval_fields(self):
        decision = gate.evaluate(impact(active="c"), self.approval)
        receipt = gate.markdown(decision)
        self.assertIn("**STALE APPROVAL**", receipt)
        self.assertIn("## Changed approval fields", receipt)
        self.assertIn("- `active_baseline_sha256`", receipt)
