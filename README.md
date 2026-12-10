# Rezerv AI

The **WhatsApp AI** (`services/whatsapp_ai`): the Rezerv AI Orchestrator of the
specification. Shared helpers live in `packages/rezerv_common` (see
[Project layout](#project-layout)).

Rezerv Copilot, the read-only assistant for studio staff, is in its own repository
(`rezerv-copilot`) since 2026-11-26.

## WhatsApp AI

An internal FastAPI service that answers studio customers on WhatsApp (and later other
channels) on behalf of Rezerv studios. The Rezerv messaging gateway sends it one
customer text message at a time; it decides what to reply and returns a proposed text
reply, or nothing. The gateway decides whether to actually send it.

It never sends messages itself, never stores message text, and never touches the booking
database directly. For the full picture in plain language, read
[docs/system-overview.txt](docs/system-overview.txt).

## What it does

- Answers questions about opening hours, location, FAQ, class schedules, availability,
  prices and memberships, using only trusted data.
- Guides verified customers through booking a class, cancelling a booking and buying
  class credits, step by step with numbered menus and YES/NO confirmations. Each choice
  also comes as `response.choices`, which the gateway can send as a tappable WhatsApp
  list or reply buttons ([docs/gateway-integration.md](docs/gateway-integration.md)).
- Turns unknown numbers into leads, when the studio allows it: after browsing classes,
  the person is asked for consent, then their name and email, which go straight to
  Rezerv (`create_lead`, `update_lead`; never stored by the AI), and staff take over.
- Hands the conversation to staff (Need Attention) for complaints, refunds, medical
  questions, negative sentiment, suspected prompt injection, or anything it cannot
  handle safely.
- Stays silent when staff own the conversation, the AI is paused, or the studio is open
  and staff should answer.
- Speaks English, Thai, Chinese, Japanese, Indonesian, Malay and Filipino.

## Status

| Area | State |
|---|---|
| HTTP API, auth, limits, errors, logging | Done |
| Deduplication, ordering, workflow state (PostgreSQL / SQLite) | Done |
| Languages, prompt-injection guard, reply grounding | Done |
| Conversation rules, menus, handoffs, disclosure | Done |
| Booking, cancellation, credits workflows | Done, tested with fakes; **writes stay off** |
| Tappable choices (WhatsApp lists and buttons) | Done; **draft, pending gateway agreement** |
| New leads (consent, name, email for unknown numbers) | Done against the local MCP server; **Rezerv's lead tool and consent wording open** (D-16) |
| MCP client (Rezerv business tools) | Framework done; **waiting for Rezerv's tool list** (D-01 to D-03) |
| Studio configuration source | **Waiting for Rezerv** (D-05); the MCP server's `get_studio_profile` works meanwhile |
| Translations other than English | Drafts; **need native-speaker approval** (D-13) |

**Two levels of "ready", on purpose.** It refuses rather than inventing answers:
- **Messages** need a studio configuration source, the LLM and the database. Until then
  `POST /api/v1/ai/messages` returns `503 not_ready`. With them, greetings, hours,
  location and FAQ are answered; schedule, pricing and booking questions hand off to
  staff while MCP is missing.
- **`/ready`** also needs the MCP tool catalog, so it keeps returning 503 until the MCP
  tools are connected, even while messages already work.

Every open question is listed in
[docs/decisions-and-open-questions.md](docs/decisions-and-open-questions.md).

## Quick start

Requirements: Python 3.12, [uv](https://docs.astral.sh/uv/) 0.9+, Docker (for Compose).

```bash
cp services/whatsapp_ai/.env.example services/whatsapp_ai/.env   # then set INTERNAL_API_TOKEN to 32+ random characters
```

**Option A: Docker Compose (app + PostgreSQL)**

```bash
docker compose up --build                   # http://localhost:8001
WHATSAPP_AI_PORT=8005 docker compose up     # if port 8001 is already taken
docker compose down                         # stop; add -v to also delete the database
```

**Option B: run locally**

```bash
uv sync --all-groups
# In services/whatsapp_ai/.env: DATABASE_URL=sqlite:///./dev.db  (SQLite is for local use only)
# and either set MCP_URL to a running MCP server, or empty STUDIO_CONFIG_SOURCE=
# (the copied .env.example has STUDIO_CONFIG_SOURCE=mcp, which needs MCP_URL to start)
uv run uvicorn whatsapp_ai.main:create_app --factory --reload --port 8001 --no-server-header   # http://localhost:8001
```

**Check it is up**

```bash
curl http://localhost:8001/health           # {"status":"ok"}
curl http://localhost:8001/ready            # {"status":"not_ready"} until sources exist
```

**Send a test message**

```bash
curl -i -X POST http://localhost:8001/api/v1/ai/messages \
  -H "Authorization: Bearer $INTERNAL_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "business_id": "studio_101",
    "channel": "whatsapp",
    "conversation_id": "conv_001",
    "message_id": "msg_0001",
    "received_at": "2026-11-04T16:00:00+07:00",
    "correlation_id": "req_0001",
    "customer": {"external_id": "wa_abc123", "rezerv_customer_id": "customer_123", "customer_verified": true},
    "message": {"type": "text", "text": "What time do you open on Saturday?"},
    "recent_messages": [],
    "policy_context": {
      "ai_allowed": true, "human_takeover": false, "ai_paused": false,
      "state_version": 1, "staff_active": false, "studio_policy_version": "policy-v1"
    }
  }'
```

Without a studio configuration and an LLM this returns `503 not_ready`, which is expected
(see the two levels of "ready" above). The full contract, every field rule and
every error code are in [docs/api-contract.md](docs/api-contract.md).

## Try conversations locally (development only)

Studio settings and business data come from the Rezerv MCP server (the local development
server runs on this machine at port 8003). Approve its tools once, then point the service
at them:

```bash
uv run python -m whatsapp_ai.cli.snapshot_mcp_tools --output services/whatsapp_ai/dev/mcp_approved_tools.json
```

In `services/whatsapp_ai/.env`:

```
MCP_URL=http://127.0.0.1:8003/mcp
MCP_AUTH_MODE=bearer
MCP_AUTH_TOKEN=<the MCP server's token>
MCP_APPROVED_TOOLS_FILE=services/whatsapp_ai/dev/mcp_approved_tools.json
STUDIO_CONFIG_SOURCE=mcp
```

Review the snapshot before using it: the service calls only the tools in it, and refuses
a tool whose schema on the server changed. Every call needs the tool verified against the
server's catalog within `MCP_CATALOG_CACHE_SECONDS` (default 300); a changed or missing
tool, or an unreachable catalog, fails the call (a `tool_failure` handoff) before
anything is sent. Docker Compose mounts `services/whatsapp_ai/dev/` read-only and reaches
the MCP server through `host.docker.internal`. The request's `business_id` and
`policy_context.studio_policy_version` must match a studio the MCP server knows.

## Tests and checks

```bash
uv run pytest                 # offline, no credentials needed
uv run ruff check .
uv run ruff format --check .
```

CI ([.github/workflows/ci.yml](.github/workflows/ci.yml)) runs the same three checks on
every push to main and every pull request, with a PostgreSQL container so the store tests
run too, and builds the WhatsApp AI image. It needs no secrets; the live suites and the
AI evaluations below are run by hand.

The full conversation behaviour (menus, booking, handoffs, languages) is exercised by
the test suite with fakes, for example:

```bash
uv run pytest services/whatsapp_ai/tests/orchestration/test_commands.py services/whatsapp_ai/tests/workflows -v
```

PostgreSQL store tests run when `TEST_DATABASE_URL` is set:

```bash
docker run -d --rm --name orch-pg -p 55433:5432 -e POSTGRES_USER=orchestrator \
  -e POSTGRES_PASSWORD=orchestrator -e POSTGRES_DB=orchestrator_test postgres:16-alpine
TEST_DATABASE_URL=postgresql://orchestrator:orchestrator@localhost:55433/orchestrator_test uv run pytest
```

Opt-in live suites (never in CI):

```bash
RUN_LIVE_LLM_TESTS=1 LLM_MODEL=... LLM_API_KEY=... uv run pytest services/whatsapp_ai/tests/live -m live
RUN_STAGING_MCP_TESTS=1 MCP_URL=... MCP_AUTH_MODE=bearer MCP_AUTH_TOKEN=... uv run pytest services/whatsapp_ai/tests/live -m live
```

### AI evaluation (run before every prompt or model change)

[services/whatsapp_ai/tools/evaluation/cases.yaml](services/whatsapp_ai/tools/evaluation/cases.yaml) holds synthetic customer
messages with the expected intent, language and whether staff must handle them. A case
can also carry recent messages and the class details the classifier must extract from
them ("can I cancel this class?" after the AI named one). The
runner classifies each with the configured model and applies the service's own rules:

```bash
uv run python -m services.whatsapp_ai.tools.evaluation                                   # uses LLM_* from services/whatsapp_ai/.env
uv run python -m services.whatsapp_ai.tools.evaluation --compare services/whatsapp_ai/eval-results/<earlier>.json
```

It prints intent, language, sentiment and details accuracy (per intent and per language), missed and
needless staff handoffs, LLM failures, latency (p50/p95) and the cost of the run, then
lists every mistake, unsafe ones first. Each run is saved in `services/whatsapp_ai/eval-results/` (not
committed). The exit code is 1 when a message staff must handle would be answered by the
AI, or when intent accuracy is below `--min-intent-accuracy`. It makes one real model call per case. Add a case for every real-world mistake.

The replies have their own check, run before every reply prompt change.
[services/whatsapp_ai/tools/reply_evaluation/cases.yaml](services/whatsapp_ai/tools/reply_evaluation/cases.yaml)
holds reply requests (facts, tone, language, customer message). Each reply must pass the
grounding guard and the case's checks. English replies are also checked for robotic or
internal wording ("based on the information provided"), claims that the AI did something
("I've booked you"), "I can't book", hedging ("I'm not sure"), opening with a greeting,
markdown and emoji:

```bash
uv run python -m services.whatsapp_ai.tools.reply_evaluation --repeat 3
uv run python -m services.whatsapp_ai.tools.reply_evaluation --prompt reply_generation_v9   # the previous prompt, to compare
```

It prints every reply with the checks it failed and saves the run in
`services/whatsapp_ai/eval-results/`. The exit code is 1 when any case fails.

## Configuration

All settings are environment variables, or lines in `services/whatsapp_ai/.env` (this
service's own file); see [.env.example](services/whatsapp_ai/.env.example). Invalid
settings stop startup with a message that names the setting but never its value.

- **Staging and production** also require: a strong `INTERNAL_API_TOKEN`, a PostgreSQL
  `DATABASE_URL`, HTTPS `MCP_URL` with `MCP_AUTH_MODE` (and `LLM_BASE_URL` when one is
  set), an LLM model and key, `STUDIO_DAILY_LLM_BUDGET_USD` and `STUDIO_CONFIG_SOURCE`.
- **Production** refuses to start until the customer text is approved
  (`approved_for_production: true` in
  [services/whatsapp_ai/src/whatsapp_ai/localization/customer_copy.yaml](services/whatsapp_ai/src/whatsapp_ai/localization/customer_copy.yaml)).
- **Write flags** (`ENABLE_BOOKING_WRITES`, `ENABLE_CANCELLATION_WRITES`,
  `ENABLE_CREDIT_CHECKOUT`, `ENABLE_LEAD_CAPTURE`) cannot be turned on until Rezerv
  approves the matching tools. Lead capture also needs the studio's `lead_capture` action
  and an audience other than members only.
- **LLM:** Claude models (for example `LLM_MODEL=claude-haiku-5-5`) through Anthropic's
  official SDK. `LLM_BASE_URL` stays empty unless calls go through an approved proxy.
  `LLM_EFFORT` (`low` … `max`) sets the thinking effort; thinking counts toward
  `LLM_MAX_OUTPUT_TOKENS`, so give it room (default 1500).
- **MCP off** (local runs): leave `MCP_URL`, `MCP_AUTH_MODE` and `MCP_AUTH_TOKEN` empty.
  Business questions then hand off to staff. Docker Compose always sets `MCP_URL` (the
  MCP server on this machine, or `MCP_URL_IN_DOCKER` when it runs elsewhere).

## Customer text and translations

Every fixed message the service sends (AI disclosure, "Reply STAFF…", handoffs, menus,
confirmations) lives in
[services/whatsapp_ai/src/whatsapp_ai/localization/customer_copy.yaml](services/whatsapp_ai/src/whatsapp_ai/localization/customer_copy.yaml), in the seven
prewritten languages (en, th, zh, ja, id, ms, fil). Customers may write in any other
language too: the AI answers in it, and the fixed text is machine-translated from English
once per language, checked by code (placeholders, command words, script) and cached; it
stays English until a usable translation exists
([fixed_text_translations.py](services/whatsapp_ai/src/whatsapp_ai/localization/fixed_text_translations.py)).
Translators edit the file, then run:

```bash
uv run pytest services/whatsapp_ai/tests/language/test_customer_copy.py
```

The service will not start if a translation is missing, a `{placeholder}` changed, or a
command word (STAFF, MENU, YES, NO) was translated.

**Native-speaker review of machine translations** (languages outside the seven):

```bash
python -m whatsapp_ai.cli.review_translations list                       # languages and status
python -m whatsapp_ai.cli.review_translations export --language ko --output ko-review.yaml
python -m whatsapp_ai.cli.review_translations approve --file ko-review.yaml
```

The reviewer edits only the `translation` lines (English is shown next to each).
`approve` applies the same checks as machine translations and saves the row as
`reviewed`; replicas use it after their next restart. A file exported before the English
text changed is refused. Unreviewed translations of older English text are deleted by the
cleanup job after a day; reviewed ones are kept.

## Operations

- **Container:** `docker build -f services/whatsapp_ai/Dockerfile -t rezerv-whatsapp-ai .` The image runs as a non-root
  user, cannot modify its own code, and starts with `python -m whatsapp_ai`, which reads
  `APP_HOST`/`APP_PORT` and lets in-flight requests finish on shutdown.
- **Logs:** one `key=value` line per event with the correlation ID. They never contain
  message text, history, model output, tokens or customer identifiers beyond opaque IDs.
- **Delete one conversation's stored data** (privacy request):
  ```bash
  python -m whatsapp_ai.cli.delete_conversation --studio-id S --channel whatsapp --conversation-id C
  ```
- **Database schema:** numbered migrations in
  `services/whatsapp_ai/src/whatsapp_ai/storage/migrations.py`, applied automatically on
  first use and recorded in `schema_migrations`. To change the schema, append a migration.
- **Expired data** is deleted automatically every `CLEANUP_INTERVAL_SECONDS`, including
  unreviewed machine translations of older English text (after a one-day grace period).
- **LLM token usage and cost:** every `llm_call_completed` line carries the provider's
  token counts (`input_tokens`, `cached_input_tokens`, `output_tokens`,
  `thinking_tokens`). Every `message_processed` line carries the totals for that message
  (`llm_calls`, `llm_input_tokens`, `llm_output_tokens`). Set
  `LLM_INPUT_PRICE_PER_MILLION` and `LLM_OUTPUT_PRICE_PER_MILLION` (USD per 1M tokens) to
  also log an estimated `llm_cost_micro_usd` (1 USD = 1,000,000). This is for monitoring
  only, not billing.
- **LLM limits:** a conversation may send `LLM_RATE_LIMIT_PER_MINUTE` (default 10),
  `LLM_RATE_LIMIT_PER_HOUR` (default 60) and `LLM_RATE_LIMIT_PER_DAY` (default 100, per
  studio-local day) messages that call the LLM; after that the AI stays silent
  (`suppression_reason: rate_limited`) until the clock minute, hour or studio day
  changes. `STUDIO_DAILY_LLM_BUDGET_USD` caps a studio's estimated LLM cost per local day
  (`llm_budget_exceeded`, off by default, needs the prices above). Commands, YES/NO and
  numbered replies in a flow always work; a main-menu pick answered by the LLM is limited
  like a written message. The counters live in the shared database, so every
  replica sees them; each reached limit logs `llm_limit_reached`.

## Common problems

| Symptom | Cause and fix |
|---|---|
| `Invalid configuration: MCP_AUTH_MODE: Input should be 'bearer'` (Docker) | `services/whatsapp_ai/.env` has comments at the end of value lines. Docker does not strip them; put comments on their own lines |
| `422 validation_error` with no detail | Error bodies never echo request data. Check the log line `request_validation_failed fields=...`. Usually `recent_messages` (send `[]`) or `policy_context.studio_policy_version` is missing |
| `503 not_ready` | Messages: expected until studio configuration and the LLM are connected. `/ready`: also until the MCP tools are connected |
| `Bind for 127.0.0.1:8001 failed: port is already allocated` | Another process uses port 8001; run with `WHATSAPP_AI_PORT=8005` |
| `401 unauthorized` | Send `Authorization: Bearer <INTERNAL_API_TOKEN>` |

## Documentation

| Document | For |
|---|---|
| [docs/system-overview.txt](docs/system-overview.txt) | Everyone: what the whole system does, in plain language |
| [docs/api-contract.md](docs/api-contract.md) | Callers: request, response and error contract |
| [docs/gateway-integration.md](docs/gateway-integration.md) | The gateway team: what to send, what comes back, and the open questions |
| [docs/architecture-diagram.md](docs/architecture-diagram.md) | Everyone: diagrams of the system as built (Mermaid; renders on GitHub and in VS Code) |
| [docs/conversation-graph.md](docs/conversation-graph.md) | Developers: the conversation graph, step by step (generated from the code) |
| [docs/database-tables.txt](docs/database-tables.txt) | Developers: every table and column the service stores |
| [docs/architecture.md](docs/architecture.md) | Developers: pipeline, layers, safety layers, retention |
| [docs/ask_mcp.md](docs/ask_mcp.md) | The Rezerv MCP developer: the tools and rules the WhatsApp AI needs, with questions to answer |
| [docs/ai-agent-settings.md](docs/ai-agent-settings.md) | Rezerv backend and gateway: the contract for the dashboard's AI Agent settings page |
| [docs/decisions-and-open-questions.md](docs/decisions-and-open-questions.md) | Rezerv: open decisions, blockers and the decision log |

## Project layout

The repository is a [uv workspace](https://docs.astral.sh/uv/concepts/projects/workspaces/):
code shared by the services lives in `packages/`, and each service in `services/` has its
own `pyproject.toml`, dependencies, tests and Docker image. Run every command from the
repository root (`uv sync --all-groups` installs everything into one `.venv`).

```
packages/rezerv_common/src/rezerv_common/   Shared by every service (never imports one)
  structured_logging.py   key=value log lines; log_fields() for safe structured fields
  http/                   Error bodies, correlation IDs, request limits (middleware)
  sql.py                  PostgreSQL and SQLite adapters behind one small interface
  anthropic_usage.py      Token usage and safe error details from Claude responses
  mcp_transport.py        Streamable HTTP transport to the Rezerv MCP server
  mcp_catalog.py          Reading the MCP tool catalog (every page; schemas compared exactly)
  settings.py             Shared settings rules (ConfigurationError, token length)
services/whatsapp_ai/src/whatsapp_ai/       The WhatsApp AI service (python -m whatsapp_ai)
  main.py                 App factory: HTTP stack, lifespan, middleware order
  dependencies.py         Builds real dependencies from settings and wires the pipeline
  config.py               Settings and startup validation
  readiness.py            Required-dependency readiness probe
  api/                    Routes and gateway authentication
  models/                 Request/response contracts, domain, business, studio, decisions
  language/               Reading customer text: normalization, script detection, dates
  localization/           Our fixed text in every language: customer_copy.yaml (approved
                          languages), machine translation and saved translations
  guardrails/             Prompt-injection detection, reply grounding
  llm/                    LLM protocol, Claude client, classifier,
                          grounded reply generator, prompts
  orchestration/          Pipeline, gate, conversation_graph/ (LangGraph), menus, workflows,
                          class search, LLM limits
  integrations/           BusinessTools protocol, MCP client, studio-config provider
  storage/                Store interface, conversation SQL, cleanup
  cli/                    Operator command-line tools (delete a conversation's data,
                          review translations, snapshot MCP tools)
services/whatsapp_ai/tests/                 Tests, in folders that mirror the source:
  api/, orchestration/, workflows/,       one folder per area (workflows/ = booking,
  integrations/, llm/, language/,         cancellation, credits, leads); fakes/ and
  storage/, evaluation/                   support/ hold test doubles and helpers;
  live/                                   opt-in checks against real services
services/whatsapp_ai/tools/                 Development only, not in the image:
  evaluation/             AI evaluation: synthetic cases and the scoring runner
services/whatsapp_ai/dev/                   Local config (approved MCP tools), mounted by Compose
services/whatsapp_ai/Dockerfile             This service's image (build context: repository root)
tests/                    Repository-wide checks (import boundaries)
docs/                     Overview, contracts, decisions, architecture, database tables
```

**Boundaries** (checked by `tests/test_repository_layout.py`): `rezerv_common` never
imports a service, tests or tools; a service never imports another service, tests or tools.

**Everything a service owns lives in its folder**: code (`src/`), tests, development tools,
local config, settings file (`.env`, from its `.env.example`), evaluation reports and
Dockerfile. A service reads only its own `services/<name>/.env`, so services never see
each other's settings or secrets, and Docker Compose gives it its own PostgreSQL container. Commands run from the
repository root. Test helpers and tools are imported by their full name
(`services.whatsapp_ai.tests.support...`, `python -m services.whatsapp_ai.tools.evaluation`):
pytest runs in importlib mode, so every service can keep a plain `tests/` folder without
clashing with another's.

**Adding a service**: create `services/<name>/` with `pyproject.toml` (copy WhatsApp's,
depend on `rezerv-common`), `src/<package>/`, `tests/`, `Dockerfile` and `.env.example`;
read settings from `services/<name>/.env` (as `whatsapp_ai/config.py` does with
`SETTINGS_FILE`) and pass the same file to its Compose service with `env_file`; call
`rezerv_common.structured_logging.register_code_package` in the package's `__init__.py`
(as `whatsapp_ai/__init__.py` does), so error logs say where they happened; add it to
the root `pyproject.toml` dependencies, `[tool.uv.sources]` and pytest `testpaths`; give
it its own Compose service with `dockerfile: services/<name>/Dockerfile`.

### Where to start reading

Follow one customer message through the code, in this order:

1. `services/whatsapp_ai/src/whatsapp_ai/api/routes.py`: the endpoint; turns the request into a call to the orchestrator.
2. `services/whatsapp_ai/src/whatsapp_ai/orchestration/orchestrator.py`: the pipeline. Its module docstring lists every
   step (claim, lease, gate, graph, save).
3. `services/whatsapp_ai/src/whatsapp_ai/orchestration/conversation_gate.py`: when the AI must stay silent.
4. `services/whatsapp_ai/src/whatsapp_ai/orchestration/conversation_graph/graph.py`, then `nodes/` and `edges.py`: the
   steps of one turn (commands, guardrails, pending reply, classify, answer or workflow).
5. `services/whatsapp_ai/src/whatsapp_ai/orchestration/conversation_graph/intent_rules.py`: which intents go to staff,
   are answered, or start a flow. Then `information/` (answers and facts) for
   questions, and `workflows/` for booking, cancellation, credits, payments and new
   leads.
6. `services/whatsapp_ai/src/whatsapp_ai/orchestration/response_builder.py`: the text the customer finally gets.
7. `services/whatsapp_ai/src/whatsapp_ai/storage/`: what is saved (see `docs/database-tables.txt`).
