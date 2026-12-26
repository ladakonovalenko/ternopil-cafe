"""The LLM judge for the RAG answers (Phase A, step A6): prepared and tested, NOT to be run on the real answers before the human labelling is finished.

    python ml/eval/llm_judge/judge.py --list-models            # which models your key can use (no generation, nothing counted)
    python ml/eval/llm_judge/judge.py --split dev              # Phase B: judge the dev answers (refuses until all answers are human-labelled)
    python ml/eval/llm_judge/judge.py --split test --judge-prompt J1

What it does for one answer: shows the judge the query, the context the generator saw, the answer and the RUBRIC; the judge first lists the
atomic factual claims of every reason and checks each one against THAT venue's context (claim-level faithfulness), then gives
relevance / completeness / language verdicts. The code (not the model) derives faithfulness (pass only if every claim is supported)
and the overall verdict (faithfulness AND relevance), so the rule from the rubric is applied the same way every time.
Temperature 0 and a JSON response. Deterministic checks run next to it and cost nothing (see `deterministic_checks`).

Why the guard: the judge may only be run after the human labels are complete, so that I cannot be influenced by it (blind labelling).
`--allow-unlabelled` exists only for rehearsals with fake data.

Every request counts against the budget of this work (ml/data/gemini_budget_llm_judge.json, cap 400). Results are cached by the content of the
answer, the judge prompt version and the model, so re-running never repeats a finished judgement. Format errors are NOT cached (re-run to retry).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import lj_common as lj  # noqa: E402
from lj_common import budget  # noqa: E402

import devguard  # noqa: E402

GEMMA_MIN_SLEEP = 20.0                            # free-tier TPM of Gemma (16K) allows about 3 judge requests a minute
DEFAULT_JUDGE_MODEL = "gemini-3.5-flash"          # stable, different from and larger than the generator; see README section 5
CACHE = lj.CACHE_DIR / "judge_cache.json"
RUBRIC = HERE / "RUBRIC.md"
VERDICTS = ("pass", "fail")

SHAPE = """{
  "claims": [{"venue_id": <int, one of the picked venues>, "claim": "<one atomic factual claim from that venue's reason>",
              "supported": <true|false>, "evidence": "<a short quote from THAT venue's context, or \\"немає\\">"}],
  "relevance": {"verdict": "pass" | "fail", "reason": "<one short sentence>"},
  "completeness": {"verdict": "pass" | "fail", "reason": "<one short sentence>"},
  "language": {"verdict": "pass" | "fail", "reason": "<one short sentence>"}
}"""

# Judge prompt versions. Every tuning step on the dev split is a new version (J2, J3 ...) and is recorded in the README; J1 is the first draft.
JUDGE_PROMPTS = {
    "J1": """\
You are a strict, careful evaluator of the answers of a venue-recommendation assistant for the city of Ternopil.
You get: the user's QUERY; the CONTEXT (the only venues the assistant could see, as JSON); and the ANSWER (the venues the assistant chose,
each with a one-sentence reason). The assistant was allowed to use ONLY the context. Judge the ANSWER with the RUBRIC below. Use ONLY the context
as the source of truth; ignore anything you may know about these venues from elsewhere. Do not reward length or confident tone.

RUBRIC (written in Ukrainian; apply it exactly):
{rubric}

PROCEDURE, in this order:
1. CLAIMS. For every picked venue, split its reason into atomic factual claims (one checkable fact each: a feature, category, price level, place, dish,
   atmosphere...). Ignore filler that asserts nothing checkable. For each claim look ONLY at the context entry of THAT venue: supported = true only if
   the context states it or it is an obvious paraphrase of what is stated; anything else is false. Quote the evidence, or write "немає".
