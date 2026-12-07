# Omura independent attack evaluator v1

`omura_attack_v1` runs beside the existing Omura v1.9 engine. For Omura only,
its head-fly and complete-fly probabilities are fused at a fixed 20% into the
three probability-mass groups produced from all 120 trifecta orders. Group
internal ratios are preserved. SAB and scenarios are not recalculated, and no
odds or attacker bonus is used. `OMURA_PROBABILITY_FUSION_ENABLED=0` restores
the legacy probability and ticket output immediately.

The evaluator uses the actual entry permutation and emits all 15 unordered
pairs across six boats. Lanes 2–6 are attack candidates. For each candidate it
compares every boat on its inside, rather than only its immediate neighbour.

Morning inputs are national win rate, grade, course aptitude/kimarite,
national/course ST, meeting ST/form and motor strength. Meeting ST is shrunk by
`valid_runs / (valid_runs + 4)`; day one uses the national/course ST blend.
Missing values are neutral score 50.

Final-stage exhibition ST, straight, turn, lap, tide, wind and wave are held in
`lastMinuteCorrection`. These coefficients and the probability mapping are
explicitly `unverified_research_candidate`; no confirmed coefficient is
claimed. The site therefore labels the values as a research candidate.

Validation for 2026-12-04 through 2026-12-06 is under
`validation/omura_attack_v1_20261204_06/`. It is a post-hoc comparison, not an
independent calibration sample. Historical venue JSON is read-only and its
SHA-256 is checked before/after replay.
