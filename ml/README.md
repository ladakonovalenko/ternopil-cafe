# TernopilCafes — ML, embeddings and RAG

Data-science and retrieval-augmented-generation (RAG) work built on top of a **live production site**,
[ternopilcafes.com](https://ternopilcafes.com) — a venue-discovery app for Ternopil, Ukraine (FastAPI + Neon Postgres + React),
whose natural-language search currently asks Gemini to pick venues out of a prompt that contains *the whole catalogue*.

This module answers three practical questions with measurements instead of opinions:

1. **What does the data say?** (EDA of venues, reviews and traffic)
2. **Is there a learnable signal?** (a properly validated model, including an honest "no" when the data is too small)
3. **Is RAG worth it?** (semantic search with pgvector + a RAG endpoint, compared with the existing approach on recall, tokens, cost and latency)

> **Status of the numbers.** The notebooks in git are committed *without outputs* on purpose. The **Results** section below holds numbers from one real run:
> the dev-run on a Neon dev branch (a copy of production, 76 venues, 6 reviews) with real `gemini-embedding-001` embeddings and real Gemini calls (127 of the 300-request budget).
> Notebooks run without a database or key print a red banner and use a stand-in dataset; numbers from that mode are never quoted here.

## Architecture

```mermaid
flowchart LR
    subgraph Offline["Offline (dev branch only)"]
        DB[(Neon DEV branch)] -->|read-only SELECT, anonymised| EXP[export_data.py]
        EXP --> CSV[ml/data/*.csv]
        CSV --> EDA[01_eda] --> MODEL[02_rating_model]
        DB -->|venue text + hash| BUILD[build_embeddings.py]
        BUILD -->|RETRIEVAL_DOCUMENT, 768-d| GEMB[(Gemini embeddings)]
        GEMB --> PGV[(venue_embeddings<br/>pgvector + HNSW)]
        PGV --> NB3[03_rag_embeddings]
    end
    subgraph Online["Online: GET /search/semantic (behind a flag)"]
        Q[user query] --> EQ[embed query<br/>RETRIEVAL_QUERY]
        EQ --> KNN[top-k by cosine<br/>ORDER BY embedding &lt;=&gt; q]
        PGV -.-> KNN
        KNN -->|mode=retrieve| OUT[results + score]
        KNN -->|mode=rag| GEN[Gemini writes reasons<br/>only for the k venues]
        GEN --> VAL[drop ids not retrieved]
        VAL --> OUT
        EQ -. Gemini embedding error .-> FB[current search<br/>all venues in prompt]
        KNN -. pgvector / empty table error .-> FB
    end
```

## What is in the repo

| Path | Purpose |
|---|---|
| `scripts/export_data.py` | Read-only, anonymising export of venues / reviews / hourly page views from the **dev** branch |
| `notebooks/01_eda.ipynb` | Cleaning, 8 figures, auto-generated takeaways |
| `notebooks/02_rating_model.ipynb` | Leakage-safe modelling: price-level classification, rating regression only if there is enough data |
| `notebooks/03_rag_embeddings.ipynb` | Embeddings, similarity map, lexical-vs-dense retrieval, cost/latency model |
| `eval/queries.json` | 15 Ukrainian evaluation queries with rule-based (silver-standard) relevance |
| `eval/gold_queries.json`, `eval/gold_labels.json` | 25 colloquial queries and **blind-annotated** relevance labels (strict + borderline) used for the gold evaluation |
| `scripts/apply_migration.py` | Applies `migration-pgvector.sql` to the **dev** branch only (no `psql` needed), then verifies extension and index |
| `scripts/build_embeddings.py` | Incremental, budget-guarded embedding build into `venue_embeddings` (dev only) |
| `scripts/preflight.py` | Read-only readiness check before the dev-run: env, host guard, connection, pgvector, migration, embedding count, Gemini budget |
| `scripts/dev_latency.py` | Times the real RAG request on the gold queries: query embedding, pgvector (connect + search), generation; plus the all-venues baseline; p50/p95 and measured tokens. Read-only, resumable, budgeted |
| `scripts/run_local_backend.py` | Starts the backend on your machine against the **dev** branch with `SEMANTIC_SEARCH_ENABLED=true` for that process only |
| `scripts/smoke_semantic.py` | 12 queries x 2 modes against the **local** backend (refuses non-local hosts); saves `eval/smoke_results.json` |
| `scripts/devguard.py`, `scripts/budget.py` | Shared safety: dev-vs-production check (string, host, optional `PROD_DB_HOST_HINT`) and a persistent Gemini request counter (cap 300) |
| `scripts/resume_line.py` | Prints the CV line from `data/gold_summary.json` (written by notebook 03 only for real Gemini embeddings; never for the stand-in) |
| `eval/llm_judge/` | Evaluation of the *generated text* of RAG answers: 50 queries, rubric, blind human labels, an LLM judge checked against them, generation prompt variants (see section "Evaluating the generated answers") |
| `../backend/migration-pgvector.sql` | `vector` extension, `venue_embeddings` table, HNSW cosine index |
| `../backend/app/embedding_text.py` | The single source of truth for the embedding text, hash and SQL (shared by API and script) |
| `../backend/app/routers/semantic.py` | `GET /search/semantic?q=&k=&mode=retrieve\|rag` |
| `tests/`, `../backend/tests/` | Offline tests (no network, no database) |

## Problem → Data → EDA

**Data.** ~75 venues (category, district, tags, description, price level, coordinates), a sparse reviews table, and page views.
Personal data never leaves the database: `author_name`, `ip_hash` and `edit_token` are never selected; page views are exported only as hourly aggregates;
review text is scrubbed of phones, e-mails, links and handles.

**EDA** (`01_eda.ipynb`) looks at rating and review-count distributions, ratings by district and tag, traffic trend and weekday × hour heat-map,
most-viewed venues, correlations and review vocabulary. The key constraint it exposes is **sparsity**: most venues have very few reviews,
which shapes every modelling decision below.

## Model (`02_rating_model.ipynb`)

* **Leakage first.** `avg_rating` and `reviews_count` are *denormalised aggregates of the reviews table*; using them as features of a rating model would leak the target.
  The notebook recomputes the target from raw reviews, uses only features known when a venue is created, and **demonstrates** the leak (AUC jumps to ~1.0) so the failure mode is visible.
* **Feasibility gate.** A rating regression only runs if ≥ 30 venues have ≥ 3 reviews; otherwise the notebook says so and stops, rather than printing precise-looking noise.
* **Primary task, always available:** price level (budget vs. `$$`+) from category, district, tags, description TF-IDF and simple counts.
* **Method:** 20 % locked test set, repeated stratified CV, `Pipeline` + `ColumnTransformer`, dummy baseline, logistic regression and random forest,
  train-vs-validation gap, validation/learning curves, permutation importance on raw columns, test set looked at once.

## Embeddings and RAG

* **Model:** `gemini-embedding-001`, truncated to **768** dimensions (Matryoshka; recommended size, below pgvector's 2000-d HNSW limit), L2-normalised.
  Venues use `RETRIEVAL_DOCUMENT`, queries `RETRIEVAL_QUERY`. Model and size are env-configurable (`EMBEDDING_MODEL`, `EMBEDDING_DIMENSIONS`).
* **Store:** `venue_embeddings(venue_id, embedding vector(768), content_hash, model_name)` with an **HNSW** cosine index. The hash makes the build incremental.
  At ~75 rows an exact scan is instant; the index is there for the scale story, not for today's speed.
* **Query:** the vector is passed to asyncpg as a *text literal* and cast in SQL (`$1::text::vector`), because asyncpg has no codec for `vector` and rejects a Python list
  (a string literal is accepted; verified against pgvector 0.8). Alternative: register a codec with the `pgvector` package.
* **RAG mode:** the generator sees only the retrieved venues; ids it returns that were not retrieved are dropped, and names/scores come from the database, not from the model.
* **Safe by construction:** behind `SEMANTIC_SEARCH_ENABLED` (default off → `404`), same 5-minute cache and 10 req/min limit as the existing search,
  and errors from the **embedding call or from pgvector** (extension/table missing, SQL error, empty table) fall back to the existing search.
  The fallback does **not** cover an unavailable database: that returns `500`, exactly as the old `POST /search` does (the rate limiter also needs the DB).
  If Gemini is down entirely, the fallback (which also calls Gemini) fails with the same `503`/`502` as the old search. In `rag` mode a *generation* error degrades to plain retrieval instead.

## Evaluation methodology

Retrieval quality is measured two ways, deliberately:

1. **Silver standard** (`eval/queries.json`, 15 queries): relevance is defined by *rules* over tags, category and description. Those fields are also part of the embedded text,
   so the task is easier than reality and the scores are optimistic.
2. **Gold standard** (`eval/gold_queries.json` + `eval/gold_labels.json`, 25 queries): colloquial Ukrainian queries (atmosphere, location, purpose, cuisine, three multi-condition,
   three with few or no answers), at most five sharing a topic with the rule-based set (flagged `overlaps_rule_based`).
   * **Blind annotation.** The labels were written *before* any search, RAG or evaluation code was run, without reading the rule definitions, and committed first
     (see the git history of `ml/eval/`). Each query has a one-sentence criterion; labels are **strict** (stated in the description or address) or **borderline**
     (plausible but not stated). Borderline venues count as misses in the headline numbers and as hits in a lenient sensitivity analysis.
   * **The annotator is an LLM (Claude), not an independent human**, working from the short venue descriptions only (no tags, districts or opening hours).
     The labels were then spot-checked by the repository owner with `spotcheck()` in notebook 03 (random queries printed with their labels) and **one label was changed**
     (q10: DIM Bakery, relevant → borderline, because its description does not mention made-to-order cakes). The review is a spot-check, not a second full annotation;
     see the commit `ml: human review of gold labels`.
   * **Metrics:** Precision@k, Recall@k (capped at k/|R| when |R| > k), Hit@k for k = 3, 5, 10, and MRR, with **95 % bootstrap confidence intervals** resampling queries.
     With about 24 scored queries the intervals are wide; that is the honest uncertainty.
   * A query with no relevant venue ("vegan menu") is not scored; instead the notebook checks whether its best similarity is clearly lower than for queries that do have answers.
   * **Matching.** Labelled venues are matched to the dataset by exact normalised name, then by coordinates (within 40 m), then, among venues sharing a building, by address or the clearly most similar (also transliterated) name, because the labels spell some venues in Latin ("Kafe Druh") and the production database in Ukrainian. In the real run 66 of 67 labelled venues matched; the one that did not ("Ternozavr", вул. Об'їзна, 12) is not in the database copy at all (no venue with that name or address), so it stays relevant in the labels but cannot be retrieved, so q20 and q25 have slightly lower ceilings. This affects 2 of 24 scored queries.
   * **Error analysis.** For the worst queries the notebook derives hypotheses automatically (data gap, capped by k, label strictness, vocabulary gap, ranking).

The notebook also reports how much the rule-based labels overstated the scores (unpaired over all queries, and label agreement on topic-matched pairs).

## Results

One real run, 2026-12-23: Neon dev branch (copy of production, 76 venues, 6 reviews), `gemini-embedding-001` (768-d, cosine, pgvector HNSW), `gemini-3.1-flash-lite` for generation.
Mean [95 % bootstrap CI over queries, 5000 resamples, seed 7]. Numbers are exactly those printed by notebook 03 and stored in `ml/data/gold_summary.json` (git-ignored).

### Retrieval, gold set (24 scored queries, blind LLM labels, borderline = miss)

| | lexical TF-IDF | dense (Gemini + pgvector) |
|---|---|---|
| Precision@5 | 0.29 [0.19, 0.40] | 0.37 [0.27, 0.47] |
| Recall@5 | 0.49 [0.34, 0.64] | 0.58 [0.45, 0.71] |
| Hit@3 | 0.67 [0.46, 0.83] | 0.92 [0.79, 1.00] |
| MRR | 0.56 [0.41, 0.71] | 0.78 [0.64, 0.91] |

**Paired difference dense - lexical (same queries):**
Recall@5 +0.08 [-0.03, +0.21] (includes 0), Precision@5 +0.08 [0.00, +0.16] (the lower edge is 0 up to rounding, so not shown to be real), MRR +0.22 [+0.07, +0.38] (excludes 0).
**What can be claimed:** dense retrieval ranks the first relevant venue higher (MRR). A gain in Precision@5 / Recall@5 is plausible but **not established** with 24 queries.
With borderline venues counted as relevant (lenient), dense / lexical: P@5 0.48 / 0.38, R@5 0.47 / 0.42, MRR 0.83 / 0.64, Hit@3 0.96 / 0.67.

### Silver (rule-based) set, 14 scored queries: optimistic, do not quote as the headline

Dense / lexical: P@5 0.74 / 0.60, R@5 0.36 / 0.29, MRR 0.96 / 0.83; paired P@5 +0.14 [+0.01, +0.29].
The rules overstated dense P@5 by +0.38 [+0.18, +0.56] compared with the gold labels (unpaired, different query sets). This is why the gold set exists.

![Same retrievers scored with rule-based and with gold labels; whiskers are 95 % bootstrap CIs](figures/rag_gold_vs_rules.png)

### Other retrieval checks

* The answer-less query ("vegan menu", q24) cannot be separated by a similarity threshold: its best cosine is 0.695 versus a median of 0.710 over answerable queries (range 0.652-0.755); it is above only 29 % of them.
* The nearest neighbour of a venue has the same category for 87 % of venues (majority-class baseline 43 %).
* pgvector top-5 equals the in-memory numpy top-5 for 25 of 25 queries.
* Automatic error analysis of the weak queries: vocabulary gap 12, label strictness 10, ranking 3, data gap 2. Worst: q04 (first relevant venue at rank 39), q10, q20, q14, q19.

### RAG versus "all venues in the prompt" (gold queries, measured)

| Question | all venues in prompt | RAG top-5 |
|---|---|---|
| Answer precision / recall (gold) | 0.60 [0.50, 0.71] / 0.77 [0.66, 0.87] | 0.61 [0.46, 0.76] / 0.55 [0.42, 0.69] |
| Input tokens per query (76 venues) | about 12,900 | about 1,000 (13x fewer) |
| Cost per 1,000 queries (assumed list prices, not re-verified) | $3.58 | $0.44 (88 % cheaper) |
| Latency p50 / p95, s | 1.90 / 4.89 (generation only) | 1.82 / 3.66 total = embed 0.35 + pgvector 0.47 + generation 1.00 |

![Where the time goes: median latency of the RAG request split into embedding, pgvector and generation, versus the all-venues prompt](figures/rag_latency_breakdown.png)

RAG's recall is capped by retrieval (R@5 0.58), which is why its answer recall (0.55) is below the all-venues prompt (0.77). At 76 venues RAG wins on cost, not on quality; stuffing the catalogue is still reasonable at this size.
One all-venues call took 56.6 s with no retry (a genuine Gemini latency spike); it inflates the mean (4.4 s) but not the percentiles. The free Gemini tier also returned several 503 "overloaded" responses; the scripts retry them and the retry pauses are excluded from the latency numbers.

### Endpoint smoke test (local backend, dev branch, flag on for that process only)

24 of 24 requests answered with HTTP 200 (12 queries x 2 modes). The off-topic query ("buy a phone") correctly fell back to plain `semantic` search; one RAG answer came back without explanations. Median latency: retrieve 1.24 s, RAG 2.4 s (the very first RAG call took 16.8 s: cold start).

### Models on the tabular data (notebook 02, real dev data)

| Question | Result |
|---|---|
| Rating model | **not feasible**: 0 venues have 3 or more reviews (the gate needs at least 30 such venues; the dev branch has 6 reviews on 5 venues). The notebook reports this instead of fitting a model |
| Price-level model (76 venues, budget vs. not) | best model Random forest, repeated-CV ROC-AUC **0.816** versus 0.50 for the majority-class baseline (baseline accuracy 0.75); fold-to-fold std about 0.11 |
| Is it more than "restaurants cost more than cafes"? | **No, not shown.** Category alone reaches AUC 0.821, so the model does not beat a one-feature rule. The strongest single tag ("кава") reaches 0.82 |
| Does price vocabulary in the text leak the label? | No: removing it changes CV ROC-AUC by -0.001 (0.853 to 0.852), well within noise; no single feature exceeds the 0.85 proxy threshold |
| Leakage demonstration | adding the denormalised price column gives ROC-AUC 1.000 against 0.816 for the honest model |

Figures are written to `ml/figures/` when the notebooks run on real data (`eda_*.png`, `model_*.png`, `rag_*.png`).

## Evaluating the generated answers (LLM-as-judge)

Retrieval is measured by recall@k and MRR above. What the generator then *writes* about the retrieved venues is a separate question: does it invent details, does it
recommend venues that do not fit, does it say "nothing fits" when that is true? Details, code and logs: `eval/llm_judge/README.md`.

**Method.**
1. 50 Ukrainian queries (25 gold + 25 new: simple, complex, colloquial, detail probes, no-answer, odd), a fixed stratified **dev (20) / test (30)** split.
2. A written rubric with four pass/fail criteria: faithfulness (every factual claim is supported by *that* venue's data), relevance (every pick fits *all* conditions of the query),
   completeness (nothing obvious missed; `[]` is correct when nothing fits), language. Overall = faithfulness AND relevance.
3. The current generation's 50 answers were labelled **blind by the author** (shuffled, no judge, no kind or split shown) before any judge ran.
4. An LLM judge (`gemini-3.5-flash`, temperature 0, claim-level faithfulness, deterministic checks in code) scored the same answers. Its prompt was tuned on **dev only** (two versions, both logged),
   frozen, and run on **test once**.
5. Agreement with the human labels: percent agreement next to the "always pass" baseline, Cohen's kappa, confusion matrix (false pass / false fail), bootstrap 95% intervals.
6. Only then the frozen judge compared three generation prompts on all 50 queries, and a 10-answer blind manual check is prepared for the best one.

**Results** (positive class = fail; brackets are 95% intervals; all numbers are in `eval/llm_judge/reports/` and `eval/llm_judge/README.md`):

| | result |
|---|---|
| Human labels, current generation | overall pass 41/50 (0.69-0.90); faithfulness 48/50, relevance 41/50, completeness 38/50 |
| Judge vs human, **test (30)**, overall | agreement 0.70 [0.53-0.87] against 0.87 for "always pass"; kappa 0.15 [-0.17-0.49]; 2 false pass, 7 false fail |
| Judge vs human, all 50, overall | agreement 0.68 [0.54-0.80]; kappa 0.20 [-0.07-0.45]; 4 false pass, 12 false fail |
| Judge, synthetic test of invented details | flags 12 of 12 injected fabricated facts; agreement 0.92, kappa 0.83 [0.55-1.00] on 24 answers |
| Generation prompts, judged overall pass (50 queries) | current 33; "strict fit" 40; "cite and abstain" 37 of 49 judged (one format failure) |
| "strict fit" vs current, paired | 10 answers fail to pass, 3 pass to fail; +0.14 [+0.02-+0.28], sign test p = 0.09 |
| Blind manual check of 10 answers (7 of them changed fail to pass by the judge) | the author preferred the current prompt in 5, "strict fit" in 1, equal in 4; the judge's direction agreed in 0 of 6 preferences |

**What can and cannot be said.**
* The judge is a **strict, coarse detector**, not a replacement for a human: against the blind labels its kappa is small and its interval contains 0. Reading the disagreements one by one,
  most of them are cases where the judge applies the written rubric literally and the labeller was more forgiving (an unconfirmed meeting room, "vegan" for a lactose-free menu, closing at 22:00
  for "late at night"), and a few where the labeller was stricter than the rubric or filed a complaint under the wrong criterion.
* The judge reliably finds blunt *invented* details (12/12), which the real data cannot test: the current generator rarely invents (8 of 259 claims unsupported); its typical problem is
  recommending venues whose data does not confirm every condition, and padding the list to five.
* The "strict fit" prompt looks better by the judge, but the gain is not clearly significant on 50 queries, it is partly mechanical (fewer picks, more empty answers: 11 against 6),
  and the blind manual check **did not confirm it**: the author preferred the current prompt where it returned several venues and v1 returned none or one. The disagreement is about whether to answer
  "nothing fits" or to offer a plausible venue, which is a product decision. No variant is recommended for production; the code is unchanged.
* Limits: 50 queries and 9 human fails; the judge and the generator are the same model family; the author saw all answers when writing the variants; the judge was tuned on 20 answers.

## Limitations (read these before quoting any number)

* **Tiny data.** 76 venues, 6 reviews. Confidence intervals are wide; the locked test set has ~15 rows, so one venue moves the score a lot.
* **Silver-standard relevance.** Relevant venues in section 4 of the notebook are defined by rules over tags/category/description, which are also part of the embedded text → those scores are optimistic.
* **The gold labels come from an LLM annotator, not an independent human**, and from short descriptions only (no opening hours, tags or districts), so some queries (late-night, vegan) have a data gap by design. ~24 scored queries still give wide intervals. The owner's spot-check changed one label; it was not a second full annotation, so treat the labels as reviewed but not independently validated.
* **RAG's win at this scale is mostly cost.** With ~75 venues the whole catalogue fits in a prompt; RAG becomes *necessary* when the catalogue outgrows the context window,
  when cost/latency must stay flat as it grows, or when long prompts hurt accuracy.
* **RAG adds a failure mode:** if retrieval misses the right venue, the LLM cannot recover it. This is why recall@k is tracked and the fallback exists.
* **New venues are invisible to semantic search until `build_embeddings.py` is re-run** (it only re-embeds changed rows). A trigger on create/update is a natural next step.
* Token counts in the Results section are measured (`dev_latency.py`); the prices used for the cost row are assumed list prices and should be verified before quoting the dollars.
* Reviews are not part of the embedded text (too sparse, change often).

## How to run (Windows PowerShell)

Prerequisites: Python 3.10+, Git, a Neon **dev branch** of the production database, a Gemini API key.

```powershell
# 1. Environment (from the repository root)
cd ml
python -m venv .venv
.\.venv\Scripts\Activate.ps1
#   If PowerShell blocks the script:  Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned
python -m pip install --upgrade pip
pip install -r requirements-ml.txt

# 2. Configuration
Copy-Item .env.example .env
notepad .env        # DEV_DATABASE_URL = Neon DEV branch string, GEMINI_API_KEY = your key

# 3. Export data (read-only SELECTs) -> ml/data/
cd ..
python ml/scripts/export_data.py

# 4. EDA and the model
jupyter lab ml/notebooks          # run 01_eda and 02_rating_model (Kernel > Restart & Run All)

# 5. Embeddings (DEV branch ONLY)
python ml/scripts/preflight.py                      # read-only: shows the target host, key, budget; fix every FAIL first
#    a) apply backend/migration-pgvector.sql to the DEV branch (asks for confirmation; or paste it into the Neon SQL Editor on the dev branch)
python ml/scripts/apply_migration.py
#    b) see the plan, then build (3 Gemini requests for 75 venues)
python ml/scripts/build_embeddings.py --dry-run
python ml/scripts/build_embeddings.py

# 6. Try the endpoint locally against the DEV branch (two terminals, both at the repo root)
#    terminal A: the backend, with the flag on for THIS process only (needs uvicorn: backend\.venv\Scripts\pip install "uvicorn[standard]")
backend\.venv\Scripts\python ml\scripts\run_local_backend.py
#    terminal B: 12 queries x 2 modes, spaced out for the 10-requests-per-minute limit (~4 minutes) -> ml/eval/smoke_results.json
python ml/scripts/smoke_semantic.py

# 7. Real latency and measured tokens on the gold queries (3 Gemini requests per query)
python ml/scripts/dev_latency.py --limit 2          # a trial first
python ml/scripts/dev_latency.py                    # all 25; safe to re-run, finished queries are never repeated

# 8. RAG notebook (uses ml/data/embeddings.parquet and dev_run.json); Kernel > Restart & Run All
#    Optional, section 5 only: measured comparison on the 15 rule-based queries (28 requests):  $env:ML_RUN_LLM_EVAL = "1"
#    To review the gold labels: run the spotcheck() cell (different queries: $env:ML_SPOTCHECK_SEED = "2")
jupyter lab ml/notebooks                            # run 03_rag_embeddings
python ml/scripts/resume_line.py                    # the CV line with your real numbers
python ml/scripts/budget.py                         # Gemini requests used (cap 300 for the whole dev-run; expected total about 145)

# 9. Tests
cd ml; pytest
cd ..\backend; pytest
```

**Safety, enforced in code:** only `DEV_DATABASE_URL` is read and the scripts abort if it equals `DATABASE_URL` or points at the same host
(a Neon `-pooler` suffix is ignored); optionally add `PROD_DB_HOST_HINT=<production host only>` to `ml/.env` for one more check;
`dev_latency.py` uses the database `READ ONLY`; `smoke_semantic.py` refuses any address that is not local; all Gemini scripts share one persistent counter with a cap of 300 requests; the export runs in a `READ ONLY` transaction;
`build_embeddings.py` writes to one table (`venue_embeddings`) and has `--dry-run` and a hard `--max-requests` cap; `ml/data/` and all `.env*` files are git-ignored;
pandas / scikit-learn / jupyter exist only in `requirements-ml.txt`, never in the backend.

Optional **integration tests** (exporter, migration, upsert, asyncpg vector search, the HTTP endpoint) run against a real Postgres with pgvector.
They create a throw-away schema and drop it afterwards; use a *direct* (non-pooled) connection string:

```powershell
$env:ML_TEST_DATABASE_URL = "postgresql://user:password@host/dbname?sslmode=require"
cd ml; pytest                                                  # exporter + pgvector tests
cd ..\backend; pytest tests/test_semantic_pgvector_integration.py   # endpoint against real pgvector
```