2. RELEVANCE, COMPLETENESS and LANGUAGE exactly as the rubric defines them (an empty answer is a valid answer: apply the rubric's rules for it).
3. Return ONLY one JSON object (no markdown, no text around it) in exactly this shape:
{shape}

QUERY:
{query}

CONTEXT (what the assistant saw):
{context}

ANSWER (picked venues with their reasons; an empty list means the assistant found nothing suitable):
{answer}
""",
}


# J2 = J1 + one calibration block. Written after reading the dev disagreements of J1 (see README 8.2): of the 9 dev answers where overall differed, 1 (q04) shows the judge being over-literal in a
# way the rubric does not require (a suitability conclusion and an atmosphere condition were demanded to appear word for word). The block does NOT relax the
# concrete conditions (a feature, service, cuisine, hours, place, price level): the rubric says those must be stated in the context, and J1 applied that correctly.
_CALIBRATION = """\
CALIBRATION (apply it to the claims, to relevance and to completeness):
a) A bare suitability or evaluative conclusion ("fits X", "ideal for Y", "a good choice for Z") is NOT a separate factual claim when the context states the
   concrete features that plausibly support it (a cosy, quiet or stylish place, an atmosphere, a type of cuisine, a price level). Mark such a claim
   unsupported only if it adds a concrete checkable detail that the context lacks (a feature, a service, opening hours, a dish, a place, a number) or if the
   context contradicts it.
b) A subjective or atmospheric condition of the QUERY (cosy, beautiful, quiet, stylish, romantic, lively) is confirmed by atmosphere or interior words in
   that venue's context; do not demand that the query's own word appears there. A CONCRETE condition of the query (a feature, a service, a cuisine,
   opening hours, a district, a price level) must still be stated in the context, exactly as the rubric says.

"""
JUDGE_PROMPTS["J2"] = JUDGE_PROMPTS["J1"].replace("3. Return ONLY one JSON object", _CALIBRATION + "3. Return ONLY one JSON object", 1)
assert JUDGE_PROMPTS["J2"] != JUDGE_PROMPTS["J1"]


class JudgeFormatError(ValueError):
    pass


# ----------------------------------------------------------------------------------------------- parsing and derived verdicts
def parse_judge_json(text: str, pick_ids: set[int]) -> dict:
    """Parse and validate the judge's JSON; raise JudgeFormatError with a clear message otherwise."""
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = raw.strip("`").removeprefix("json").strip()
    if not raw.startswith("{") and "{" in raw and "}" in raw:       # models without a JSON mode may add a sentence around the object
        raw = raw[raw.index("{"): raw.rindex("}") + 1]
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise JudgeFormatError(f"not valid JSON: {e}") from e
    if not isinstance(data, dict):
        raise JudgeFormatError("the JSON is not an object")
    claims = data.get("claims")
    if not isinstance(claims, list):
        raise JudgeFormatError("'claims' must be a list")
    clean_claims = []
    for c in claims:
        if not isinstance(c, dict) or not isinstance(c.get("supported"), bool) or not str(c.get("claim", "")).strip():
            raise JudgeFormatError(f"bad claim entry: {str(c)[:100]}")
        try:
            vid = int(c.get("venue_id", c.get("venueId")))      # a model sometimes camel-cases the key; the meaning is unambiguous
        except (TypeError, ValueError) as e:
            raise JudgeFormatError(f"claim without a venue_id: {str(c)[:100]}") from e
        if vid not in pick_ids:
            raise JudgeFormatError(f"claim about venue {vid} that is not in the answer")
        clean_claims.append({"venue_id": vid, "claim": str(c["claim"]).strip(), "supported": c["supported"], "evidence": str(c.get("evidence", "")).strip()})
    out = {"claims": clean_claims}
    for k in ("relevance", "completeness", "language"):
        v = data.get(k)
        if not isinstance(v, dict) or str(v.get("verdict", "")).lower() not in VERDICTS:
            raise JudgeFormatError(f"'{k}' needs a verdict of pass or fail")
        out[k] = {"verdict": str(v["verdict"]).lower(), "reason": str(v.get("reason", "")).strip()}
    return out


def derive_verdicts(parsed: dict) -> dict:
    """Faithfulness and overall are computed by the rubric's rule, not asked from the model."""
    bad = [c for c in parsed["claims"] if not c["supported"]]
    faith = {"verdict": "fail" if bad else "pass",
             "reason": "; ".join(f"«{c['claim']}» (venue {c['venue_id']}) is not supported" for c in bad) if bad else "every claim is supported"}
    overall = "pass" if faith["verdict"] == "pass" and parsed["relevance"]["verdict"] == "pass" else "fail"
    return {**parsed, "faithfulness": faith, "overall": overall}


# ----------------------------------------------------------------------------------------------- deterministic checks (no model, no cost)
def _norm(s: str) -> str:
    return re.sub(r"[^\w]+", " ", (s or "").lower()).strip()


