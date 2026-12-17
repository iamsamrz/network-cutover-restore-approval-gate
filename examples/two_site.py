"""Replay four restore decisions using the released two-site tools."""

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys

GATE = Path(__file__).resolve().parents[1] / "gate.py"


def run(script, *args, code=0):
    result = subprocess.run([sys.executable, str(script), *map(str, args)],
                            capture_output=True, text=True, check=False)
    if result.returncode != code:
        raise RuntimeError(f"{script.name}: expected {code}, got {result.returncode}\n"
                           f"{result.stdout}\n{result.stderr}")
    return result.stdout


def replay(args):
    fixtures = args.analyzer.parent / "examples"
    output = args.output
    output.mkdir()
    common = ["--analyzer", args.analyzer, "--recovery-option", "parallel-validation",
              "--minimum-slack-seconds", "120"]
    active = fixtures / "active"
    label = fixtures / "label-only" / "restore"
    approval = output / "label-approval.json"
    run(GATE, "draft", *common, "--active", active, "--restore", label,
        "--reviewer", "Fictional change reviewer", "--output", approval)

    # Recreate a promotion from the same archive with one changed active report.
    # The resulting fresh restore verdict verifies, while the original approval is stale.
    work = output / "promotion-evidence"
    work.mkdir()
    candidate = work / "candidate"
    shutil.copytree(active, candidate)
    (candidate / "summary.json").write_text(
        json.dumps({"report_title": "Two-site retry after later promotion"}) + "\n", encoding="utf-8",
    )
    archive = label / "restored-baseline"
    promotion_input = ["--baseline", archive, "--candidate", candidate, "--comparator", args.comparator]
    draft = json.loads(run(args.promoter, "draft", *promotion_input))
    draft["reviewer"] = "Fictional change reviewer"
    drafted_approval = work / "promotion-approval.json"
    drafted_approval.write_text(json.dumps(draft), encoding="utf-8")
    promoted = work / "promoted"
    run(args.promoter, "promote", *promotion_input, "--approval", drafted_approval, "--output", promoted)
    fresh = work / "restore"
    run(args.guard, "--archive", archive, "--active", promoted / "baseline", "--promotion-receipt",
        promoted / "receipt.md", "--output", fresh)

    reports = output / "reports"
    reports.mkdir()
    cases = [
        ("exact", active, label, "approved", 0),
        ("missing-optics", active, fixtures / "missing-optics" / "restore", "reapproval_required", 1),
        ("stale", promoted / "baseline", fresh, "stale_approval", 1),
        ("low-slack", active, fixtures / "low-slack" / "restore", "blocked", 1),
    ]
    for name, baseline, restore, status, code in cases:
        target = reports / name
        verdict = json.loads(run(GATE, "check", *common, "--active", baseline, "--restore", restore,
                                 "--approval", approval, "--output", target, code=code))
        assert verdict["status"] == status, name
        assert verdict == json.loads((target / "verdict.json").read_bytes()), name
        receipt = (target / "receipt.md").read_text(encoding="utf-8")
        assert status.replace("_", " ").upper() in receipt, name
        if name == "missing-optics":
            assert verdict["impact"]["removed_handoff_checks"] == ["Site B optics"], name
            assert "- Site B optics" in receipt, name
        if name == "stale":
            assert "active_baseline_sha256" in verdict["changed_binding_fields"], name
            assert "restored_baseline_sha256" not in verdict["changed_binding_fields"], name
        if name == "low-slack":
            assert verdict["impact"]["rollback_slack"]["shortfall_seconds"] == 300, name
            assert "- Shortfall: 5 min 0 sec" in receipt, name
        print(f"{name}: {status} (exit {code})")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("analyzer", "promoter", "comparator", "guard", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    replay(parser.parse_args())
