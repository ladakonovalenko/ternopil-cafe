# eval: LLM judge checked against my blind labels, two generation prompt variants, proposal behind a feature flag (phase B)

## What this answers
Phase A produced 50 answers of the current RAG generation and my blind labels. Phase B asks: (1) can an LLM judge stand in for my labels, (2) what does it say about the
current generation, (3) is there a prompt that is better, and by how much.

## Results (all numbers come from files in `ml/eval/llm_judge/reports/`; details and the list of limits in `ml/eval/llm_judge/README.md`, section 8)
* **Human labels (current generation, 50 answers):** overall pass 41/50. Invented details are rare (2 of 50 answers unfaithful, none in test); the weak spot is picking venues that fit only part of the query.
* **Judge (`gemini-3.5-flash`, prompt J2, frozen before test) against the human labels, test split (30):** overall agreement 0.70 [0.53-0.87] against 0.87 for "always pass", kappa 0.15 [-0.17-0.49], 2 false pass / 7 false fail.
  On all 50: kappa 0.20 [-0.07-0.45]. **The judge is a strict, coarse detector, not a substitute for a human.** Reading the disagreements one by one, in most of them the judge follows the written rubric and I was more forgiving; in a few I was stricter than the rubric or filed the complaint under the wrong criterion.
* **Synthetic test:** the judge flags 12 of 12 answers with an injected fabricated fact and 1 of 12 untouched controls (kappa 0.83 [0.55-1.00]).
* **Prompt variants, judged by the frozen J2 on all 50 queries (overall pass):** current 33, **v1 "strict fit" 40**, v2 "cite and abstain" 37 of 49 judged (one answer with a wrong JSON key, counted as a format failure).
  v1 vs current, paired: 10 answers fail to pass, 3 pass to fail, +0.14 [+0.02-+0.28], sign test p = 0.09, so **not clearly significant**. Part of the gain is mechanical: v1 returns fewer venues (1.8 against 2.7) and more empty answers (11 against 6);
  among answers that recommend something the pass share is 29/39 against 27/44.
  The blind manual check then went the other way (see below).

## Manual check (blind, 10 answers, 7 of them chosen among those the judge moved from fail to pass)
I preferred the current prompt in 5, v1 in 1, equal in 4; the judge's direction agreed in 0 of 6 preferences. In all five cases where I preferred v0, v1 had returned an empty list or one venue.
So the judge-measured gain of v1 is **not confirmed** by a human look, and what differs is the policy on abstention (see README 8.8). **I do not recommend switching to v1.**

## Option (NOT applied, not recommended on this evidence): `RAG_PROMPT_VARIANT` behind the existing flag
No production code is changed in this PR. If the question of abstention is decided differently later, a follow-up PR could:
* add `RAG_PROMPT_VARIANT` (env, default `v0`) next to `SEMANTIC_SEARCH_ENABLED` in `backend/app/routers/semantic.py`; with `v0` the behaviour is byte-for-byte the current one;
* with `v1`, use the text of `prompts.VARIANTS["v1"]` instead of `RAG_PROMPT` (the output contract is the same JSON array, `[]` allowed, so `parse_rag_answer` is unchanged);
* keep the existing fallback: an empty or unparseable answer still falls back to plain retrieval;
* be switched on only for the local/dev process first. A product question stays open and is the author's to decide: with `v1`, empty answers are more frequent, and the API turns them into plain retrieval without reasons.

## What this PR changes
* `ml/eval/llm_judge/`: `judge.py` and `agreement.py` (earlier commits), `variants.py` (comparison of the variants with the frozen judge), `manual_check.py` (blind A/B list of 10 answers and its scoring), reports (aggregates only), README section 8.
* `ml/README.md`: section "Evaluating the generated answers".
* Tests in `ml/tests/` (fake Gemini, no key, no database).

## Safety
No secrets or personal data. Raw answers, labels and judge outputs are git-ignored (`ml/eval/llm_judge/*.jsonl`, `human_labels*.json`, `judge_results_*.json`, `disagreements_*.md`); only aggregates are committed.
No production database, Vercel setting or production variable was touched; backend code is unchanged. Gemini requests: 364 of the 400 in the counter (plus 2-3 unrecorded failed attempts); the plan moved from the free tier (20 requests a day for the judge model) to a paid tier.

## How to check
`cd ml; pytest tests -q`; `python ml/eval/llm_judge/variants.py` and `python ml/eval/llm_judge/agreement.py agree --split test` re-compute the tables from the saved judge outputs without any request.
