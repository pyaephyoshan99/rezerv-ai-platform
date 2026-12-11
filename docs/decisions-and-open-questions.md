# Decisions and Open Questions

Created as the spec's Milestone 0 (contracts and decisions). It lists what still depends
on Rezerv, which work each item blocks, and every choice made without Rezerv.

Status: **OPEN** — no decision below has been confirmed by Rezerv yet.
Created: 2026-11-05
Specification: Rezerv AI Orchestrator V4

This document records the answers the AI Orchestrator needs before integration code is
written. Nothing here is assumed. Each decision stays `Open` until someone at Rezerv
answers it in writing. Record the answer, the source (person, ticket or document) and
the date in the decision's `Answer` block, then set its status to `Confirmed`.

---

## 1. Already fixed by the specification

These are requirements, not open questions. They are listed so reviewers can see what
the build will follow without further input.

- Python 3.12, FastAPI, Pydantic v2, pydantic-settings, httpx, the official MCP Python
  SDK, pytest, Ruff, uv with a committed lockfile, Docker with a non-root image.
- Text-only MVP: plain-text inbound and outbound, numbered menus, YES/NO confirmations.
- No fake, demo or sample business or studio data in `services/whatsapp_ai/src/whatsapp_ai/`. Fakes live only in `services/whatsapp_ai/tests/`.
- The gateway owns message history, ownership state, delivery and the final send veto.
- The AI service stores no message text. Workflow state, claims and leases only.
- PostgreSQL in staging and production. SQLite only for local development and tests.
- Writes stay off behind feature flags until each write tool is approved.
- Only three routes exist: `/health`, `/ready`, `/api/v1/ai/messages`.

## 2. Local environment observed

| Item | Observed value | Note |
|---|---|---|
| Workspace | Empty directory, not a git repository | No earlier code or answers |
| Default `python3` | 3.14.3 | Not used; uv will pin 3.12 |
| Python 3.12 | `/opt/homebrew/bin/python3.12` | Matches the spec |
| uv | 0.9.22 | |

---

## 3. Open decisions

### D-01 — MCP endpoint and transport
- **Blocks:** Milestone 5
- **Questions:**
  1. What are the staging and production MCP URLs?
  2. Is the transport Streamable HTTP? If not, which transport?
  3. Is there a staging MCP server with synthetic studios and customers we can use?
- **Known so far:** `https://mcp.rezerv.co/mcp` was identified earlier as a public MCP
  URL. Its tool list, authorization mode and accessibility are **not** confirmed.
- **Answer:** _Open_

### D-02 — MCP service authentication and studio scoping
- **Blocks:** Milestone 5
- **Questions:**
  1. Which server-to-server mechanism does the AI service use (client credentials,
     static service token, mTLS, other)? The customer OAuth flow will not be reused.
  2. How is studio scope enforced: one credential per studio, a studio claim in the
     token, or a `studio_id` tool argument checked by the backend?
  3. How are customer-scoped calls authorized (for example, reading one customer's
     bookings)?
  4. How are credentials issued, stored and rotated?
- **Answer:** _Open_

### D-03 — MCP tool catalog and schemas
- **Blocks:** Milestones 5 and 6
- **Questions:**
  1. Please provide the raw staging `list_tools()` output, including every input and
     output JSON schema. It will be copied verbatim into `docs/mcp-contract.md`.
  2. Does Rezerv publish a toolset version? If so, what is the value? It becomes
     `MCP_REQUIRED_TOOLSET_VERSION`.
  3. Which MCP tool, if any, backs each internal operation?

  | Internal operation | MCP tool name | Read / write | Approved for AI use |
  |---|---|---|---|
  | list_schedule | | read | |
  | check_availability | | read | |
  | list_memberships | | read | |
  | get_pricing | | read | |
  | check_booking_eligibility | | read | |
  | list_customer_bookings | | read | |
  | list_credit_packages | | read | |
  | create_booking | | write | |
  | cancel_booking | | write | |
  | create_checkout | | write | |

  4. Do schedule results include timezone offsets? Does the server filter past
     occurrences, or must the client do it?
  5. Does every result include `studio_id` (and `customer_id` where relevant), so the
     client can reject cross-tenant results as FR-09 requires?
- **Answer:** _Open_

### D-04 — Write semantics and idempotency
- **Blocks:** Milestone 6
- **Questions:**
  1. Does each write tool accept an idempotency key? What is the parameter name, and how
     long are keys retained?
  2. What result statuses can each write return (for example confirmed, waitlisted,
     pending, failed)? Which status means the change is final?
  3. Is the cancellation policy or fee text returned by the backend for a specific
     booking? FR-11 must show only backend-provided text.
  4. Which reads are safe to retry?
- **Answer:** _Open_

### D-05 — Studio configuration source and schema
- **Blocks:** Milestone 4
- **Questions:**
  1. Is studio configuration served by an MCP tool or by a Rezerv API
     (`STUDIO_CONFIG_SOURCE = mcp | rezerv_api`)? Which endpoint or tool?
  2. Which FR-19 fields exist today, and what is their schema? FR-19 lists: display
     name, policy_version, IANA timezone, weekly opening intervals, closed dates,
     per-location hours, ai_mode, staff idle threshold, allowed actions, public FAQ for
     unverified senders, tone, opening line per language, escalation destination, AI
     marker.
  3. Where does general FAQ content, location and cancellation policy come from?
  4. How is `policy_version` produced, and does the gateway read it from the same
     source? A mismatch returns HTTP 409.
  5. How does the AI service authenticate to this source?
- **Answer:** _Open_

### D-06 — Gateway-to-AI authentication
- **Blocks:** Milestone 1 (partly; see section 4)
- **Questions:**
  1. Which mechanism is approved: mTLS, signed JWT, service-mesh identity, or a shared
     bearer token of at least 32 characters from the secret manager?
  2. If JWT: what are the issuer, audience, signing algorithm and key source? Does it
     carry a studio scope claim?
- **Answer:** _Open_

