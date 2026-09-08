# Crypto Event Intel: batch-first refactor

A refactor of the supplied project, not a deployed service. Twelve existing runtime
files were changed and four core files added. Original app modules, `main.py`,
requirements and export utilities are retained. Old nested exports from the snapshot
are not executable source and are intentionally excluded.

## What now runs

```text
Every 600 seconds, with an overall cycle deadline and no overlap:
RSS / optional Parallel / optional Telegram text
    -> local freshness, URL, promotion and obvious-noise filters
    -> durable content-hash dedup + queue (changed URL content is allowed)
    -> bounded batch triage: facts + relevance + importance in ONE request
         REMOVE or importance < 7 -> archive decision, no embedding/Heavy
         malformed/missing result -> retry, never silently discard
    -> native Gemini batch embeddings for important candidates only
    -> conservative event identity + factual state comparison
         same event/state -> no Heavy
         new event or changed facts -> one Heavy analysis per event group
    -> Kimi -> DeepSeek -> Nemotron -> Groq -> optional Gemini fallback
    -> atomic analysis + predictions + persistent alert outbox
    -> Telegram delivery confirmation + retained prediction observer
```

This is synchronous multi-item batching, NOT the provider's asynchronous Batch API.
Do not expect an asynchronous Batch API pricing discount. Heavy stays per EVENT to
avoid mixing unrelated assets, evidence and predictions in one large answer.

## Install and run

Python 3.10+ (syntax/unit checks in this delivery used Python 3.12).

```sh
python -m venv .venv
# Linux/macOS:
. .venv/bin/activate
# Windows instead: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
# Edit .env: set authorized API credentials and a Telegram bot token/chat ID.
python -m unittest discover -s tests -v
python main.py
```

Optional Telegram channel ingestion requires `pip install telethon` and a Telethon
user session login on its first run. Channel bootstrap reads up to 100 recent
messages; later polls paginate all messages after the persisted cursor, oldest first.
The cursor advances only after a message has been stored or recognized as a duplicate.
This source handles text/captions, not media transcription. Keep session files private.

Parallel is optional (`PARALLEL_ENABLED=true` and `PARALLEL_API_KEY`). It makes one
search call per cycle and uses returned excerpts. It no longer fetches every result
through the article scraper or ScraperAPI before filtering. This trades full-article
coverage for fewer HTTP requests; very brief excerpts may reduce analysis quality.
The original `article_fetcher.py` remains available but is not imported in production;
using that legacy module separately requires `trafilatura` and `beautifulsoup4`.

## Upgrade without losing existing data

1. Stop the old worker. Back up your database and `.env`. For SQLite, use
   `sqlite3.Connection.backup()` or copy a clean, closed database; do not ignore a
   live WAL file. Never run old and new workers on the same database simultaneously.
2. Extract this repo to a clean directory. Copy your configuration and backed-up
   database there, or configure an absolute `DB_URL` to the existing database.
3. Merge `.env.example` settings into your actual `.env`. **Change an existing
   `POLL_INTERVAL_SECONDS=120` to `600`**; existing environment values override defaults.
4. Install requirements and run the full tests. Validate model IDs and account access
   with your providers before starting the bot. Only the embedding API contract was
   checked against public documentation; generation-model access was not exercised.
5. Start a single worker from the repo root. Four new tables are created additively:
   `batch_jobs`, `alert_outbox`, `source_cursors`, `event_vector_models`.
   Existing tables are not dropped, rewritten, or migrated destructively.

Existing events, analyses, predictions and hashes remain. Old embeddings have no
reliable model provenance, so they are NOT compared to new vectors automatically.
This avoids false merges across incompatible embedding spaces, but can create a new
v2 event for a paraphrase of an old event. Exact historical hashes still deduplicate.
The new queue resumes v2 work; it does not automatically replay legacy pending/failed
rows, to avoid duplicate historical alerts. If migrating interrupted legacy work,
review and reconcile those rows separately before enabling the new worker.

