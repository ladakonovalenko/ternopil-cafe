# eval: tooling to evaluate the text of RAG answers with an LLM judge (phase A)

## Why
Retrieval is already evaluated (recall@k, MRR on the gold labels). The text the generator writes about the retrieved venues is not. This PR adds the tools
to measure it the careful way: my own blind labels first, an LLM judge second, and a check of the judge against my labels before it is used to compare prompts.

## What is in it (`ml/eval/llm_judge/`)
* `README.md`: how the answer is produced today (read from `backend/app/routers/semantic.py` and `search.py`), what is evaluated, the request budget, the judge model choice.
  Notable finding: in RAG mode an empty answer (`[]`) silently becomes plain retrieval without reasons, so the system cannot tell the user "nothing suitable"; the old
  search does not validate the ids the model returns, RAG mode does.
* `queries.json` + `build_queries.py`: 50 Ukrainian queries (25 gold + 25 new: simple, complex, colloquial, detail probes, no-answer, odd), fixed stratified dev (20) / test (30) split.
* `RUBRIC.md`: faithfulness, relevance, completeness, language with pass/fail examples taken from real venue descriptions.
* `generate_answers.py`: retrieves the top-5 from the exported snapshot (no database), builds the backend's RAG prompt, calls the generator, parses with the backend's own
  `parse_rag_answer`, caches by query and prompt version.
* `label.py` + `label_ui.html`: local, blind labelling tool (127.0.0.1 only, shuffled order, no kind/split/judge shown).
* `judge.py`: claim-level faithfulness judge (different and larger model, temperature 0, JSON) plus free deterministic checks. Refuses to run before all answers are human-labelled.
* `ml/scripts/budget.py`: `ensure()` for a separate request counter (cap 400) so the earlier dev-run counter is untouched.

## What is NOT in it
No answers were generated and no judge was run: that needs a Gemini key, which the sandbox this was written in does not have. Every result and every number are still to be produced (Phase B).
No backend code was changed. Nothing touches the production database or any database (the snapshot from the dev-run is used).

## How to check
`cd ml; pytest tests/test_llm_judge.py` (fake Gemini; also drives the labelling server over HTTP and checks blindness, Host/header protection, caching and the budget).
The labelling UI was also exercised in a headless browser (rendering, saving, the done banner, text rendered as text).

## Safety
No secrets or personal data. `ml/data/` stays git-ignored. Gemini budget: its own counter, about 342 requests planned of 400.
