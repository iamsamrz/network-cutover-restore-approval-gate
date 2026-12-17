# Changelog

## Unreleased

## [v1.0.0](https://github.com/iamsamrz/network-cutover-restore-approval-gate/releases/tag/v1.0.0)

- Bind an operator's approval to the active and restored baseline fingerprints, full impact report, recovery option, and minimum rollback slack.
- Verify four two-site decisions: exact approval passes, an unapproved Site B optics removal requires reapproval, a new active baseline makes approval stale, and a five-minute rollback shortfall blocks the restore.
- Export a Markdown decision receipt and a JSON verdict for CI. Try the runnable approval example in the [quick start](https://github.com/iamsamrz/network-cutover-restore-approval-gate/tree/v1.0.0#quick-start).