The process lock is per working directory (`data/crypto_intel.worker.lock`). This
is a single-worker design, NOT a distributed queue: do not start workers in different
directories/containers pointing at the same database. SQLite gets foreign keys,
WAL and a 30-second busy timeout. For other DB engines install the corresponding
SQLAlchemy driver; those engines have not been integration-tested here.

## Key controls

| Setting | Default | Purpose |
|---|---:|---|
| `POLL_INTERVAL_SECONDS` | 600 | Fixed start-to-start polling slots; missed slots are skipped |
| `TRIAGE_BATCH_SIZE` | 20 | Maximum articles per screening request |
| `TRIAGE_CONTENT_CHARS` | 1400 | Per-article content excerpt for screening |
| `BATCH_MAX_INPUT_BYTES` | 48000 | Conservative raw UTF-8 input cap, including triage prompt |
| `BATCH_MAX_OUTPUT_TOKENS` | 12000 | Batch response allowance, not a promised token cost |
| `TRIAGE_MODEL_ATTEMPTS` | 2 | Sequential attempts for missing/invalid results only |
| `EMBEDDING_BATCH_SIZE` | 50 | Important candidates per native embedding HTTP request |
| `HEAVY_MIN_IMPORTANCE` | 7 | Heavy gate |
| `MAX_AI_REQUESTS_PER_CYCLE` | 40 | Actual AI HTTP attempt cap, including retries and key switches |
| `MAX_KEYS_PER_REQUEST` | 3 | At most three available keys tried for one logical request |
| `TRANSIENT_RETRIES` | 1 | At most one retry on the same key for 408/5xx/network errors |
| `MAX_JOBS_PER_CYCLE` | 200 | Bounded queue drain; excess remains persisted |
| `MAX_JOB_ATTEMPTS` | 5 | After five failed work attempts: inspectable dead letter |
| `RETRY_DELAY_SECONDS` | 600 | Retry base, exponential backoff capped at an hour |
| `CYCLE_PROCESSING_SECONDS` | 450 | Deadline for the AI/analysis phase |
| `SOURCE_TIMEOUT_SECONDS` | 90 | Per-source collection deadline |
| `MAX_NEWS_AGE_HOURS` | 6 | Discovery overlap; stale backlog also stops without AI |
| `REQUIRE_PUBLISHED_AT` | false | Allow unknown-date articles by default |
| `IDENTITY_SIM_THRESHOLD` | 0.92 | Similarity alone is insufficient: identity must also match |
| `EVENT_IDENTITY_WINDOW_HOURS` | 24 | Conservative event-matching window |
| `MAX_EVENT_CANDIDATES` | 5000 | Bound recent-event retrieval per drain |

A 6-hour discovery window does NOT reanalyze those same articles every 10 minutes:
stored normalized hashes eliminate repeats. It accommodates indexing delays and
feed outages. Set a shorter window if you accept missing late-published/indexed
stories. With unknown timestamps, freshness cannot be proven; set
`REQUIRE_PUBLISHED_AT=true` if that is unacceptable.

`STAGE_MODELS`, `STAGE5_MODELS` and legacy stage modules remain for compatibility;
they are NOT the active multi-model vote path. `TRIAGE_MODELS` is now the screening
fallback list. Event groups are analyzed in descending importance. Event assignment is intentionally serialized; the old
`PIPELINE_CONCURRENCY` setting no longer enables per-article fan-out.

## Retries, checkpoints, and failure semantics

Validated triage is checkpointed per ID before any fallback. Embeddings are cached
with a model/dimension key. Assignment and event update are atomic. Heavy results
are checkpointed against the exact grouped input IDs. Final analysis, predictions,
alert outbox and job completion share one transaction.

A malformed model response, missing ID, duplicate ID, failed embedding or exhausted
Heavy chain is retryable, not a REMOVE decision. Budget/time interruption returns
unfinished work without charging a failure attempt. Restart recovery retains valid
checkpoints. A valid Heavy abstention (`assets: []`) is stored and is not retried
forever. STALE/ALREADY_PRICED analyses do not create new predictions or alerts.

429 cools only the affected key, respecting Retry-After; other available authorized
keys can still be tried. 400/404/422 do not rotate through every key. Repeated
invalid-model/request responses cool that model for an hour. 408/5xx/network retry
on the same key only, rather than creating an account-wide retry storm. Keys sharing
a provider project may share quota; separate local pools do not create more quota.

