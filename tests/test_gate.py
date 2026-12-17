import contextlib
import io
import json
from pathlib import Path
import tempfile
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
