# Changelog

## 1.0.0

- Inspect potential resource sharing between n8n workflow copies and review recorded cases without a model key.
- Trace a cross-user read into the model context, reply and subsequent writes.
- Replay a checkpoint under four recovery strategies. Compare single-record and combined interventions against an unchanged control.
- Report answer correctness, context exposure and record ownership separately. Mark unresolved ownership and unconfirmed minimality explicitly.
- Export the repaired workflow and migration plan. Verify the export in a new sandbox with quick or full checks.
- Keep early disclosures visible even if later answers are correct. Require actual requests and per-side execution evidence for full learning and restart verification.

See the [case study](docs/CASE_STUDY.md#english) for the observed outcomes and limits of the example.