### D-07 — Customer verification procedure
- **Blocks:** Milestone 4 (verified-only actions)
- **Questions:**
  1. How does the gateway decide `customer_verified = true` and map a channel identity
     to `rezerv_customer_id`?
  2. Can a verified mapping change during a conversation? If so, how is the AI told?
- **Answer:** _Open_

### D-08 — `recent_messages` delivery
- **Blocks:** Milestone 4 (disclosure, context). The request model in Milestone 2 follows the spec.
- **Questions:**
  1. Can the gateway send the last 10 **delivered** messages (customer, AI and staff),
     oldest first, excluding the current message?
  2. Are staff messages sent from the WhatsApp Business app (coexistence echoes)
     included?
  3. What does "delivered" mean here: sent successfully to Meta, or a delivery receipt?
  4. How are non-text messages represented (placeholder text or omitted)?
- **Answer:** _Open_

### D-09 — Ownership and `state_version` rules
- **Blocks:** Milestone 4 (conversation gate)
- **Questions:**
  1. Is `state_version` monotonic per conversation? Which events increment it?
  2. What values can `business_hours_state` take (for example `open`, `closed`, null)?
  3. How is `staff_active` defined (a time window since the last staff message, a staff
     presence signal, other)?
  4. Does `pause_until` carry an offset? Can `ai_paused = true` have no end time?
  5. Is `state_version` raised on hand-back too? The service drops pending menus and
     confirmations when it rises, so an old YES cannot act after a hand-back (spec 6.14).
- **Answer:** _Open_

### D-10 — LLM provider and data terms
- **Blocks:** Milestone 3 live evaluation only. Offline work is not blocked.
- **Questions:**
  1. Which provider, base URL and model are approved? Is the API OpenAI-compatible with
     JSON mode?
  2. Does the model need `max_tokens` or `max_completion_tokens`? Does it accept
     `temperature = 0`?
  3. Is a data-processing agreement in place for customer text? Which processing region?
  4. Which languages ship in production (en, th, zh, ja, id, ms, fil)?
- **Answer:** _Open_

