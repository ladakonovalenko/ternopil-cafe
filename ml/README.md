# TernopilCafes — ML, embeddings and RAG

Data-science and retrieval-augmented-generation (RAG) work built on top of a **live production site**,
[ternopilcafes.com](https://ternopilcafes.com) — a venue-discovery app for Ternopil, Ukraine (FastAPI + Neon Postgres + React),
whose natural-language search currently asks Gemini to pick venues out of a prompt that contains *the whole catalogue*.

This module answers three practical questions with measurements instead of opinions:

1. **What does the data say?** (EDA of venues, reviews and traffic)
2. **Is there a learnable signal?** (a properly validated model, including an honest "no" when the data is too small)
3. **Is RAG worth it?** (semantic search with pgvector + a RAG endpoint, compared with the existing approach on recall, tokens, cost and latency)

> **Status of the numbers.** The notebooks in git are committed *without outputs* on purpose. The sandbox they were developed in had no access to the
> real database, so every executed result I saw came from a synthetic stand-in dataset and stand-in embeddings (the notebooks print a red banner in that mode).
> The **Results** section below is therefore a template: run the pipeline on your dev branch and paste your numbers.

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
| `scripts/apply_migration.py` | Applies `migration-pgvector.sql` to the **dev** branch only (no `psql` needed), then verifies extension and index |
| `scripts/build_embeddings.py` | Incremental, budget-guarded embedding build into `venue_embeddings` (dev only) |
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

## Results

Fill these in after running the pipeline on your dev branch (`03_rag_embeddings.ipynb` prints all of them). Do not copy numbers from a run in demo mode.

| Question | Metric | Value |
|---|---|---|
| Dense vs. lexical retrieval | Precision@5 / Recall@5 / MRR (n = _ queries) | _ / _ / _  vs  _ / _ / _ |
| Is the difference real? | 95 % bootstrap CI of ΔP@5 | [_, _] |
| Price-level model | CV ROC-AUC (best) vs. baseline 0.50 | _ |
| Rating model | feasible? (venues with ≥ 3 reviews) | _ |
| Tokens per query, 75 venues | all-venues prompt vs. RAG top-5 | _ vs _ |
| Cost per 1,000 queries | all-venues vs. RAG | $_ vs $_ |
| Latency (needs `ML_RUN_LLM_EVAL=1`) | median, all-venues vs. RAG | _ s vs _ s |

Figures are written to `ml/figures/` when the notebooks run on real data (`eda_*.png`, `model_*.png`, `rag_*.png`).

## Limitations (read these before quoting any number)

* **Tiny data.** ~75 venues, a handful of reviews. Confidence intervals are wide; the locked test set has ~15 rows, so one venue moves the score a lot.
* **Silver-standard relevance.** Relevant venues are defined by rules over tags/category/description, which are also part of the embedded text → retrieval scores are optimistic.
  A human-labelled set (≈ 30 min for 15 queries) is the best next upgrade.
* **RAG's win at this scale is mostly cost.** With ~75 venues the whole catalogue fits in a prompt; RAG becomes *necessary* when the catalogue outgrows the context window,
  when cost/latency must stay flat as it grows, or when long prompts hurt accuracy.
* **RAG adds a failure mode:** if retrieval misses the right venue, the LLM cannot recover it. This is why recall@k is tracked and the fallback exists.
* **New venues are invisible to semantic search until `build_embeddings.py` is re-run** (it only re-embeds changed rows). A trigger on create/update is a natural next step.
* Token counts are estimates unless `ML_RUN_LLM_EVAL=1` was used; the embedding price is from a third-party table and should be verified.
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
#    a) apply backend/migration-pgvector.sql to the DEV branch (asks for confirmation; or paste it into the Neon SQL Editor on the dev branch)
python ml/scripts/apply_migration.py
#    b) see the plan, then build
python ml/scripts/build_embeddings.py --dry-run
python ml/scripts/build_embeddings.py

# 6. RAG notebook (uses ml/data/embeddings.parquet)
#    Optional measured LLM comparison (~30 Gemini requests):  $env:ML_RUN_LLM_EVAL = "1"
jupyter lab ml/notebooks          # run 03_rag_embeddings

# 7. Try the endpoint locally against the DEV branch (backend/.env: DATABASE_URL = DEV string)
#    SEMANTIC_SEARCH_ENABLED=true
cd backend; uvicorn app.main:app --reload
#    http://localhost:8000/search/semantic?q=тиха%20кав'ярня&k=5&mode=rag

# 8. Tests
cd ..\ml; pytest
cd ..\backend; pytest
```

**Safety, enforced in code:** only `DEV_DATABASE_URL` is read and the scripts abort if it equals `DATABASE_URL`; the export runs in a `READ ONLY` transaction;
`build_embeddings.py` writes to one table (`venue_embeddings`) and has `--dry-run` and a hard `--max-requests` cap; `ml/data/` and all `.env*` files are git-ignored;
pandas / scikit-learn / jupyter exist only in `requirements-ml.txt`, never in the backend.

Optional **integration tests** (exporter, migration, upsert, asyncpg vector search, the HTTP endpoint) run against a real Postgres with pgvector.
They create a throw-away schema and drop it afterwards; use a *direct* (non-pooled) connection string:

```powershell
$env:ML_TEST_DATABASE_URL = "postgresql://user:password@host/dbname?sslmode=require"
cd ml; pytest                                                  # exporter + pgvector tests
cd ..\backend; pytest tests/test_semantic_pgvector_integration.py   # endpoint against real pgvector
```
