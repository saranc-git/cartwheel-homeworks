# Review interface comparison

Interface: `analysis/review_app/` (`server.py`, `index.html`). Reference: `analysis/server.py`, `analysis/ui/index.html`.

## Friction in the standard Langfuse view (Part A, 7 traces)
- A multi-turn conversation is split into one trace per turn. Reading turn 2, I could not see turn 1's messages or tool results (support-0235, support-0189).
- Tool results sit in separate TOOL spans, away from the reply that describes them; empty wrapper spans (Agent Workflow, AGENT) and per-step generations add clicks.

## Retained from the reference
The file-backed, standard-library server pattern with JSON state in `analysis/state/`, free-text margin notes anchored to selected text, and agent suggestions shown apart from human notes (purple, dashed) with explicit accept and reject.

## Changed after inspecting the traces
- One page per scenario with every turn stacked in order. The handout asks for grouping by `cartwheel.session_id`, but my HW2 server never set that attribute; each scenario is exactly one conversation (229 one-turn, 21 two-turn, no duplicate openers), so turns are grouped by `cartwheel.scenario_id`.
- Each tool call and its result share one box directly under the in-between assistant message, so a claim in the reply can be checked against the tool result without switching panels. Everything is expanded by default; only the identical system prompt is folded.
- The scenario's expected outcome is shown, collapsed, at the bottom as "reference only", so it does not anchor the first reading.
- Added what the reference lacks: a present/absent labeling grid per scenario and mode, a progress view by batch with incomplete judgments, and rejected suggestions kept on file with a reason (the reference deletes dismissed suggestions). The cluster map view was dropped.

## Remaining limitation
Grouping depends on scenario IDs, so it would not work for production traffic without `cartwheel.session_id`. Also, an accepted suggestion cannot be edited before acceptance (edit afterwards), and server code changes need a restart; a missed restart saved accepted "no failure" drafts as open codes, which I corrected in the saved state with a history entry on each record.

Raindrop Workshop (Part C) was skipped, so no Workshop runs were compared.
