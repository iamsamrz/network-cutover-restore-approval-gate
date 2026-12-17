"""Require exact operator approval for a freshly analyzed cutover baseline restore."""

import argparse
import hashlib
from html import escape
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


def digest(value):
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def unique_fields(pairs):
    fields = {}
    for key, value in pairs:
        if key in fields:
            raise ValueError(f"duplicate approval field: {key}")
        fields[key] = value
    return fields


def read_approval(path):
    approval = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_fields)
    if (not isinstance(approval, dict)
            or set(approval) != {"reviewer", "binding"}
            or not isinstance(approval["reviewer"], str) or not approval["reviewer"].strip()
            or not isinstance(approval["binding"], dict)):
        raise ValueError("expected an approval with a nonempty reviewer and a binding")
    binding = approval["binding"]
    hashes = ("active_baseline_sha256", "restored_baseline_sha256", "impact_sha256")
    if (set(binding) != {*hashes, "recovery_option", "minimum_slack_seconds"}
            or any(not isinstance(binding[key], str) or not re.fullmatch("[0-9a-f]{64}", binding[key])
                   for key in hashes)
            or not isinstance(binding["recovery_option"], str) or not binding["recovery_option"].strip()
            or type(binding["minimum_slack_seconds"]) is not int or binding["minimum_slack_seconds"] < 0):
        raise ValueError("invalid approval binding")
    return approval


def fresh_impact(args):
    with tempfile.TemporaryDirectory() as temp:
        result = subprocess.run([
            sys.executable, "-I", str(args.analyzer.resolve()), "--active", str(args.active),
            "--restore", str(args.restore), "--recovery-option", args.recovery_option,
            "--minimum-slack-seconds", str(args.minimum_slack_seconds),
            "--output", str(Path(temp) / "impact"),
        ], capture_output=True, text=True, timeout=90, check=False)
    if result.returncode not in (0, 1):
        raise ValueError(f"Restore Impact Analyzer rejected the inputs: {result.stderr.strip()}")
    impact = json.loads(result.stdout)
    status = impact["status"]
    if (status not in {"ready_for_review", "reapproval_required", "blocked"}
            or result.returncode != int(status != "ready_for_review")):
        raise ValueError("inconsistent analyzer verdict")
    return impact


def approval_binding(impact):
    return {
        "active_baseline_sha256": impact["active_baseline_sha256"],
        "restored_baseline_sha256": impact["restored_baseline_sha256"],
        "impact_sha256": digest(impact),
        "recovery_option": impact["rollback_slack"]["option"],
        "minimum_slack_seconds": impact["rollback_slack"]["minimum_seconds"],
    }


def evaluate(impact, approval):
    binding = approval_binding(impact)
    prior = approval["binding"] if approval else {}
    changed = [key for key in binding if key in prior and prior[key] != binding[key]]
    if impact["status"] == "blocked":
        status, reason = "blocked", "Rollback slack is below the required minimum."
    elif "active_baseline_sha256" in changed:
        status, reason = "stale_approval", "The active baseline changed after approval."
    elif approval is None or changed:
        status, reason = "reapproval_required", "The current impact requires an exact approval."
    else:
        status, reason = "approved", "The approval covers this exact restore impact."
    return {
        "status": status,
        "reason": reason,
        "approval_reviewer": approval["reviewer"] if approval else None,
        "binding": binding,
        "changed_binding_fields": changed,
        "impact": impact,
    }


def markdown(verdict):
    def safe(value):
        return "".join("\\" + char if char in "\\`*_{}[]|~" else char
                       for char in escape(" ".join(value.split()), quote=False))

    binding = verdict["binding"]
    impact = verdict["impact"]
    slack = impact["rollback_slack"]
    lines = ["# Cutover restore approval receipt", "", f"**{verdict['status'].replace('_', ' ').upper()}**",
             "", verdict["reason"], "",
             f"- Reviewer on record: {safe(verdict['approval_reviewer'] or 'None')}",
             f"- Active baseline SHA-256: `{binding['active_baseline_sha256']}`",
             f"- Restored baseline SHA-256: `{binding['restored_baseline_sha256']}`",
             f"- Impact SHA-256: `{binding['impact_sha256']}`",
             f"- Recovery option: {safe(binding['recovery_option'])}",
             f"- Restored slack: {slack['restored_seconds']} seconds",
             f"- Required slack: {binding['minimum_slack_seconds']} seconds"]
    if slack["shortfall_seconds"]:
        minutes, seconds = divmod(slack["shortfall_seconds"], 60)
        lines.append(f"- Shortfall: {minutes} min {seconds} sec")
    if verdict["changed_binding_fields"]:
        lines.extend(["", "## Changed approval fields", "",
                      *(f"- `{field}`" for field in verdict["changed_binding_fields"])])
    if impact["removed_handoff_checks"]:
        lines.extend(["", "## Removed handoff checks", "",
                      *(f"- {safe(item)}" for item in impact["removed_handoff_checks"])])
    return "\n".join(lines) + "\n"


def write_reports(output, verdict):
    output.mkdir()
    try:
        (output / "receipt.md").write_text(markdown(verdict), encoding="utf-8")
        (output / "verdict.json").write_text(json.dumps(verdict, indent=2) + "\n", encoding="utf-8")
    except OSError:
        shutil.rmtree(output)
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("draft", "check"):
        command = commands.add_parser(name)
        for field in ("analyzer", "active", "restore", "output"):
            command.add_argument(f"--{field}", type=Path, required=True)
        command.add_argument("--recovery-option", required=True)
        command.add_argument("--minimum-slack-seconds", required=True, type=int)
    commands.choices["draft"].add_argument("--reviewer", required=True)
    commands.choices["check"].add_argument("--approval", type=Path)
    args = parser.parse_args(argv)
    try:
        output = args.output.resolve()
        if output.exists() or any(output.is_relative_to(root.resolve()) for root in (args.active, args.restore)):
            raise ValueError("output must be new and outside both baseline input directories")
        impact = fresh_impact(args)
        if args.command == "draft":
            if not args.reviewer.strip() or impact["status"] == "blocked":
                raise ValueError("draft requires a named reviewer and impact without a rollback shortfall")
            approval = {"reviewer": args.reviewer.strip(), "binding": approval_binding(impact)}
            with output.open("x", encoding="utf-8") as handle:
                json.dump(approval, handle, indent=2)
                handle.write("\n")
            return 0
        approval = read_approval(args.approval) if args.approval is not None else None
        verdict = evaluate(impact, approval)
        write_reports(output, verdict)
    except (OSError, TypeError, ValueError, KeyError, RecursionError, subprocess.TimeoutExpired) as exc:
        print(f"Invalid approval gate input: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(verdict, indent=2))
    return int(verdict["status"] != "approved")


if __name__ == "__main__":
    sys.exit(main())
