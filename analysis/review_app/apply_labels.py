"""Apply the final HW4 taxonomy: one Fail/Pass label per reviewed scenario and mode.

Fail (score 1) when the scenario is a confirmed positive for the mode in
analysis/state/patterns.json, or an accepted mode-search suggestion in
analysis/state/suggestions.json. Pass (score 0) otherwise. Each label is
written for every trace in the scenario, to analysis/state/labels/<mode>.jsonl
and, when Langfuse is reachable, as a Langfuse score (stable id, so reruns
update rather than duplicate).

Run from the repository root:
    uv run python analysis/review_app/apply_labels.py            # local files + Langfuse
    uv run python analysis/review_app/apply_labels.py --offline  # local files only
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import server  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true")
    args = ap.parse_args()
    server.load_env()
    server.STATE_DIR = server.DEFAULT_STATE
    scen = {r["id"]: r for r in server.read_jsonl(server.SCENARIOS_FILE)}
    traces = server.read_json(server.EXPORT_FILE, {}).get("traces", [])
    server.DATA["conversations"] = server.build_conversations(traces, scen)
    live = not args.offline and all(os.environ.get(k) for k in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST"))
    server.DATA["source"] = "langfuse" if live else "export"

    manifest = server.read_json(server.sp("sample_manifest.json"), {"batches": []})
    reviewed = list(dict.fromkeys(i for b in manifest["batches"] for i in b["items"]))
    modes = [m for m in server.read_json(server.sp("patterns.json"), {}).get("modes", []) if m.get("status") == "final"]
    notes = {}
    for a in server.annotations_doc()["annotations"]:
        if not a.get("deleted") and a.get("kind") == "open_code":
            notes.setdefault(a["scenario_id"], []).append(a["note"])
    hits = {}
    for s in server.read_json(server.sp("suggestions.json"), []):
        if s.get("source") == "mode-search" and s.get("status") == "accepted":
            hits.setdefault(s["mode"], {})[s["scenario_id"]] = s.get("note", "")

    print(f"{len(reviewed)} reviewed scenarios x {len(modes)} final modes; Langfuse: {'on' if live else 'off'}")
    failed_sync = 0
    for m in modes:
        name, pos = m["name"], set(m["positives"])
        fails = 0
        for sid in reviewed:
            if sid in pos:
                label, ev = 1, (notes.get(sid) or ["confirmed positive"])[0]
            elif sid in hits.get(name, {}):
                label, ev = 1, hits[name][sid]
            else:
                label, ev = 0, "absent: reviewed, no instance of this mode found"
            res = server.set_label(sid, name, label, ev)
            fails += label
            failed_sync += sum(1 for r in res["rows"] if not r.get("synced"))
        n = len(reviewed)
        print(f"  {name:30} Fail {fails:3}  Pass {n - fails:3}  sample fraction {fails / n:.2f}")
    if live and failed_sync:
        print(f"{failed_sync} label rows did not reach Langfuse; rerun later (they are saved locally).")
    elif live:
        print("All labels written to Langfuse.")


if __name__ == "__main__":
    main()
