"""Generation prompt versions for the RAG answers.

`v0` is the CURRENT backend prompt: it is read from backend/app/routers/semantic.py (the constant `RAG_PROMPT`) by parsing the
file, without importing the backend, so the evaluation can never drift away from what the site would send. Improved variants
(Phase B) are added to VARIANTS below; they are only ever proposed as a change behind the feature flag, never applied to the backend here.
"""
from __future__ import annotations

import ast
import hashlib
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parents[3]
SEMANTIC_PY = REPO_DIR / "backend" / "app" / "routers" / "semantic.py"
CONTEXT_FIELDS = ("id", "name", "category", "district", "tags", "description", "address", "price_level")

# The exact line the backend uses to join prompt, context and query. A test checks that it is still in semantic.py.
PROMPT_LINE = 'prompt = f"{RAG_PROMPT}\\n\\nЗнайдені заклади:\\n{context}\\n\\nЗапит користувача: {query}"'

VARIANTS: dict[str, str] = {}      # filled in Phase B: {"v1": "...", "v2": "..."}


def backend_constant(name: str, path: Path = SEMANTIC_PY) -> str:
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == name for t in node.targets):
            return ast.literal_eval(node.value)
    raise KeyError(name)


def get_template(version: str) -> str:
    if version == "v0":
        return backend_constant("RAG_PROMPT")
    return VARIANTS[version]


def sha(template: str) -> str:
    return hashlib.sha256(template.encode("utf-8")).hexdigest()[:16]