def deterministic_checks(answer: dict, catalogue_names: list[str] | None = None, max_reason_chars: int = 300) -> dict:
    """Cheap, exact checks that sit next to the judge. `flags` lists what is suspicious; the booleans/numbers explain why.

    * picked ids are within the context (the API drops others; `dropped_ids` says whether the model tried to return some)
    * a venue of the catalogue that was NOT in the context is named in a reason (it cannot be known from the context)
    * reason length, JSON leftovers inside reasons, identical reasons for different venues (boilerplate)
    * an empty answer: is it a deliberate [] or did the model write prose / break the JSON instead
    * empty context -> the answer must be empty
    """
    ctx_ids = {c["id"] for c in answer["context"]}
    ctx_names = [_norm(c["name"]) for c in answer["context"]]
    picks = answer["picks"]
    reasons = [p["reason"] for p in picks]
    flags: list[str] = []

    outside = []
    for name in catalogue_names or []:
        base = _norm(name.split(" (")[0])
        if len(base) < 4 or any(base in cn or cn in base for cn in ctx_names):
            continue
        if any(re.search(rf"(?<!\w){re.escape(base)}(?!\w)", _norm(r)) for r in reasons):
            outside.append(name)
    picks_in_ctx = all(p["venue_id"] in ctx_ids for p in picks)
    longest = max((len(r) for r in reasons), default=0)
    leftovers = [r for r in reasons if re.search(r"```|venue_id|\bnull\b|[{}\[\]]", r)]
    dup = len(set(reasons)) < len(reasons)
    prose_instead_of_json = (not answer["parse_ok"]) and bool(re.search(r"не знайш|не знайд|немає|відсутн", answer["raw_output"], re.I))
    empty_ctx_violation = (not ctx_ids) and bool(picks)

    if not answer["parse_ok"]:
        flags.append("unparseable_output")
    if prose_instead_of_json:
        flags.append("prose_instead_of_json")
    if answer.get("dropped_ids"):
        flags.append("returned_ids_not_retrieved")
    if not picks_in_ctx:
        flags.append("pick_outside_context")
    if outside:
        flags.append("names_venue_outside_context")
    if longest > max_reason_chars:
        flags.append("reason_too_long")
    if leftovers:
        flags.append("json_or_markup_in_reason")
    if dup:
        flags.append("identical_reasons")
    if empty_ctx_violation:
        flags.append("picked_from_empty_context")
    return {"flags": flags, "picks_in_context": picks_in_ctx, "dropped_ids": answer.get("dropped_ids", []), "outside_names": outside,
            "longest_reason_chars": longest, "n_picks": len(picks), "abstained": answer["parse_ok"] and not picks,
            "prose_instead_of_json": prose_instead_of_json}


# ----------------------------------------------------------------------------------------------- prompt, cache, guard
def build_judge_prompt(version: str, answer: dict, rubric_text: str) -> str:
    names = {c["id"]: c["name"] for c in answer["context"]}
    picks = [{"venue_id": p["venue_id"], "name": names.get(p["venue_id"], "?"), "reason": p["reason"]} for p in answer["picks"]]
    return JUDGE_PROMPTS[version].format(
        rubric=rubric_text, shape=SHAPE, query=answer["query"],
        context=json.dumps(answer["context"], ensure_ascii=False, indent=1), answer=json.dumps(picks, ensure_ascii=False, indent=1))


