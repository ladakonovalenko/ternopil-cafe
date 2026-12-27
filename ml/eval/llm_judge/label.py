"""A local, BLIND labelling tool for the RAG answers (Phase A, step A5).

    python ml/eval/llm_judge/label.py            # opens http://127.0.0.1:8765 in the browser; stop with Ctrl+C
    python ml/eval/llm_judge/label.py --port 9000 --no-browser

You see one answer at a time: the query, the context the model saw (the retrieved venues with their descriptions), the model's answer, and the
rubric next to it. For each of the four criteria you press pass or fail (a comment is optional) and the label is saved immediately
to human_labels.json, so you can stop at any moment and continue later.

Blind by construction: the tool reads ONLY answers.jsonl and human_labels.json (and RUBRIC.md for display). It never reads the judge's
results, never runs the judge, and does not show the query kind or the dev/test split. The order of the answers is shuffled with a
fixed seed (the same order every time you open it).

Safety: the server listens on 127.0.0.1 only, refuses requests whose Host is not local, and a save needs a custom header, so another
web page open in your browser cannot write labels. No network access, nothing is sent anywhere.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
UI = HERE / "label_ui.html"
RUBRIC = HERE / "RUBRIC.md"
ANSWERS = HERE / "answers.jsonl"
LABELS = HERE / "human_labels.json"
SEED = "rag-answers-2026"
CRITERIA = ("faithfulness", "relevance", "completeness", "language")


def read_answers(path: Path, version: str = "v0") -> list[dict]:
    if not Path(path).exists():
        return []
    rows = [json.loads(x) for x in Path(path).read_text(encoding="utf-8").splitlines() if x.strip()]
    return [r for r in rows if r["prompt_version"] == version]


def shuffled(rows: list[dict], seed: str = SEED) -> list[dict]:
    return sorted(rows, key=lambda r: hashlib.sha256(f"{seed}|{r['answer_id']}".encode()).hexdigest())


def public_item(a: dict, position: int) -> dict:
    """Exactly what the labeller may see. Deliberately NOT included: kind, split, prompt hash, anything from the judge."""
    names = {c["id"]: c["name"] for c in a["context"]}
    return {
        "answer_id": a["answer_id"], "position": position, "query": a["query"],
        "context": [{k: c[k] for k in ("id", "name", "category", "district", "tags", "description", "address", "price_level")} for c in a["context"]],
        "picks": [{"venue_id": p["venue_id"], "name": names.get(p["venue_id"], "?"), "reason": p["reason"]} for p in a["picks"]],
        "parse_ok": a["parse_ok"], "raw_output": "" if a["parse_ok"] else a["raw_output"], "dropped_count": len(a.get("dropped_ids", [])),
    }


def overall(label: dict) -> str:
    return "pass" if label["faithfulness"] == "pass" and label["relevance"] == "pass" else "fail"


def validate_label(payload: dict, known_ids: set[str]) -> dict:
    if payload.get("answer_id") not in known_ids:
        raise ValueError("unknown answer_id")
    out = {}
    for c in CRITERIA:
        if payload.get(c) not in ("pass", "fail"):
            raise ValueError(f"{c} must be 'pass' or 'fail'")
        out[c] = payload[c]
    comment = str(payload.get("comment", ""))[:2000]
    out.update({"overall": overall(out), "comment": comment, "labelled_at": time.strftime("%Y-%m-%dT%H:%M:%S")})
    return out


def load_labels(path: Path) -> dict:
    if Path(path).exists():
        return json.loads(Path(path).read_text(encoding="utf-8"))
    return {"version": 1, "order_seed": SEED, "labels": {}}


def save_labels(path: Path, data: dict) -> None:
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)                                   # atomic: a crash never leaves a half-written file


class Handler(BaseHTTPRequestHandler):
    server_version = "LabelTool"
    cfg: dict = {}
    lock = threading.Lock()

    def log_message(self, *a):            # quiet
        pass

    def _local(self) -> bool:
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost")

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _items(self) -> list[dict]:
        rows = shuffled(read_answers(self.cfg["answers"], self.cfg["version"]), self.cfg["seed"])
        return [public_item(a, i + 1) for i, a in enumerate(rows)]

    def do_GET(self):  # noqa: N802
        if not self._local():
            return self._json(403, {"error": "local only"})
        if self.path in ("/", "/index.html"):
            return self._send(200, UI.read_bytes(), "text/html; charset=utf-8")
        if self.path == "/api/state":
            items = self._items()
            labels = load_labels(self.cfg["labels"])["labels"]
            return self._json(200, {"items": items, "labels": labels, "total": len(items), "rubric": RUBRIC.read_text(encoding="utf-8")})
        self._json(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        if not self._local() or self.path != "/api/label":
            return self._json(403, {"error": "forbidden"})
        if self.headers.get("X-Label-Tool") != "1" or "application/json" not in (self.headers.get("Content-Type") or ""):
            return self._json(403, {"error": "missing header"})
        try:
            payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            known = {a["answer_id"] for a in read_answers(self.cfg["answers"], self.cfg["version"])}
            label = validate_label(payload, known)
        except (ValueError, KeyError, json.JSONDecodeError) as e:
            return self._json(400, {"error": str(e)})
        with self.lock:
            data = load_labels(self.cfg["labels"])
            data["labels"][payload["answer_id"]] = label
            save_labels(self.cfg["labels"], data)
            done = len(data["labels"])
        self._json(200, {"saved": True, "labelled": done})


def create_server(answers: Path = ANSWERS, labels: Path = LABELS, port: int = 8765, version: str = "v0", seed: str = SEED) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"cfg": {"answers": answers, "labels": labels, "version": version, "seed": seed}, "lock": threading.Lock()})
    return ThreadingHTTPServer(("127.0.0.1", port), handler)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--version", default="v0")
    ap.add_argument("--answers", default=str(ANSWERS))
    ap.add_argument("--labels", default=str(LABELS))
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()
    answers = read_answers(Path(a.answers), a.version)
    if not answers:
        sys.exit(f"No answers ({a.version}) in {a.answers}. Run generate_answers.py first.")
    srv = create_server(Path(a.answers), Path(a.labels), a.port, a.version)
    done = len(load_labels(Path(a.labels))["labels"])
    url = f"http://127.0.0.1:{a.port}"
    print(f"{len(answers)} answers, {done} already labelled. Open {url}  (stop with Ctrl+C; labels are saved after every answer)")
    if not a.no_browser:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped. Labels:", a.labels)


if __name__ == "__main__":
    main()