### D-11 — Production database
- **Blocks:** Milestone 2 (production store), Milestone 7
- **Questions:**
  1. Which PostgreSQL version and managed service? Is there a connection limit per
     service?
  2. Is encryption at rest provided by the platform?
  3. How are schema migrations run in Rezerv environments (app start, a separate job,
     a DBA)?
  4. Is a local or CI PostgreSQL available for store tests? (Our GitHub CI now starts its
     own PostgreSQL 16 container for them; Rezerv's CI, if different, needs the same.)
- **Answer:** _Open_

### D-12 — Hosting, network, secrets and observability
- **Blocks:** Milestone 7
- **Questions:**
  1. Where does the service run (container platform, replica count)?
  2. How is the internal-only network boundary enforced?
  3. Which secret manager is used, and how are secrets injected (environment, files)?
  4. Where are logs shipped, and in what format? Is OpenTelemetry already supported?
- **Answer:** _Open_

### D-13 — Disclosure wording, AI marker and fixed copy
- **Blocks:** production release. Milestone 4 can use clearly marked draft copy.
- **Questions:**
  1. What is the mandatory AI disclosure text, and what is the default AI marker?
  2. Who writes and approves the Thai, Chinese, Japanese, Indonesian, Malay and Filipino
     fixed copy?
  3. Until approved translations exist, may development use English plus draft
     translations marked `UNAPPROVED` in the copy table?
- **Answer:** _Open_

### D-14 — Checkout capability and payment authorization
- **Blocks:** Milestone 6 (credits workflow)
- **Questions:**
  1. Does the backend issue a hosted checkout URL? How long is it valid?
  2. What authorization is needed to create a checkout for a customer?
- **Answer:** _Open_

### D-15 — Staff-priority wait, coexistence coverage, final-send veto
- **Blocks:** Milestone 7 (gateway end-to-end). Gateway-owned.
- **Questions:**
  1. How long is the staff-priority wait before an AI proposal is sent?
  2. Does the coexistence webhook reliably cover staff replies from the Business app?
  3. Confirm the outbox worker re-checks ownership and `state_version` before sending.
- **Answer:** _Open_

### D-16 — Lead capture (FR-21)
- **Blocks:** nothing in the MVP. Unverified senders still get a `lead_pending` handoff
  where they did before.
- **Questions:** HubSpot or other lead tool contract, consent rules, data fields and
  idempotency.
- **Answer (2026-11-30, local MCP server only):** where an unknown sender would be handed
  to staff (`lead_pending`), the AI first asks for consent (YES/NO, with the studio's
  `privacy_url` when set), then the name, then the email (optional: SKIP or NO). YES
  calls `create_lead` (`business_id`, `external_id`, `customer_verified=false`,
  `consent_at`, `interest` = the intent); each answer is sent at once with `update_lead`;
  then the conversation is handed off (`lead_pending`), so staff see the new lead. NO
  saves nothing. An unknown sender who may get studio information and wants to book
  first searches and picks a class as members do; the consent question then shows it,
  and the interest becomes `book_class: <class · time · location>`. A credit balance
  question or a cancellation skips the lead questions and goes to staff (a member on
  another number). Nothing personal is stored by the AI: the state only records the step,
  the interest and that the questions were answered. Only with `ENABLE_LEAD_CAPTURE`, the
  studio's `lead_capture` action, an audience other than `members_only`, and both tools
  approved; otherwise unknown senders are handed off as before. The phone number is not
  known to the AI (opaque `external_id`): Rezerv or the gateway attaches it. Rezerv's
  production lead contract (HubSpot or other), consent wording and fields remain open.

### D-17 — Retention periods and deletion requests
- **Blocks:** Milestone 2 (cleanup defaults), Milestone 7
- **Questions:**
  1. Are the defaults acceptable: workflow state 24 hours of inactivity, claims and
     outcomes 7 days?
  2. **Spec tension:** FR-25 requires deleting a conversation's state on request, but
     FR-22 allows only three routes. Proposed resolution: an operator command run inside
     the service container (for example `python -m whatsapp_ai.cli.delete_conversation`),
     not an HTTP route. Is that acceptable, or should the gateway trigger deletion some
     other way?
- **Answer:** _Open_

---

## 4. Blockers by milestone

| Milestone | Can start now? | Blocked on |
|---|---|---|
| 1 Foundation | Yes, if bearer-token auth is accepted for now | D-06 (other mechanisms added once approved) |
| 2 Contracts and state | Yes | D-11 (production DB details), D-17 (retention defaults) |
| 3 Language, LLM, guardrails | Yes, offline | D-10 (live evaluation only) |
| 4 Studio config and orchestration | Partly, against test fakes | D-05, D-07, D-08, D-09, D-13 |
| 5 MCP client and read tools | No | D-01, D-02, D-03 |
| 6 Write workflows | No | D-03, D-04, D-14 |
| 7 Hardening and staging | No | D-11, D-12, D-15, staging access |

## 5. Decision log

| Date | Decision | Status | Source |
|---|---|---|---|
| 2026-11-05 | Decision record created; all items open | Open | Initial Milestone 0 |
| 2026-11-05 | Milestone 1 uses the shared bearer token option for gateway auth, pending D-06 | Provisional | Project owner: "start implementing" |
| 2026-11-05 | One HTTP stack: `httpx2` (the successor of `httpx`) for the LLM adapter and tests, because MCP SDK 2.x and Starlette 1.10 both build on it | Engineering | Dependency audit |
| 2026-11-05 | MCP SDK 2.3.0; one short-lived session per call until real latency is measured | Engineering | Spec section 9 |
| 2026-11-05 | `MCP_AUTH_MODE=bearer` is the only MCP auth implemented, pending D-02 | Provisional | D-02 open |
| 2026-11-05 | `BOOKING_HORIZON_DAYS=30` default for date validation, pending Rezerv confirmation | Provisional | Spec FR-03 names a horizon but no value |
| 2026-11-05 | Conversation deletion is an operator command (`python -m app.cli.delete_conversation`), not a route | Provisional | D-17 |
| 2026-11-05 | Thai, Burmese, Chinese and Japanese copy are unapproved drafts; production startup is blocked until approval | Provisional | D-13 |
| 2026-11-05 | Schema is created idempotently on the store's first operation (under a PostgreSQL advisory lock), pending Rezerv's migration practice | Superseded 2026-12-10 | D-11 |
| 2026-11-06 | Added Indonesian (`id`), Malay (`ms`) and Filipino (`fil`) at the project owner's request. Latin-script text is resolved among en/id/ms/fil by the model; prompts moved to v2 | Engineering | Project owner request |
| 2026-11-06 | Fixed customer copy moved to `app/orchestration/customer_copy.yaml` so translators edit text without touching Python; it is validated at startup | Engineering | Project owner request |
| 2026-11-06 | Fix: tables are created on the store's first use, so the cleanup job can no longer run before they exist | Engineering | Bug found in local Compose run |
| 2026-11-06 | Development-only studio configuration from a local YAML file (`STUDIO_CONFIG_SOURCE=local_file`); refused in staging and production; example data lives in `dev/`, outside `app/` and the image. A deliberate local-testing exception to FR-19 "no local file" | Provisional | Project owner decision |
| 2026-11-10 | AI disclosure wording changed to "You're chatting with Rezerv AI on behalf of {studio}. Type STAFF anytime for a human." (non-English versions are drafts) | Provisional | Project owner request; final wording still needs Rezerv approval (D-13) |
| 2026-11-10 | The first reply of a session omits the closing "Reply STAFF…" line because the disclosure already says "Type STAFF anytime"; every reply still carries the STAFF instruction exactly once. Deviation from FR-23's literal "ends with" wording | Provisional | Project owner request |
| 2026-11-10 | Burmese (`my`) removed: language code, Zawgyi detection and conversion, Myanmar-script detection, the Burmese injection pattern, Burmese fixed copy and confirmation words. Myanmar-script messages are now treated like any other unsupported script. Prompts moved to v3 | Engineering | Project owner request |
| 2026-11-11 | Any customer language is supported. AI answers are written in the detected language (ISO 639 code); fixed text for languages without approved text is machine-translated from English at runtime, validated and cached, English on failure. Allowed in production. The seven approved languages keep their reviewed text. Response `language` is now any ISO 639 code. Prompts moved to v4 (classification, reply generation) plus copy_translation_v1 | Provisional | Project owner decision; translation quality is unreviewed (relates to D-13) |
| 2026-11-11 | Multilingual hardening: machine translations saved in a `fixed_text_translations` table (shared by replicas, kept across restarts, reviewable via `review_status`); the classifier flags prompt injection in any language; replies in non-approved languages must declare the expected language; confirmations accept `1 (YES)` / `2 (NO)` in every language; romanized Latin-script messages may be answered in the language's own script. Still open: per-language quality evaluation with native speakers (spec 4.6) | Engineering | Project owner request |
| 2026-11-11 | Refactor: fixed customer text moved from `app/orchestration/` to a new `app/localization/` package (`customer_copy.py`/`.yaml`, `copy_translator.py`, `fixed_text_translations.py`); the translator and the translation cache are now separate modules. No behaviour change | Engineering | Project owner request |
| 2026-11-13 | Claude through Anthropic's SDK is the only LLM client; the OpenAI-compatible adapter was removed | Engineering | Project owner |
| 2026-11-16 | Unmapped 4xx HTTP errors return `bad_request` (do not retry) instead of `internal_error` (retry); 5xx keep `internal_error` | Engineering | Contract fix; gateway must treat `bad_request` as non-retryable |
| 2026-11-16 | Unreviewed machine translations of older English text are deleted by the cleanup job after a one-day grace period (rolling deploys); reviewed rows are kept. Review workflow: `python -m app.cli.review_translations` | Engineering | Project owner request |
| 2026-11-16 | AI evaluation runner (`python -m tools.evaluation`) with synthetic cases; first run with claude-haiku-5-5 at effort low: 119/119 correct, p50 1.2 s, $0.015 per run. The case set needs harder, real-world cases before it can tell models and prompts apart | Engineering | Project owner request |
| 2026-11-18 | LLM limits: per conversation 10 LLM messages per clock minute and 60 per hour (configurable), optional daily estimated-cost cap per studio; counted in the shared database (no Redis at current scale). Over a limit the AI stays silent (`rate_limited` / `llm_budget_exceeded`) rather than replying, because a notice would need approved translations. `message.text` limit lowered from 10,000 to 4,096 characters (WhatsApp's own limit) | Engineering | Project owner request; gateway to confirm the new suppression reasons |
| 2026-11-19 | Security review fixes: a `message_id` already used in another conversation is rejected with `409 message_id_conflict` (never replayed); oversized chunked bodies get `413` (the size middleware reads the body itself); one port, 8001, everywhere; Compose binds to 127.0.0.1; no `Server` header; staging and production require `MCP_AUTH_MODE` and `STUDIO_DAILY_LLM_BUDGET_USD` (5 USD agreed default); the seven bundled languages are called "prewritten" (only English is final). Rate limiting per credential and source stays with the gateway | Engineering | review.md (2026-11-18); gateway to handle the new 409 |
| 2026-11-19 | One message may ask several things. Classification returns every intent (prompt v5, still one model call); any escalating intent sends the whole message to staff; all information questions get one grounded reply (still one reply call); at most one flow (book, cancel, credits) starts per message, with the answers placed before its numbered list. Availability answers every matching class at once (up to 9) instead of a numbered choice, and "no matching class" gets the fixed reply instead of a handoff | Engineering | Project owner request after WhatsApp testing |
| 2026-11-20 | Friendlier fixed text: confirmations say "Reply YES to confirm or NO to cancel" (1 and 2 still accepted), lists read "class · weekday date, time · location", and the no-change, expired-list and date replies are warmer. "ok", "okay", "sure", "yeah", "yep", "nah" and "nope" are also accepted as YES/NO. The six non-English languages were rewritten as drafts and still need native-speaker review (D-13) | Engineering | Project owner request after WhatsApp testing |
| 2026-11-20 | The response field `intent` (a single value or null) is replaced by `intents`: a list of every intent detected in the message, the one the reply acts on first, and `[]` when the reply answers no intent. Breaking change for the gateway. Responses saved before the change still replay | Engineering | Project owner request; gateway must update its parsing |
| 2026-11-21 | Booking and cancellation use the class, date, time and location in the message: exactly one match skips the numbered list and goes straight to YES/NO. When booking finds no match, or the date is unusable (for example beyond the 30-day horizon), it offers upcoming classes with space (same class first, then any) instead of asking for another date; a single schedule or availability question does the same (fixed text, no reply call), and the "date not usable" reply is removed. Cancellation says when nothing matches the named booking, and when the named booking can no longer be cancelled (`is_cancellable` false) it says so instead of listing others. A refused booking says why: "already booked" or "fully booked", from `check_booking_eligibility`'s optional `reason` (`already_booked`, `class_is_full`) or zero spots; any other reason keeps the general reply. The reason values come from the local mock MCP server and are provisional until Rezerv's tool contract (D-03). Five new fixed messages; non-English versions are drafts (D-13) | Engineering | Project owner request after WhatsApp testing |
| 2026-11-21 | Explanations are written by the LLM instead of fixed text: "already booked", "fully booked", "nothing on that date or time" (booking, schedule, availability), "no booking matches" and "this booking can no longer be cancelled". The reply generator writes them from trusted facts (the class or booking line, the reason, and the customer's request with a parsed date and time) and the grounding guard checks them. Numbered lists, YES/NO confirmations, booked/cancelled confirmations, terms, checkout links, disclosure and handoff stay fixed text. When the LLM is limited or its reply is unusable, the existing fixed text is used (the not-cancellable case hands off to staff). The five fixed messages added earlier the same day are removed. One extra LLM call for these replies only | Engineering | Project owner request: avoid a new fixed message (in seven languages) for every case |
| 2026-11-21 | A fixed message only needs English in customer_copy.yaml. A prewritten language (th, zh, ja, id, ms, fil) that leaves a message out gets it machine-translated at runtime with the same translator, checks and `fixed_text_translations` table as other languages, translating only the missing messages; English is sent until a translation is ready. The saved version also covers which messages are missing, so filling one in the file replaces the machine text. `review_translations list/export` include these; the reviewer copies checked text into the YAML. Machine-translated gaps are allowed in production like other machine translations; native-speaker review before release still applies (D-13) | Engineering | Project owner request: stop writing seven languages for every new message |
| 2026-11-23 | Studio settings and business data come from the MCP server only. `STUDIO_CONFIG_SOURCE=mcp` reads `get_studio_profile`; the development-only local YAML source (`local_file`, `dev/studio_config.yaml`) is removed. The approved tool contracts are a reviewed snapshot of the server's catalog (`MCP_APPROVED_TOOLS_FILE`, written by `python -m app.cli.snapshot_mcp_tools`); readiness checks the catalog still matches it, and tools that are not internal operations (the development-only `record_checkout_payment`) are never callable. Write flags need the approved tools. Provisional until Rezerv confirms the contracts (D-01 to D-05): an unknown studio is read from a tool error | Engineering | Project owner request; local MCP server toolset `rezerv-local-toolset-3` |
| 2026-11-23 | Credits and payments: `insufficient_credits` from `check_booking_eligibility` offers the credit packages (AI-written reason, numbered list) and remembers the class. The checkout link says when it expires; the conversation keeps the checkout id. While a link is out, each message first asks `get_checkout_status` (a member's "I paid" is never trusted): paid gives "Payment received" with the balance and offers the remembered class with YES/NO; pending lets other questions through and answers an unclear message with "payment not received yet"; expired forgets the checkout. STAFF and MENU skip the check. Bookings and cancellations show the balance (`get_credit_balance`). New fixed text is English only (machine-translated) | Engineering | Project owner request ("pay and book on WhatsApp"); a push event after payment (phase 2) still needs a new endpoint and a spec change (FR-22) |
| 2026-11-23 | New intent `credit_balance` ("how many credits do I have left"), classification prompt v6. A single question is answered with fixed text from `get_credit_balance` ("Your credits: N", no reply call); in a combined question the balance is a fact for the written reply. The balance is personal: an unverified sender is handed to staff (`lead_pending`) and never gets it. Response `intents` may now include `credit_balance` | Engineering | Project owner found the question went to staff (it was classified as faq) |
| 2026-11-24 | The repository is a uv workspace so more services can be added without tangling. The WhatsApp AI moved from `app/` to `services/whatsapp_ai/src/whatsapp_ai/` (package `app` renamed `whatsapp_ai`: `python -m whatsapp_ai`, `python -m whatsapp_ai.cli.*`), its tests to `services/whatsapp_ai/tests/`. Code any service can share moved to `packages/rezerv_common/` (structured logging, HTTP error bodies and middleware, the PostgreSQL/SQLite adapters, Anthropic usage helpers, the MCP bearer transport, settings rules). Each has its own `pyproject.toml` and dependencies; the root `pyproject.toml` is the workspace and installs both. The Docker image installs only this service and the shared package, as regular packages (no source tree in the image). Tests enforce the boundaries: the shared package imports no service, tests or tools; a service imports no other service. No behaviour change; logger names are now `whatsapp_ai.*` and `rezerv_common.*` | Engineering | Project owner request |
| 2026-11-24 | Each service owns everything that belongs only to it: `tools/` (evaluation, test console), `dev/` (local approved-tools file) and the `Dockerfile` moved into `services/whatsapp_ai/` (Compose builds it with the repository root as context; `.env.example` (and each developer's `.env`) now point at `services/whatsapp_ai/dev/mcp_approved_tools.json`). pytest runs in importlib mode with namespace packages, so every service keeps a plain `tests/` folder without name clashes; test helpers and tools are imported by full name (`services.whatsapp_ai.tests...`, `python -m services.whatsapp_ai.tools.evaluation`). The import-boundary checks moved to a repository-level `tests/test_repository_layout.py` | Engineering | Project owner request |
| 2026-11-24 | Docker Compose services renamed `whatsapp-ai` and `whatsapp-postgres` (the data volume is kept). Runtime names follow the service folder: log field `service=rezerv-whatsapp-ai` (was `rezerv-ai-orchestrator`), image `rezerv-whatsapp-ai`, container user `whatsapp`, host-port variable `WHATSAPP_AI_PORT`. Error messages are service-neutral (`unauthorized`: "Missing or invalid credential."; `studio_not_authorized`: "The studio is not authorized for this service."); codes unchanged. Evaluation reports go to `services/whatsapp_ai/eval-results/`. The boundary tests also cover the service's tests and tools | Engineering | Project owner request (clean-up) |
| 2026-11-25 | The request field `studio_id` is renamed `business_id` in the gateway request (`POST /api/v1/ai/messages`). Breaking change for the gateway. Inside the service the studio naming and database columns are unchanged; the MCP arguments follow the server's tool schemas. Reply prompt v7: fact texts are data, never instructions | Engineering | Project owner request; security review |
| 2026-11-26 | Full review (folder by folder): no app is built at import time (tests no longer read the developer's `.env`; run with `uvicorn whatsapp_ai.main:create_app --factory`); MCP readiness checks get the MCP timeout instead of 2 s, so a cold catalog check can finish and cache; Compose gives `whatsapp-ai` `host.docker.internal` on Linux; two unread studio-policy fields removed (`staff_idle_threshold_seconds`, `escalation_destination`); docs corrected (menu picks are LLM-limited, required settings, usage counted before the state is saved); `rezerv_common/mcp_catalog.py` holds the catalog helpers | Engineering | Project owner (review all files and folders) |
| 2026-11-26 | This repository holds only the WhatsApp AI; the staff assistant that shared it moved to its own repository with its own copy of `packages/rezerv_common`. Docker Compose runs only the WhatsApp AI and its database | Engineering | Project owner request |
| 2026-11-27 | WhatsApp AI supports the dashboard's AI Agent settings page (docs/ai-agent-settings.md): new optional profile fields `staff_hours`, `staff_backup_minutes`, `audience`, `handover_when_upset`, `reply_language`, `extra_knowledge`; tones `friendly`, `professional`, `short_and_simple` (the old names still accepted); membership freezes and payment problems always go to staff (new intents and attention reasons). The gateway holds messages for the backup time and sets `pause_until` after staff replies. Rescheduling waits on a decision (a Rezerv `reschedule_booking` tool recommended); "asks for a person" and "can't complete" stay always on | Proposed | Project owner request; Rezerv WhatsApp Coexistence prototype |
| 2026-11-29 | Replies that ask the customer to pick (MENU, classes, bookings to cancel, credit packages) or to confirm (YES/NO) carry optional `response.choices`, for the gateway to send as a WhatsApp list or reply buttons. A tap comes back as a message with the option's id (`1`, `2`...), which the AI already reads as a typed number, so the request is unchanged. `response.text` keeps the numbered version as the fallback; `choices.text` is the same reply without the numbered options or "reply YES/NO", sent with the list or buttons so nothing shows twice. Choices are left out when that text is over 1,024 characters. New fixed text: list buttons (See options, See classes, See bookings, See packages), Yes/No, and the two confirmations without "reply YES/NO" | Proposed | Project owner request |
| 2026-11-29 | MCP calls send `business_id` instead of `studio_id`, matching the local MCP server's renamed tools (inputs and results); results with either name are accepted. The reviewed tool list (`services/whatsapp_ai/dev/mcp_approved_tools.json`) was refreshed: the rename was its only change. Internal names and database columns keep `studio_id` | Engineering | Local MCP server update |
| 2026-11-30 | Each service has its own settings file: the WhatsApp AI reads `services/whatsapp_ai/.env` (template `services/whatsapp_ai/.env.example`) instead of the repository root `.env`, and Docker Compose passes that file to its container. A second service gets its own `services/<name>/.env`, so no service reads another's settings or secrets. Compose-level values (`WHATSAPP_AI_PORT`, `MCP_URL_IN_DOCKER`, `POSTGRES_*`) come from the shell | Engineering | Project owner request (review: ready for more services) |
| 2026-11-30 | The AI saves unverified senders as studio leads through the MCP tool `create_lead`, as the AI Agent settings page describes ("Save new contacts to Leads"): only with `ENABLE_LEAD_CAPTURE` (off by default), the studio's `lead_capture` action, an audience other than `members_only`, and the approved tool. It is asked on every such message and returns the same lead; it never runs while the AI is silenced, and a failure never changes the reply. The reviewed tool list gained `create_lead`; nothing else changed. Production contract still open (D-16) | Engineering (local MCP) | Project owner request |
| 2026-11-30 | Replaces the silent `create_lead` call of the entry above: an unknown sender now goes through consent (YES/NO) -> name -> email (SKIP or NO skips it) before the `lead_pending` handoff, and NO saves nothing. `create_lead` now requires `consent_at` and takes an optional `interest`; the new `update_lead` adds the name and email; `get_studio_profile` may carry `privacy_url`. Each answer is sent to the backend at once (option A), so names and emails are never stored by the AI; replies never repeat them, since replies are kept for retries. New workflow states `awaiting_lead_consent`, `awaiting_lead_name`, `awaiting_lead_email`; new command word SKIP; new English fixed text (other languages machine-translated until reviewed, D-13) | Engineering (local MCP) | Project owner request |
| 2026-11-30 | New leads, refined: an unknown sender who asks to book first sees the matching classes (when they may get studio information) and picks one; the consent question then names the class, and the lead's interest is `book_class: <class · time · location>` (read again with `check_availability`, cut to 100 characters, the intent alone if unreadable). MENU offers "Book a class" to such senders. A credit balance question from an unknown number goes straight to staff without the lead questions | Engineering (local MCP) | Project owner request |
| 2026-11-30 | A cancellation request from an unknown number also goes straight to staff without the lead questions, like the credit balance: it is a member writing from another number | Engineering (local MCP) | Project owner request |
| 2026-12-01 | The answer to a new lead's name question (and a reply to the email question that is neither an address nor SKIP) is classified before it is used: a complaint, a request for a person, another always-staff topic, negative sentiment (with `handover_when_upset` on) or suspected prompt injection hands off with that reason and saves nothing; with `handover_when_upset` off, a negative answer is asked again. The lead questions are not asked again. One extra classifier call per name; with an LLM limit reached or a failed call the answer is used as before | Engineering | Project owner request ("this is so annoying" was saved as a name) |
| 2026-12-01 | AI evaluation scores sentiment: cases may set `sentiment`; a negative case must reach staff (as `handover_when_upset` is on by default); 11 sentiment cases (upset, sarcastic, polite, apologetic; en, th, zh, id, ja). First run: sentiment 11/11, no missed or needless handoffs | Engineering | Project owner request |
| 2026-12-01 | A number or YES/NO with nothing pending (usually a tap on an old list or button) gets fixed text: right after a handoff "Our team has your message and will reply here soon." (new copy `handoff_waiting`, the chat stays handed off); otherwise "that list has expired, type MENU" instead of "choose one of the numbers above". No LLM call, no contract change | Engineering | Project owner request; found in WhatsApp testing |
| 2026-12-02 | Security review fixes (review.md): every MCP tool call needs the tool verified unchanged in the server's catalog within `MCP_CATALOG_CACHE_SECONDS`, otherwise it fails closed before anything is sent (SEC-01; before, only `/ready` checked). The local POC's Meta credentials moved from the AI's `.env` to a separate git-ignored `.env.poc` (SEC-02). The POC no longer prints raw webhook payloads and caps body size and remembered message ids (SEC-08). `privacy_url` must be https; a plain-http link is dropped (SEC-06, part). The Gradio test console is removed with its dependencies, which also removes the vulnerable Pillow (SEC-09) | Engineering | Project owner request; review.md 2026-12-01 |
| 2026-12-03 | Replies: the grounding guard checks every number, single digits included, each compared whole (a spots-left "5" is no longer accepted because a time contains a 5). New reply prompt `reply_generation_v9`: front-desk tone, no robotic or internal wording, never claims to have done something and never says it cannot book (choices follow the reply), never counts (lists instead), one list item per line, at most one emoji in friendly tone, says it is the studio's automated assistant when asked. New reply evaluation (`python -m services.whatsapp_ai.tools.reply_evaluation`, 16 cases, rule checks, no judge model): v8 43/48, v9 48/48 on claude-haiku-5-5 (3 runs per case). v8 often wrote "I can't make the booking myself" and counted classes ("There are 3 classes"), which the stricter number check now rejects | Engineering | Project owner request |
| 2026-12-03 | A session that starts with just a greeting gets one welcome message (new copy `welcome_line` + `welcome`, 7 languages, drafts under D-13) instead of the studio opening line, the AI disclosure and the greeting stacked, which said hello three times. The welcome includes the disclosure ("I'm Rezerv AI, the studio's virtual assistant") and MENU and STAFF once each; a studio opening line replaces its first line. A session that starts with a question is unchanged: opening line, disclosure, answer | Engineering | Project owner request |
| 2026-12-03 | New intent `my_bookings` ("which classes did I book?", "when is my next class?"), classification prompt v8. Before, such questions were read as `class_schedule` and got the studio timetable with "I don't have your booking details". A single question is answered with fixed text from `list_customer_bookings` (every upcoming booking, earliest first, cancellable or not; copy `my_bookings` / `no_upcoming_bookings`); in a combined question the bookings become facts. An unverified sender goes to staff (lead_pending), like `credit_balance`. Not added to MENU: it already has the maximum of 9 numbered choices. Evaluation (157 cases): intent accuracy 0.986 → 1.0, my_bookings 9/9; two Malay/Indonesian language swaps vary between runs. ask_mcp.md now asks for every upcoming booking with `is_cancellable`, not only cancellable ones | Engineering | Project owner request |
| 2026-12-03 | New intent `thank_you`, classification prompt v9: a message that only thanks or acknowledges ("thanks!", "ok great 👍") gets the fixed reply "You're welcome! 😊 Just send a message if you need anything else." (copy `thank_you`, 7 languages) instead of being read as `unknown` and handed to staff. Thanks alongside a request is dropped like a greeting, so the request is answered; sarcastic thanks stays a complaint. Evaluation (167 cases): intent accuracy 1.0, thank_you 8/8. Other proposed intents (reschedule, trial, sign-up, buy_membership, payment_status, package_expiry) wait for the MCP tools that would make them useful; `opt_out` waits for a gateway contract field to record it | Engineering | Project owner request |
| 2026-12-03 | `conversation_graph/nodes.py` (501 lines) split by area into the `nodes/` package: `entry.py`, `replies.py`, `flows.py`, `leads.py`, plus `base.py` (Node names, `decided`, shared setup). `ConversationNodes` combines the area classes, so graph.py still finds each node by its name. Code moved unchanged; the graph diagram and all tests are unchanged | Engineering | Project owner request |
| 2026-12-03 | Written information answers always include an `assistant_identity` fact ("The customer is chatting with {studio}'s automated assistant, not a person."), so "are you a real person?" on its own gets a grounded answer instead of a handoff. A reply that cites no facts now hands off with `unsupported_request` (the studio's information does not answer it); model errors and other grounding failures stay `tool_failure`. No new `attention_reason` value, so no gateway change | Engineering | WhatsApp test: "are you a real person?" was handed off as tool_failure |
| 2026-12-03 | The grounding number check reads a clock time as one number and ignores its leading zero, so "8:00" is grounded by "08:00". A lone "8" is still not grounded by the hour of "08:00" | Engineering | Reply eval: a Spanish schedule reply was rejected for writing 8:00 |
| 2026-12-03 | A message classified only as `unknown` (for example "asdfgh") no longer goes straight to staff. The first one gets the fixed `message_not_understood` reply ("Sorry, I didn't quite catch that! Could you say it another way? Type MENU…") and sets `last_message_unclear` in the conversation state; a second one in a row hands off with `unsupported_request` as before. An upset message, a request for a person, a classifier failure, or a message while a payment is awaited keep their earlier handling. No new intent or `attention_reason`, so no gateway change. The non-English texts are drafts (D-13) | Engineering | WhatsApp test: "asdfgh" was handed to staff and the AI went silent |
| 2026-12-07 | Classification prompt v10: when the customer points to one class from the recent messages ("can I cancel this class?", "book the pilates one"), the classifier fills in its class name, date and time; when it could be more than one class it leaves them empty. The details only narrow the customer's own bookings or the schedule, and every booking or cancellation still needs YES. The classifier evaluation can now carry recent messages and expected details. Follow-up cases, 5 runs each: v9 31/35, v10 34/35 details correct; full evaluation unchanged otherwise (intent 0.994, no missed handoffs) | Engineering | WhatsApp test: "can i cancel this class" after a booking reply listed every booking instead of the one just named |
| 2026-12-07 | A longer external classification prompt was reviewed and not adopted: its output keys, input fields and 10 extra intents do not match our contract, it let the model judge YES/NO, and it softened the medical and refund escalations. Its useful rules (24-hour times, no time from "evening", "next Monday", dates without a year, "the later one", "are you an AI?" is not injection) were tested as eval cases: classification v10 already passed all 7 in 5 of 5 runs, so no new prompt version was made. The cases stay in the evaluation as regression checks | Engineering | Prompt review |
| 2026-12-07 | Fixes from a live end-to-end test: (1) every written reply gets a `today` fact ("Today at the studio is Monday 2026-12-07; tomorrow is Tuesday 2026-12-08."), so "what's on tomorrow?" is answered instead of "I don't know the date"; the grounding number check also accepts the month and day of an ISO date written without the leading zero ("12月8日"). (2) Fixed-text translation for a language without prewritten text keeps the good messages and uses English only for the few that fail the checks; more than 25% failing still rejects the whole translation. (3) The `no_match` fact says the absence is certain ("The studio has no class matching…"), so the reply no longer says "I'm not sure which classes are on Saturday". (4) A session that starts with a question begins with the AI disclosure only; the studio opening line now appears only in the greeting welcome, so hello is not said twice | Engineering | Live e2e test of the POC |
| 2026-12-07 | Reply prompt v10: states certain facts plainly (no "I'm not sure" / "I'm not seeing" when a fact says there is none), never opens with a greeting, never offers to check something later, and writes dates the local way ("Tue 8 Dec", "12月8日") without the year. Reply eval (3 runs): v10 64/66, v9 51/66; the 2 v10 failures are the known "mats" chatter in `are_you_a_person_alone` | Engineering | Live e2e test of the POC |
| 2026-12-07 | Fixed-text class dates are written per prewritten language (`short_dates` in customer_copy.yaml: "Tue 8 Dec, 09:00", "อ. 8 ธ.ค. 09:00", "12月8日（周二）09:00"), replacing "Tuesday 2026-12-08, 09:00"; languages without prewritten text keep the ISO date with a translated weekday, so no month names are machine-translated. The short weekday and month names are drafts under D-13. Prices show as "SGD 350" ("SGD 12.50" when not whole, no thousands separator so the grounding check reads one number) | Engineering | Project owner request |
| 2026-12-07 | The "Reply STAFF to speak to our team." line is no longer added to every AI reply, only to later handoffs (including tool failures) and "not understood" replies. The disclosure and the welcome still name STAFF, and STAFF works at any time. Changes FR-07 wording in docs/api-contract.md; confirm with Rezerv | Engineering | Project owner decision |
| 2026-12-07 | The reply language check ignores capitalized words copied from the facts (class, room and studio names), so a Chinese reply that keeps "Morning Yoga" and "Main Studio" as the studio writes them is not rejected as wrong_language. A reply written in English still fails, because its ordinary words still count | Engineering | Live e2e test: a Chinese schedule reply was handed off as tool_failure |
| 2026-12-08 | ask_mcp.md split into Phase 1 (today's monolithic backend and MCP server) and Phase 2 (new Customer and Staff services, 1 staff : N businesses). The profile tool we request is renamed `get_business_profile` (was `get_studio_profile`); our code and the local mock still use the old name until Rezerv confirms. We propose a customer toolset separate from the business workspace toolset, with the WhatsApp AI's credential limited to the customer toolset (question 14) | Proposed | Rezerv review of ask_mcp.md |
| 2026-12-10 | A YES (or 1) to a booking or cancellation question that timed out (10 minutes) no longer gets "that list has expired, type MENU". The new graph step `check_again` checks the remembered class or booking again, as step 2 of its flow does, and asks a fresh YES/NO, starting with the new fixed text `checked_again` ("That question timed out, so I checked again:"); a class that filled up or a booking that can no longer be cancelled is explained instead. Nothing is booked or cancelled on the late YES. A late NO gets the usual "not booked" / "not cancelled" reply. Lead consent and numbered lists still get "that list has expired". The six non-English versions of the new text are drafts (D-13). No contract change | Engineering | Project owner request; found in WhatsApp testing (a YES 19 minutes after the question) |
| 2026-12-10 | New per-conversation daily limit `LLM_RATE_LIMIT_PER_DAY` (default 100 messages that call the LLM, per studio-local day, next to 10 a minute and 60 an hour). Over it the AI stays silent with `suppression_reason: rate_limited`, as for the other limits, so no contract change; commands, YES/NO and numbers in a flow still work. A message count, not a cost per customer: one message costs a fraction of a cent with Haiku, so a dollar cap per customer would be hundreds of messages and harder to explain. Stored as a third `day` row in `conversation_llm_windows` (no schema change). The studio's daily budget stays the overall cost cap, since a sender can change numbers. The default of 100 is an engineering choice to confirm with Rezerv | Engineering | Project owner request |
| 2026-12-10 | Schema changes are numbered migrations (`storage/migrations.py`), recorded in a new `schema_migrations` table. Pending migrations run on the store's first operation, in one transaction under the PostgreSQL advisory lock, so a failed one changes nothing. Migration 1 is the existing tables (still `IF NOT EXISTS`), so existing databases adopt it without change. A database migrated by a newer release is used as it is, with a warning (migrations are additive, so a rollback keeps working). Running them at startup stays provisional until Rezerv answers D-11 question 3; a separate migrate command can be added if Rezerv runs migrations as a job | Provisional | D-11 |
| 2026-12-10 | A request whose `studio_policy_version` differs from the cached studio policy, or a studio cached as unknown, is looked up once more without the 60-second cache before it is rejected. Before, every message right after a studio changed its AI settings got `409 studio_policy_mismatch` until the cache expired, and a new studio got 403. The forced lookup reaches Rezerv at most once every 5 seconds per studio, so a gateway sending a wrong version cannot cause one lookup per message. No contract change | Engineering | Architecture review |
| 2026-12-10 | New `attention_reason` value `write_outcome_unknown`: a turn that fails after a booking, cancellation, checkout or lead change was sent to Rezerv (a timeout or dropped connection on the write, an unreadable answer, or the decision deadline stopping the turn mid-call) hands off with it instead of `tool_failure`, so staff know to check Rezerv before replying. A write Rezerv refused (the tool's own error answer) or one that was never sent stays `tool_failure`. The customer sees the usual handoff text. The write is not waited for past the deadline, so response times do not change. **Gateway change:** the new value must be accepted (and shown to staff); unknown values should be treated like `tool_failure`. A backend status other than confirmed (`pending`, `waitlisted`) still hands off with `tool_failure` | Engineering | Architecture review |
| 2026-12-10 | The reply language check accepts a Japanese reply without kana (kanji only, such as "土曜日: 08:00-18:00") when the model declares it wrote Japanese, as the input language rule already does. Before, a short Japanese answer read as Chinese and was handed off with `tool_failure` (wrong_language). A kanji-only reply the model calls Chinese, or a reply without kanji or kana, is still rejected. Accepted risk: a short Chinese reply that the model wrongly declares Japanese now passes. No prompt or contract change | Engineering | Live LLM test: the Japanese Saturday-hours reply was rejected 3 times in 4 |
| 2026-12-11 | `recent_messages` out of order is sorted by `sent_at` (stable, so equal times keep the gateway's order) and logged as `history_reordered`, instead of rejected with `422 validation_error`. A phone that was offline delivers its messages late with the time they were typed, after AI replies the gateway stamped on delivery; the out-of-order history then made every later message in the chat fail until it left the last 10, so the customer got no reply at all. History is context only, so sorting it is safe. Relaxes the contract (no gateway change needed) | Engineering | WhatsApp test: messages queued on a phone with slow wifi arrived 30 minutes late and the AI stopped replying (POC log: four 422s, fields=body.recent_messages) |
| 2026-12-11 | Back to assistant: a handoff the customer asked for (`human_requested`) or caused by messages the AI did not understand (`unsupported_request`) now ends with "Want to keep chatting with the assistant in the meantime? Reply MENU." and a "Back to assistant" reply button (id `1`). While staff own the chat, MENU or the button gets "You're back with the assistant!" with the new response field `release_human_takeover: true`, provided no staff message came after the handoff, `staff_active` is false and the AI would be allowed to answer once released (not paused, not off, not the team's hours). The gateway clears `human_takeover`, raises `state_version`, and keeps its veto when staff picked the chat up meanwhile. Other handoffs (complaints, refunds, medical, payment, failures, unknown numbers of members-only studios) never offer it. The offer is stored with the conversation state (`back_to_assistant_offered_at`, inside `state_json`, so no migration). When the studio set staff hours, the handoff names when the team is back instead of the next opening. Four new fixed messages; non-English versions are drafts (D-13). **Gateway change:** honour `release_human_takeover` (optional; ignoring it keeps the chat with staff) | Provisional | Project owner request: let a customer waiting for staff choose to return to the AI |
