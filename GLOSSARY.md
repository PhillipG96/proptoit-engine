# GLOSSARY

Domain nouns and shared architecture vocabulary for PropToIt. Use these terms exactly — "the Order intake module, not the Order service."

## Domain

- **Parcel** — one property record, keyed by the composite `(county_id, parcel_id)` (ADR-0003).
- **Comp pool** — the comparable-sales set for one county used by the appraisal module.
- **Distress signal** — one (parcel, signal_type, severity, confidence, source) row; written by signal-source collectors, read by scoring and matching.
- **Deal score** — the investor-weighted score defined by ADR-0001 (7 weighted components; ADR-0001 is the canonical definition, in code the scoring module is).
- **Investor profile** — an investor's stored preferences (preferred signals, budget, target areas, property types) driving matching and tier caps (3/5/unlimited, ADR-0002 pricing).
- **Deal package** — the per-investor deliverable (summary/comp table/outreach templates by tier).
- **County adapter** — a per-county package (YAML config + collector code) that hides county-ness; adding a county must not require editing shared collectors (ADR-0002).

## Architecture

- **The database seam** — `proptoit/db.py`, the single database module for engine and collectors alike. Owns: call-time DSN resolution (loud error if unset), connection creation, county-scoped bulk writes, one checkpoint format, dry-run guard. Callers pass `conn` into query/update helpers — the interface is the test surface. No import-time DSN freezing anywhere.
