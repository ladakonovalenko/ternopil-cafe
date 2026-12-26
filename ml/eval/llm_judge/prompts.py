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

# Two variants, designed from the failure pattern of the human labels on v0 (see README, section "Generation variants"): faithfulness was
# already near-perfect (48/50 pass), the failures were WEAK PICKS (a venue that only half fits the query, padding the list to 5) and
# answers that did not say "nothing fits". Both variants keep the exact same output contract (a JSON array of {venue_id, reason}),
# so the backend parser needs no change. They are proposed behind a feature flag in the PR; nothing here touches the backend.
# The wording is deliberately generic: no example, venue or feature is taken from the 50 evaluation queries, so the variants are not tuned
# to the answers they are compared on (the failure PATTERN was learnt from the labels, the sentences were not).
VARIANTS: dict[str, str] = {
    # v1 "strict fit": fewer, better picks. Every key condition of the query must be met; partial fits are dropped.
    "v1": """\
Ти — асистент сайту закладів Тернополя. Нижче — ЛИШЕ заклади, знайдені семантичним пошуком
за запитом користувача. Пошук знаходить схожі за змістом заклади, тому серед них часто є й такі,
що підходять лише частково. Твоє завдання — відібрати тільки ті, що справді підходять.

Правила відбору:
1. Спочатку подумки випиши ВСІ умови запиту (кухня, формат, для кого, атмосфера, район, час, ціна тощо).
2. Обирай заклад, лише якщо його дані прямо підтверджують КОЖНУ головну умову. Якщо виконано лише частину
   умов або умову можна тільки припустити (за категорією чи назвою) — не обирай такий заклад.
3. Краще один точний варіант, ніж п'ять приблизних. Не добирай заклади «для кількості».
4. Якщо запит згадує район — не пропонуй заклади з іншого району.
5. Якщо жоден заклад не відповідає всім головним умовам — поверни [].

Пояснення (1 речення) має спиратися на конкретні дані саме цього закладу з опису або тегів.
Використовуй ТІЛЬКИ дані зі списку, нічого не вигадуй: не додавай зручності, години роботи, меню
чи інші деталі, яких у даних цього закладу немає.

Поверни ВИКЛЮЧНО JSON-масив (без markdown):
[{"venue_id": 3, "reason": "..."}]
""",
    # v2 "cite and abstain": every reason names a concrete fact from the venue's own data; a feature that no venue states means [].
    "v2": """\
Ти — асистент сайту закладів Тернополя. Нижче — ЛИШЕ заклади, знайдені семантичним пошуком
за запитом користувача (вони відібрані за змістом, а не за точною відповідністю).

Для кожного закладу, який ти обираєш, пояснення (1 речення) мусить спиратися на ОДИН конкретний факт
із даних саме цього закладу: з опису, тегів, адреси, району чи рівня цін. Не роби висновків за назвою
закладу або його категорією. Не переноси факти з одного закладу на інший.

Якщо запит питає про конкретну ознаку чи послугу і жоден заклад у списку прямо не пише про неї —
поверни []. Схожа, але інша ознака не підходить.
Якщо запит згадує район — не пропонуй заклади з іншого району.
Якщо жоден заклад не підходить — поверни [].

Починай з найкращого варіанта. Не додавай жодних деталей, яких немає в даних закладу.

Поверни ВИКЛЮЧНО JSON-масив (без markdown):
[{"venue_id": 3, "reason": "..."}]
""",
}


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
