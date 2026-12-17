# Network Cutover Restore Approval Gate

[![Tests](https://github.com/iamsamrz/network-cutover-restore-approval-gate/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/iamsamrz/network-cutover-restore-approval-gate/actions/workflows/tests.yml)
[![Latest release](https://img.shields.io/github/v/release/iamsamrz/network-cutover-restore-approval-gate)](https://github.com/iamsamrz/network-cutover-restore-approval-gate/releases/latest)
[![MIT license](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue)](#quick-start)

Check that an operator's approval still covers a proposed network cutover baseline restore. The gate runs the [Restore Impact Analyzer](https://github.com/iamsamrz/network-cutover-restore-impact-analyzer) against the active baseline and a verified [Baseline Restore Guard](https://github.com/iamsamrz/network-cutover-baseline-restore-guard) output. An approval binds both baseline fingerprints, the full impact report, the recovery option, and the minimum rollback slack.

## Quick start

From the gate checkout, fetch the released analyzer and review the fictional label-only impact before drafting an approval.

```bash
git clone --depth 1 --branch v1.0.0 https://github.com/iamsamrz/network-cutover-restore-impact-analyzer.git impact-analyzer
python3 impact-analyzer/analyzer.py --active impact-analyzer/examples/active \
  --restore impact-analyzer/examples/label-only/restore --recovery-option parallel-validation \
  --minimum-slack-seconds 120 --output sample-impact
cat sample-impact/impact.md
```

Draft the approval after reviewing the impact, then run the gate.

```bash
python3 gate.py draft --analyzer impact-analyzer/analyzer.py --active impact-analyzer/examples/active \
  --restore impact-analyzer/examples/label-only/restore --recovery-option parallel-validation \
  --minimum-slack-seconds 120 --reviewer "Fictional change reviewer" --output sample-approval.json

python3 gate.py check --analyzer impact-analyzer/analyzer.py --active impact-analyzer/examples/active \
  --restore impact-analyzer/examples/label-only/restore --recovery-option parallel-validation \
  --minimum-slack-seconds 120 --approval sample-approval.json --output sample-decision
```

| Two-site case | Decision | Exit |
| --- | --- | --- |
| Exact approved label-only impact | APPROVED | 0 |
| Site B optics disappears outside the original approval | REAPPROVAL REQUIRED | 1 |
| A later promotion changes the active baseline, with a fresh verified restore | STALE APPROVAL | 1 |
| Restored rollback slack is five minutes below the minimum | BLOCKED | 1 |

`check` writes `receipt.md` and `verdict.json` to a new output folder for all four decisions. Invalid inputs, including a Restore Guard verdict that no longer matches its baselines, exit 2. If the active baseline changes, obtain a fresh Restore Guard verdict first so the gate can compare the fresh impact with the original approval.

Approval files are unsigned. Keep them in a trusted review workflow and run with a trusted, pinned analyzer. For production CI, keep the approval and minimum slack policy outside the proposed changes. The gate only reads the baseline inputs and produces a decision. An approved result is a review record for the current inputs.

Run local unit tests with `python3 -m unittest discover -s tests -v`. GitHub Actions runs them on Python 3.9 and 3.14 and uploads all eight two-site demo reports. The demo driver lives in [examples/two_site.py](examples/two_site.py).

CI requires at least 95% combined line and branch coverage for the gate. To check it locally with Python 3.14:

```bash
python -m pip install coverage==7.15.4
python -m coverage run --branch --source=gate -m unittest discover -s tests -v
python -m coverage json -o coverage.json
python -c 'import json; raise SystemExit(json.load(open("coverage.json"))["totals"]["percent_covered"] < 95)'
```

[Changelog](CHANGELOG.md)