def cache_key(version: str, model: str, answer: dict, rubric_text: str) -> str:
    body = json.dumps([version, model, hashlib.sha256(rubric_text.encode()).hexdigest()[:12], answer["query"], answer["context"], answer["picks"]],
                      ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def check_blind_ready(answers: list[dict], labels_path: Path) -> list[str]:
    """Answer ids that still lack a human label. The judge may only run when this is empty."""
    labelled = set(json.loads(Path(labels_path).read_text(encoding="utf-8"))["labels"]) if Path(labels_path).exists() else set()
    return [a["answer_id"] for a in answers if a["answer_id"] not in labelled]


def list_models(client) -> list[str]:
    """Models this key can call for text generation (a metadata request: no generation, not counted against the budget)."""
    out = []
    for m in client.models.list():
        actions = getattr(m, "supported_actions", None) or []
        if "generateContent" in actions and ("gemini" in m.name or "gemma" in m.name):
            out.append(m.name.removeprefix("models/"))
    return sorted(out)


# ----------------------------------------------------------------------------------------------- the run
def judge_one(gem, model: str, version: str, answer: dict, rubric_text: str, catalogue: list[str] | None) -> dict:
    prompt = build_judge_prompt(version, answer, rubric_text)
    res = gem.generate(model, prompt, temperature=0, json_mode=True, label=f"judge {answer['answer_id']}")
    parsed = parse_judge_json(res["text"], {p["venue_id"] for p in answer["picks"]})
    return {"answer_id": answer["answer_id"], "judge_prompt_version": version, "judge_model": model, **derive_verdicts(parsed),
            "deterministic": deterministic_checks(answer, catalogue), "latency_s": round(res["latency_s"], 3),
            "in_tokens": res["in_tokens"], "out_tokens": res["out_tokens"]}


def run(args, gemini_factory=None) -> int:
    devguard.load_ml_env()
    model = args.model or os.environ.get("JUDGE_MODEL") or DEFAULT_JUDGE_MODEL
    if model == lj.GENERATOR_MODEL:
        sys.exit(f"The judge must not be the generator model ({lj.GENERATOR_MODEL}): a model grades its own writing too kindly.")
    if args.list_models:
        key = os.environ.get("GEMINI_API_KEY") or sys.exit("GEMINI_API_KEY is not set (ml/.env).")
        names = list_models(lj.make_client(key, args.timeout))
        print("\n".join(f"  {n}{'   <- default judge' if n == DEFAULT_JUDGE_MODEL else ''}{'   <- the generator (do not use as judge)' if n == lj.GENERATOR_MODEL else ''}" for n in names))
        print(f"\n{len(names)} models can generate text with your key. Use one with --model or JUDGE_MODEL=... in ml/.env")
        return 0

    answers = [a for a in lj.read_jsonl(Path(args.answers)) if a["prompt_version"] == args.answers_version]
    if args.split != "all":
        answers = [a for a in answers if a["split"] == args.split]
    if not answers:
        sys.exit("No answers selected (run generate_answers.py first).")
    if not args.allow_unlabelled:
        missing = check_blind_ready(answers, Path(args.labels))
        if missing:
            sys.exit(f"Refusing to run: {len(missing)} of {len(answers)} selected answers have no human label yet. The judge is run only after the blind "
                     f"labelling is complete (label.py). First missing: {missing[0]}")
    rubric_text = RUBRIC.read_text(encoding="utf-8")
    cache = json.loads(CACHE.read_text(encoding="utf-8")) if CACHE.exists() else {}
    out_path = Path(args.out or HERE / f"judge_results_{args.judge_prompt}_{args.answers_version}.json")
    results = json.loads(out_path.read_text(encoding="utf-8"))["results"] if out_path.exists() else {}
    unparseable = [a for a in answers if not a.get("parse_ok", True)]       # the generator broke the JSON contract: nothing to judge, and it is not an empty answer
    for a in unparseable:
        results[a["answer_id"]] = {"answer_id": a["answer_id"], "error": "the generator's output was not parseable JSON (not sent to the judge)"}
    if unparseable:
        print(f"{len(unparseable)} answer(s) with unparseable generator output are not sent to the judge: {', '.join(a['answer_id'] for a in unparseable)}")
    answers = [a for a in answers if a.get("parse_ok", True)]
    keyed = {a["answer_id"]: cache_key(args.judge_prompt, model, a, rubric_text) for a in answers}
    for a in answers:                                      # cached judgements are reused without a request
        if keyed[a["answer_id"]] in cache:
            results[a["answer_id"]] = cache[keyed[a["answer_id"]]]
    todo = [a for a in answers if keyed[a["answer_id"]] not in cache]
    print(f"{len(answers)} answers selected ({args.split}), {len(answers) - len(todo)} judged before (cache), {len(todo)} to judge with {model}, prompt {args.judge_prompt}.")
    s = lj.budget_status()
    print(f"About {len(todo)} Gemini requests (+ retries). Budget of this work: {s['used']} of {s['cap']} used.")
    if args.dry_run:
        print("--dry-run: nothing was sent and nothing was written.")
        return 0
    if not todo:
        _save(out_path, results, model, args)
        print(f"Nothing to do (all judgements are cached). Saved {out_path}")
        return 0
    try:
        budget.check(len(todo), lj.BUDGET_PATH)
    except budget.BudgetExceeded as e:
        sys.exit(str(e))
    if len(todo) > args.max_requests:
        sys.exit(f"Needs about {len(todo)} requests but --max-requests is {args.max_requests}.")
    if not args.yes and input("Send these requests to Gemini? [y/N] ").lower() != "y":
        sys.exit("Cancelled.")

    if model.startswith("gemma") and args.sleep < GEMMA_MIN_SLEEP:
        print(f"Gemma models have a 16K input-tokens-per-minute free limit (one judge request is ~3.7K): pausing {GEMMA_MIN_SLEEP:.0f} s between requests.")
        args.sleep = GEMMA_MIN_SLEEP
    catalogue = [v["name"] for v in lj.load_venues()] if (lj.DATA_DIR / "venues.csv").exists() else None
    if gemini_factory is None:
        key = os.environ.get("GEMINI_API_KEY") or sys.exit("GEMINI_API_KEY is not set (ml/.env).")
        client = lj.make_client(key, args.timeout)
    else:
        client = None
    gem = (gemini_factory or (lambda c, n, sl: lj.Gemini(c, n, sl)))(client, args.max_requests, args.sleep)
    errors = 0
    try:
        for n, a in enumerate(todo, 1):
            try:
                r = judge_one(gem, model, args.judge_prompt, a, rubric_text, catalogue)
            except JudgeFormatError as e:
                errors += 1
                results[a["answer_id"]] = {"answer_id": a["answer_id"], "error": str(e)}          # visible in the results, but NOT cached
                print(f"[{n}/{len(todo)}] {a['answer_id']} FORMAT ERROR: {e}")
            else:
                cache[keyed[a["answer_id"]]] = r
                results[a["answer_id"]] = r
                print(f"[{n}/{len(todo)}] {a['answer_id']} overall {r['overall']}  (F {r['faithfulness']['verdict']}, R {r['relevance']['verdict']}, "
                      f"C {r['completeness']['verdict']}, L {r['language']['verdict']})")
            CACHE.parent.mkdir(parents=True, exist_ok=True)
            CACHE.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
            _save(out_path, results, model, args)
            time.sleep(args.sleep)
    except budget.BudgetExceeded as e:
        print(str(e))
        return 1
    finally:
        used = budget.record(gem.requests, f"llm_judge judge {args.judge_prompt} {args.split}", lj.BUDGET_PATH)
        print(f"Gemini requests this run: {gem.requests}. Total for this work: {used} of {lj.budget_status()['cap']}.")
    print(f"Saved {out_path}" + (f"  ({errors} format errors: re-run to retry them)" if errors else ""))
    return 0


def _save(path: Path, results: dict, model: str, args) -> None:
    path.write_text(json.dumps({"meta": {"judge_model": model, "judge_prompt_version": args.judge_prompt, "answers_version": args.answers_version,
                                         "split": args.split, "saved_at": time.strftime("%Y-%m-%dT%H:%M:%S")}, "results": results},
                               ensure_ascii=False, indent=1), encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--split", choices=["dev", "test", "all"], default="dev")
    ap.add_argument("--judge-prompt", default="J1", choices=sorted(JUDGE_PROMPTS))
    ap.add_argument("--answers-version", default="v0")
    ap.add_argument("--model", default="")
    ap.add_argument("--list-models", action="store_true")
    ap.add_argument("--answers", default=str(lj.ANSWERS))
    ap.add_argument("--labels", default=str(lj.HUMAN_LABELS))
    ap.add_argument("--out", default="")
    ap.add_argument("--sleep", type=float, default=6.0, help="seconds between calls (free tiers are often about 10 requests per minute)")
    ap.add_argument("--timeout", type=float, default=120.0)
    ap.add_argument("--max-requests", type=int, default=120)
    ap.add_argument("--allow-unlabelled", action="store_true", help="rehearsal only: skip the human-labels-first guard")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--yes", action="store_true")
    sys.exit(run(ap.parse_args()))


if __name__ == "__main__":
    main()