The AI request counter excludes RSS, Parallel, Telegram and price HTTP calls.
It records attempts, not billed tokens; some providers may account batched items
against quota differently. Logs show the per-cycle attempt count and queue status.

Alerts are sent from an outbox independently of AI retries. `alerted=True` is written
only after Telegram confirms success. Delivery is **at least once**, not exactly once:
a crash or timeout after Telegram accepted a message but before DB acknowledgement
can result in a duplicate alert. Ten failed delivery attempts move an outbox row to
`dead`. Long alerts become safely shortened plain text; full analyses stay in the DB.

The Telegram `/status`, `/stats`, `/keys`, `/last`, and `/performance` commands are
restricted to the configured alert chat. `/start` is public to obtain your chat ID.
If that chat is a shared group/channel, its members can see the status reports.

### Inspect/requeue dead letters

Use a DB viewer to inspect `batch_jobs.last_error`, status, checkpoints and the
corresponding `news_items` row. Fix the model/configuration error first. With the
worker stopped, set ONLY reviewed jobs to `status='retry'`, `attempts=0`, and
`next_attempt` to current naive UTC; retain checkpoints unless they themselves are
incorrect. Do the equivalent for reviewed `alert_outbox` dead rows if appropriate.
Do not reset done jobs or delete event/analysis records to force a retry. This release
does not add an automated retention/deletion policy; monitor database growth.

## Measured local scenarios, not a savings guarantee

With mocked responses and short articles fitting 20 per batch:

* 100 unique low-importance articles: 5 triage calls, 0 embedding calls, 0 Heavy calls.
* 20 differently worded input records producing identical event facts: 1 triage call,
  1 native embedding request, 1 Heavy call for that event.
* With 100 important distinct events and a 7-request cap: 5 screening + 2 embedding
  attempts; Heavy work remains checkpointed for subsequent cycles.

For eligible articles, the old nominal path could use 1 embedding + 1 facts + 5
relevance + 5 importance calls before Heavy. Actual savings depend on content size,
filter yield, model validity, provider quotas and event diversity. Batch size is an
upper bound: multibyte or longer inputs can split into more requests. Strong filtering
and a single screening model reduce redundancy, but may lower recall or consensus
quality. Tune against a labeled sample of your own news rather than optimizing only
for fewer requests. No trading actions are executed.

## Tests and limitations

See `TEST_RESULTS.txt`. This delivery ran **57 tests: 52 passed, 5 skipped** and all
48 Python files compiled. No live API or real SQLAlchemy integration ran here: the
execution sandbox has no internet access and required runtime libraries were absent.
Tests explicitly use transport/import doubles and an in-memory repository double;
the five real SQLAlchemy persistence tests will run after the dependency is installed.
These unit tests are not evidence of working provider credentials or production DB
migration. Run the complete suite and a small real-source smoke test before rollout.

The original observer/price/performance modules were retained, not redesigned. They
use spot-price observations and their existing horizon behavior; delayed observations
are not historical candle reconstruction, and per-model Heavy attribution is not
added to the original performance tracker in this refactor. Relevance/novelty remain
heuristics, not financial ground truth. RSS/Parallel coverage is not an exhaustive
inventory of all crypto news. Old exporters may include locally added files, so review
an exported snapshot for credentials before sharing it.

## Provider reference checked

Google's public documentation confirms `gemini-embedding-2`, the synchronous
`batchEmbedContents` endpoint, ordered results, configurable dimensions and an 8192-token
per-input limit. This implementation uses `embedContentConfig.outputDimensionality`,
validates vector count/dimension/finite values and normalizes vectors locally.

* https://ai.google.dev/api/embeddings
* https://ai.google.dev/gemini-api/docs/embeddings
* https://ai.google.dev/gemini-api/docs/models/gemini-embedding-2

No claim is made that every generation-model ID retained from the original snapshot
is available to your account. Configure verified IDs in `.env`; unavailable providers
are skipped and invalid models fail over within the cycle request budget.
