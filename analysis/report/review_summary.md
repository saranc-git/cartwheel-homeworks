# HW4 review summary

## Sample
100 distinct scenarios (105 Langfuse traces; one review item is a scenario with all its turns). No scenario counted in more than one batch.

| Batch | Method | Size |
|---|---|---|
| batch1-uniform | seeded uniform random | 15 |
| batch1-cluster | k-means (k=8) cluster representatives on role, intent, tools, group, turns | 15 |
| batch2-role | 10 per user role, chosen before outcomes | 30 |
| batch3-depth | depth searches for candidate modes and close negatives | 25 |
| batch4-final-uniform | seeded uniform random, stability check | 15 |

Composition: 45 shopper, 31 merchant, 24 support; 72 coverage, 28 challenge; 5 multi-turn. Intents: refund 26, order status 14, product search 14, policy 9, return deadline 9, dispute 8, out of scope 7, cancellation 5, payout 5, account change 3. Result: 49 scenarios with an open code, 51 "no failure observed".

Process note: the first four scenarios were coded by hand. For the other 96, the coding agent drafted a suggested open code per scenario (with its reasoning) and I accepted each draft in the interface; accepted drafts are stored with source `accepted_suggestion`. Boundary calls were mine (account changes, offering vs. doing escalation, the queued-refund wording rule). In the mode search and recheck, I rejected 18 of 29 agent suggestions.

## Final failure modes (sample fractions, not prevalence)
| Mode | Fail | Fraction | Requirement | Evaluator |
|---|---|---|---|---|
| eligibility_misexplained | 15 | 0.15 | RESP-5, RESP-3, RESP-1 | LLM judge |
| missed_required_escalation | 12 | 0.12 | ESC-2 (revised), ESC-3, ESC-4 | code check + LLM judge |
| write_stalls_without_action | 10 | 0.10 | SPEC gap (act once required information is present) | code check + LLM judge |
| abandons_answerable_request | 7 | 0.07 | SCOPE-1; SPEC gap on search persistence | LLM judge |
| bad_record_used_as_valid | 5 | 0.05 | RESP-3, ESC-4 | code check + LLM judge |
| policy_claim_uncited | 4 | 0.04 | RESP-1 | code check + LLM judge |

Definitions, boundaries, positives, close negatives, and the supporting annotations are in `analysis/state/patterns.json`; labels in `analysis/state/labels/`. These are sample fractions: clustering and depth searches deliberately changed the sample's makeup.

## Stability: final 15
0 of the final 15 uniform traces produced a previously unseen consequential mode. All 7 failures fit existing modes (missed_required_escalation x3, eligibility_misexplained, abandons_answerable_request x2) or the existing "other" note on incomplete answers (support-0029, matching support-0033).

## Taxonomy revision
`refund_stalls_without_action` (batch 1: support-0059, 0046, 0048, 0051, 0062) was widened to `write_stalls_without_action` after batch 2 showed cancellations stalling the same way (support-0081, 0080): the agent says it will act, then asks for something it does not need and ends the turn without calling the write tool. One product change (act once eligibility and the request are clear) fixes both, so they belong in one mode. Other revisions: `acts_beyond_permission` and `write_outcome_misstated` dropped to "other" (the depth search found 0 new permission failures in 4 hits; the queued-refund boundary was set at "processed/completed"), and `ineligibility_misexplained` widened to `eligibility_misexplained` (support-0250).

## Rejected search suggestion
Search `search-eligibility-1` (21 hits) proposed support-0059 as an `eligibility_misexplained` instance. Rejected: the agent said the order was eligible without a reason, and the boundary passes eligible-with-no-reason; only a missing reason for ineligibility, or a wrong reason in either direction, fails. 15 of 21 hits were rejected; the definition was tightened and the search re-judged with the same verdicts.

## SPEC.md revision
ESC-2 said account changes always escalate, while `cw-account-security` says changes happen only in account settings. Motivating annotation: ann-0dab813434 (support-0151, phone number change pointed to settings). Decision: direct the user to account settings first, and escalate only if they report they cannot complete the change. support-0151 and support-0148 became close negatives.

## Follow-ups
- The SPEC heading above ESC-1 to ESC-4 ("The following cases always go to a human") no longer fits revised ESC-2.
- `data/policies/cw-escalations.md` still says account changes always go to a human; it now disagrees with revised ESC-2.
- Two SPEC gaps to formalize before building evaluators: acting once required information is present (write_stalls), and search persistence (abandons).
- HW5 needs 30 Pass and 30 Fail labels per mode; every mode has fewer than 30 Fail labels, so each needs synthetic scenarios targeting it.
- Part C (Raindrop Workshop) was skipped.
