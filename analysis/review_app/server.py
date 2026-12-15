"""Cartwheel HW4 review interface: server.

A Python standard-library HTTP server for open coding, taxonomy review, and
structured labeling of the Module 1 support traces. It follows the pattern of
the reference interface (analysis/server.py) and adapts it to these traces:

- One review item per scenario. Cartwheel writes one Langfuse trace per user
  turn, and these traces carry `cartwheel.scenario_id` but not
  `cartwheel.session_id`, so turns are grouped by scenario id and ordered by
  timestamp. Each turn keeps its own Langfuse trace id.
- Traces load from live Langfuse at startup. The Module 1 export
  (traces/support_traces.json) is used only when Langfuse is unreachable, or
  when started with --source export. Trace ids are the same in both.
- Human state lives in analysis/state/. The server merges single changes into
  those files, so the agent can also write patterns, suggestions, and the
  sample manifest while the reviewer works.
- Accepted present/absent labels are written to Langfuse as scores (one per
  trace in the scenario, value 1 = failure present) and to
  analysis/state/labels/<mode>.jsonl.

Run from the repository root:

    uv run python analysis/review_app/server.py            # live Langfuse, port 8030
    uv run python analysis/review_app/server.py --source export
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import threading
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

SCENARIOS_FILE = REPO / "scenarios" / "support_scenarios.jsonl"
EXPORT_FILE = REPO / "traces" / "support_traces.json"
DEFAULT_STATE = REPO / "analysis" / "state"

LOCK = threading.Lock()
DATA: dict[str, Any] = {"conversations": {}, "source": None, "source_note": ""}
STATE_DIR = DEFAULT_STATE
LANGFUSE_HOST = ""


# ---------------------------------------------------------------------------
# small file helpers
# ---------------------------------------------------------------------------


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_env() -> None:
    """Read KEY=VALUE lines from .env without overriding the shell."""
    path = REPO / ".env"
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        if key.strip() and value.strip():
            os.environ.setdefault(key.strip(), value.strip())


def read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text())
    except (json.JSONDecodeError, OSError):
        return default


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    tmp.replace(path)


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return out


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    tmp.replace(path)


def sp(name: str) -> Path:
    return STATE_DIR / name


# ---------------------------------------------------------------------------
# loading traces
# ---------------------------------------------------------------------------


def _parse(value: Any) -> Any:
    """Langfuse sometimes stores JSON as a string; decode it when it is one."""
    if isinstance(value, str):
        s = value.strip()
        if s[:1] in "[{":
            try:
                return json.loads(s)
            except json.JSONDecodeError:
                pass
    return value


def _text_parts(messages: Any) -> list[str]:
    messages = _parse(messages)
    out: list[str] = []
    if isinstance(messages, dict):
        messages = [messages]
    if not isinstance(messages, list):
        return [str(messages)] if messages else []
    for m in messages:
        if not isinstance(m, dict):
            continue
        for p in m.get("parts") or []:
            if isinstance(p, dict) and p.get("type") == "text" and p.get("content"):
                out.append(str(p["content"]))
    return out


def _scenario_id(trace: dict[str, Any]) -> str | None:
    sid = trace.get("cartwheel_scenario_id")
    if sid:
        return sid
    meta = _parse(trace.get("metadata")) or {}
    return (meta.get("attributes") or {}).get("cartwheel.scenario_id")


def load_live(scenario_ids: set[str]) -> list[dict[str, Any]]:
    os.environ.setdefault("LANGFUSE_TIMEOUT", "60")
    from langfuse import Langfuse

    from scenarios.export_langfuse import export_scenario_traces

    return export_scenario_traces(scenario_ids, Langfuse())


def load_traces(source: str, scenario_ids: set[str]) -> tuple[list[dict[str, Any]], str, str]:
    if source in ("auto", "langfuse"):
        configured = all(
            os.environ.get(k) for k in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST")
        )
        if configured:
            try:
                print("loading traces from Langfuse (this can take a minute)...", flush=True)
                traces = load_live(scenario_ids)
                if traces:
                    return traces, "langfuse", ""
                note = "Langfuse returned no matching traces"
            except Exception as exc:  # network or SDK failure
                note = f"Langfuse unavailable: {type(exc).__name__}: {exc}"
        else:
            note = "LANGFUSE_* variables not set"
        if source == "langfuse":
            raise SystemExit(f"{note}. Start Langfuse or use --source export.")
        print(f"{note}; falling back to {EXPORT_FILE.relative_to(REPO)}", flush=True)
    else:
        note = "started with --source export"
    payload = read_json(EXPORT_FILE, {})
    traces = payload.get("traces", []) if isinstance(payload, dict) else payload
    return traces, "export", note


def build_turn(trace: dict[str, Any]) -> dict[str, Any]:
    """Turn one Langfuse trace into an ordered list of readable steps."""
    obs = sorted(trace.get("observations") or [], key=lambda o: o.get("startTime") or "")
    user_text = "\n\n".join(_text_parts(trace.get("input"))) or str(trace.get("input") or "")
    final_text = "\n\n".join(_text_parts(trace.get("output"))) or str(trace.get("output") or "")

    steps: list[dict[str, Any]] = []
    system_prompt = ""
    pending_calls: list[dict[str, Any]] = []
    for o in obs:
        kind = o.get("type")
        if kind == "GENERATION":
            inp = _parse(o.get("input")) or {}
            msgs = inp.get("messages") if isinstance(inp, dict) else None
            if not system_prompt and isinstance(msgs, list) and msgs:
                if msgs[0].get("role") == "system":
                    system_prompt = "\n".join(_text_parts([msgs[0]]))
            for m in _parse(o.get("output")) or []:
                if not isinstance(m, dict):
                    continue
                for p in m.get("parts") or []:
                    if not isinstance(p, dict):
                        continue
                    if p.get("type") == "text" and p.get("content"):
                        if p["content"].strip() == final_text.strip():
                            continue  # shown once, as the final reply
                        steps.append({"kind": "assistant", "text": p["content"]})
                    elif p.get("type") == "tool_call":
                        pending_calls.append(p)
        elif kind == "TOOL":
            name = o.get("name") or "tool"
            args = _parse(o.get("input"))
            result = _parse(o.get("output"))
            attrs = ((_parse(o.get("metadata")) or {}).get("attributes")) or {}
            denied = str(attrs.get("cartwheel.permission_denied", "")).lower() == "true"
            ok = result.get("ok") if isinstance(result, dict) else None
            for i, call in enumerate(pending_calls):
                if call.get("name") == name:
                    pending_calls.pop(i)
                    break
            steps.append(
                {
                    "kind": "retrieval" if name == "search_help_center" else "tool",
                    "name": name,
                    "args": json.dumps(args, indent=2, ensure_ascii=False),
                    "result": json.dumps(result, indent=2, ensure_ascii=False),
                    "ok": ok,
                    "denied": denied,
                    "error": (result.get("error") if isinstance(result, dict) else None),
                }
            )
    for call in pending_calls:  # a call the model made with no tool span
        steps.append(
            {
                "kind": "tool",
                "name": call.get("name") or "tool",
                "args": json.dumps(call.get("arguments"), indent=2, ensure_ascii=False),
                "result": "(no tool result recorded)",
                "ok": None,
                "denied": False,
                "error": "no_result",
            }
        )
    cost = trace.get("totalCost")
    try:
        cost = float(cost)
    except (TypeError, ValueError):
        cost = 0.0
    html_path = trace.get("htmlPath") or ""
    return {
        "trace_id": trace.get("id"),
        "timestamp": trace.get("timestamp"),
        "link": (LANGFUSE_HOST.rstrip("/") + html_path) if (LANGFUSE_HOST and html_path) else "",
        "user": user_text,
        "steps": steps,
        "final": final_text,
        "system_prompt": system_prompt,
        "cost": cost,
    }


def build_conversations(traces: list[dict[str, Any]], scenarios: dict[str, dict[str, Any]]) -> dict[str, Any]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for t in traces:
        sid = _scenario_id(t)
        if sid in scenarios:
            groups.setdefault(sid, []).append(t)
    convs: dict[str, Any] = {}
    for sid, ts in groups.items():
        ts.sort(key=lambda t: t.get("timestamp") or "")
        turns = [build_turn(t) for t in ts]
        meta = (_parse(ts[0].get("metadata")) or {}).get("attributes") or {}
        sc = scenarios[sid]
        tup = sc.get("tuple") or {}
        system_prompt = next((t["system_prompt"] for t in turns if t["system_prompt"]), "")
        context = ""
        m = re.search(r"## Session context[^\n]*\n(.*?)\n\n", system_prompt, re.S)
        if m:
            context = " | ".join(x.strip("- ").strip() for x in m.group(1).splitlines() if x.strip())
        tool_steps = [s for t in turns for s in t["steps"] if s["kind"] in ("tool", "retrieval")]
        duplicate_openers = len({t["user"] for t in turns}) < len(turns)
        convs[sid] = {
            "scenario_id": sid,
            "trace_ids": [t["trace_id"] for t in turns],
            "role": meta.get("cartwheel.user_role") or tup.get("role"),
            "intent": tup.get("intent"),
            "record_state": tup.get("record_state"),
            "difficulty": tup.get("difficulty"),
            "user_style": tup.get("user_style"),
            "group": sc.get("scenario_group"),
            "data_quality_case_id": sc.get("data_quality_case_id"),
            "prompt_version": meta.get("cartwheel.prompt_version"),
            "session_context": context,
            "system_prompt": system_prompt,
            "turns": turns,
            "turn_count": len(turns),
            "tool_count": len(tool_steps),
            "tool_errors": sum(1 for s in tool_steps if s["ok"] is False or s["error"]),
            "denied": sum(1 for s in tool_steps if s["denied"]),
            "cost": round(sum(t["cost"] for t in turns), 6),
            "duplicate_openers": duplicate_openers,
            "expected": {"tuple": tup, "expected": sc.get("expected"), "followups": sc.get("followups")},
        }
    # outlier flag for tool count (top 10 percent)
    counts = sorted(c["tool_count"] for c in convs.values())
    if counts:
        cut = counts[int(len(counts) * 0.9)]
        for c in convs.values():
            c["many_tools"] = c["tool_count"] > cut
    return convs


def summary(c: dict[str, Any]) -> dict[str, Any]:
    keys = [
        "scenario_id", "trace_ids", "role", "intent", "record_state", "group",
        "turn_count", "tool_count", "tool_errors", "denied",
    ]
    return {k: c.get(k) for k in keys}


# ---------------------------------------------------------------------------
# state changes (merged one item at a time)
# ---------------------------------------------------------------------------


def annotations_doc() -> dict[str, Any]:
    doc = read_json(sp("annotations.json"), {"annotations": []})
    if isinstance(doc, list):
        doc = {"annotations": doc}
    doc.setdefault("annotations", [])
    return doc


def upsert_annotation(ann: dict[str, Any]) -> dict[str, Any]:
    doc = annotations_doc()
    items = doc["annotations"]
    ann = dict(ann)
    existing = next((a for a in items if a.get("id") == ann.get("id")), None)
    if existing is None:
        ann.setdefault("id", "ann-" + uuid.uuid4().hex[:10])
        ann.setdefault("created", now())
        ann.setdefault("source", "human")
        ann["history"] = [{"note": ann.get("note", ""), "ts": ann["created"], "action": "created"}]
        ann["trace_ids"] = DATA["conversations"].get(ann.get("scenario_id"), {}).get("trace_ids", [])
        items.append(ann)
        result = ann
    else:
        if ann.get("note") != existing.get("note"):
            existing.setdefault("history", []).append(
                {"note": ann.get("note", ""), "ts": now(), "action": "edited"}
            )
            existing["note"] = ann.get("note", "")
        existing["updated"] = now()
        result = existing
    write_json(sp("annotations.json"), doc)
    return result


def delete_annotation(ann_id: str) -> None:
    """Mark deleted rather than remove, so the open-coding history survives."""
    doc = annotations_doc()
    for a in doc["annotations"]:
        if a.get("id") == ann_id and not a.get("deleted"):
            a["deleted"] = True
            a.setdefault("history", []).append({"note": a.get("note", ""), "ts": now(), "action": "deleted"})
    write_json(sp("annotations.json"), doc)


def decide_suggestion(sid: str, status: str, reason: str, note: str) -> dict[str, Any] | None:
    items = read_json(sp("suggestions.json"), [])
    target = next((s for s in items if s.get("id") == sid), None)
    if target is None:
        return None
    target["status"] = status
    target["reviewer_reason"] = reason
    target["decided_at"] = now()
    if status == "accepted":
        ann = upsert_annotation(
            {
                "scenario_id": target.get("scenario_id"),
                "segment": target.get("segment"),
                "quote": target.get("quote", ""),
                "start": target.get("start"),
                "end": target.get("end"),
                "note": note or target.get("note") or f"[{target.get('mode', 'suggestion')}]",
                "kind": target.get("kind") or "open_code",
                "source": "accepted_suggestion",
                "suggestion_id": sid,
                "mode_hint": None if target.get("source") == "agent-draft" else target.get("mode"),
            }
        )
        target["annotation_id"] = ann["id"]
    write_json(sp("suggestions.json"), items)
    return target


def _score_id(trace_id: str, mode: str) -> str:
    """A stable id, so relabeling updates the same Langfuse score."""
    return hashlib.sha256(f"hw4:{trace_id}:{mode}".encode()).hexdigest()[:32]


def push_scores(rows: list[dict[str, Any]]) -> tuple[bool, str]:
    if DATA.get("source") != "langfuse":
        return False, "offline (traces loaded from the export); not written to Langfuse"
    try:
        from langfuse import Langfuse

        lf = Langfuse()
        for r in rows:
            lf.create_score(
                name=r["mode"],
                value=int(r["label"]),
                trace_id=r["trace_id"],
                score_id=_score_id(r["trace_id"], r["mode"]),
                data_type="NUMERIC",
                comment=r.get("evidence") or None,
                metadata={"scenario_id": r["scenario_id"], "source": "human", "hw": "hw4"},
            )
        lf.flush()
        return True, ""
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


def _label_file(mode: str) -> Path:
    if not re.fullmatch(r"[a-z][a-z0-9_]*", mode or ""):
        raise ValueError("mode must be snake_case")
    path = sp("labels") / f"{mode}.jsonl"
    rows = read_jsonl(path)
    if rows and any("scenario_id" not in r for r in rows):
        raise ValueError(f"{path.name} holds labels not written by this app; pick another mode name")
    return path


def set_label(scenario_id: str, mode: str, label: int | None, evidence: str) -> dict[str, Any]:
    conv = DATA["conversations"].get(scenario_id)
    if conv is None:
        raise ValueError(f"unknown scenario {scenario_id}")
    path = _label_file(mode)
    rows = [r for r in read_jsonl(path) if r.get("scenario_id") != scenario_id]
    new_rows = []
    if label is not None:
        for tid in conv["trace_ids"]:
            new_rows.append(
                {
                    "trace_id": tid,
                    "scenario_id": scenario_id,
                    "mode": mode,
                    "label": int(label),
                    "evidence": evidence,
                    "source": "human",
                    "ts": now(),
                    "label_id": f"{tid}#{mode}",
                    "synced": False,
                }
            )
        ok, err = push_scores(new_rows)
        for r in new_rows:
            r["synced"] = ok
            if err:
                r["sync_note"] = err
    rows.extend(new_rows)
    rows.sort(key=lambda r: (r["scenario_id"], r["trace_id"]))
    write_jsonl(path, rows)
    return {"rows": new_rows}


def retry_sync() -> dict[str, Any]:
    pushed, failed = 0, 0
    for path in sorted(sp("labels").glob("*.jsonl")):
        rows = read_jsonl(path)
        if not rows or any("scenario_id" not in r for r in rows):
            continue
        todo = [r for r in rows if not r.get("synced")]
        if not todo:
            continue
        ok, err = push_scores(todo)
        for r in todo:
            r["synced"] = ok
            r["sync_note"] = err if err else ""
        pushed += len(todo) if ok else 0
        failed += 0 if ok else len(todo)
        write_jsonl(path, rows)
    return {"pushed": pushed, "failed": failed}


def all_labels() -> dict[str, dict[str, Any]]:
    """{mode: {scenario_id: {label, evidence, synced}}} for app-written files."""
    out: dict[str, dict[str, Any]] = {}
    labels_dir = sp("labels")
    if not labels_dir.exists():
        return out
    for path in sorted(labels_dir.glob("*.jsonl")):
        rows = read_jsonl(path)
        if not rows or any("scenario_id" not in r for r in rows):
            continue
        per: dict[str, Any] = {}
        for r in rows:
            cur = per.setdefault(
                r["scenario_id"], {"label": r["label"], "evidence": r.get("evidence", ""), "synced": True}
            )
            cur["synced"] = cur["synced"] and bool(r.get("synced"))
        out[path.stem] = per
    return out


def state_payload() -> dict[str, Any]:
    return {
        "source": DATA["source"],
        "source_note": DATA["source_note"],
        "langfuse_host": LANGFUSE_HOST,
        "conversations": [summary(c) for c in DATA["conversations"].values()],
        "manifest": read_json(sp("sample_manifest.json"), {"batches": []}),
        "annotations": annotations_doc()["annotations"],
        "patterns": read_json(sp("patterns.json"), {"modes": []}),
        "suggestions": read_json(sp("suggestions.json"), []),
        "labels": all_labels(),
    }


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: Any) -> None:  # quiet
        return

    def _json(self, data: Any, status: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> Any:
        n = int(self.headers.get("Content-Length", 0) or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n))
        except json.JSONDecodeError:
            return {}

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            body = (HERE / "index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/api/state":
            with LOCK:
                self._json(state_payload())
            return
        if path.startswith("/api/conversation/"):
            sid = path.rsplit("/", 1)[-1]
            conv = DATA["conversations"].get(sid)
            self._json(conv if conv else {"error": "not found"}, 200 if conv else 404)
            return
        self._json({"error": f"unknown path {path}"}, 404)

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        body = self._body()
        try:
            with LOCK:
                if path == "/api/annotations/upsert":
                    self._json(upsert_annotation(body))
                elif path == "/api/annotations/delete":
                    delete_annotation(body.get("id", ""))
                    self._json({"ok": True})
                elif path == "/api/suggestions/decide":
                    status = body.get("status")
                    if status not in ("accepted", "rejected"):
                        raise ValueError("status must be accepted or rejected")
                    if status == "rejected" and not (body.get("reason") or "").strip():
                        raise ValueError("a rejection needs a reason")
                    res = decide_suggestion(body.get("id", ""), status, body.get("reason", ""), body.get("note", ""))
                    self._json(res or {"error": "not found"}, 200 if res else 404)
                elif path == "/api/labels":
                    label = body.get("label")
                    label = None if label in (None, "") else int(label)
                    if label not in (None, 0, 1):
                        raise ValueError("label must be 0, 1, or empty")
                    self._json(set_label(body.get("scenario_id", ""), body.get("mode", ""), label, body.get("evidence", "")))
                elif path == "/api/labels/retry":
                    self._json(retry_sync())
                else:
                    self._json({"error": f"cannot POST {path}"}, 404)
        except ValueError as exc:
            self._json({"error": str(exc)}, 400)


def main() -> None:
    global STATE_DIR, LANGFUSE_HOST
    parser = argparse.ArgumentParser(description="Cartwheel HW4 review interface")
    parser.add_argument("--port", type=int, default=8030)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--source", choices=["auto", "langfuse", "export"], default="auto")
    parser.add_argument("--state-dir", type=Path, default=DEFAULT_STATE, help="for testing only")
    args = parser.parse_args()

    load_env()
    STATE_DIR = args.state_dir.resolve()
    LANGFUSE_HOST = os.environ.get("LANGFUSE_HOST", "http://localhost:3000")
    scenarios = {r["id"]: r for r in read_jsonl(SCENARIOS_FILE)}
    traces, source, note = load_traces(args.source, set(scenarios))
    DATA["conversations"] = build_conversations(traces, scenarios)
    DATA["source"], DATA["source_note"] = source, note
    n_traces = sum(c["turn_count"] for c in DATA["conversations"].values())
    print(f"loaded {len(DATA['conversations'])} scenarios, {n_traces} traces from {source}")
    print(f"state files: {STATE_DIR}")

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"review interface on http://{args.host}:{args.port}/  (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")


if __name__ == "__main__":
    main()
