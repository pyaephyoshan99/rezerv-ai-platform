# Architecture

How the WhatsApp AI (`services/whatsapp_ai`) is built. Diagrams:
[architecture-diagram.md](architecture-diagram.md). The step-by-step conversation graph:
[conversation-graph.md](conversation-graph.md).

## Request flow

```
Gateway ──POST /api/v1/ai/messages──▶ FastAPI
  RequestContextMiddleware     correlation ID, request log, last-resort 500
  ConcurrencyLimitMiddleware   503 service_busy above MAX_CONCURRENT_REQUESTS
  GatewayAuthentication        401 before any body handling (/api/*)
  BodySizeLimitMiddleware      413 above MAX_REQUEST_BODY_BYTES
  routes.process_message       validates the contract, maps rejections to HTTP
        │
        ▼
  Orchestrator.process                         services/whatsapp_ai/src/whatsapp_ai/orchestration/orchestrator.py
   1  studio policy + version check            StudioConfigProvider (cached 60 s)
   2  claim (studio, channel, message_id)      ConversationStore
   3  conversation lease                       ConversationStore
   4  load workflow state                      ConversationStore
   5  conversation gate                        conversation_gate.py (staff ownership, AI mode,
                                               staff hours, backup after N minutes)
      members only: unknown number -> staff    orchestrator.py (before any model call)
   6-11 ConversationGraph.decide  (LangGraph, under AI_REQUEST_TIMEOUT_SECONDS)
        fixed text for the language            localization/fixed_text_translations.py (one LLM translation per new language)
        checkout status, if a link is out      workflows/payments.py (MCP; a paid checkout is answered at once)
        commands: STAFF / MENU                 conversation_graph/nodes/entry.py, main_menu.py, text_commands.py
        input_guardrails: prompt injection     guardrails/injection_guard.py
        pending_reply: numbers / YES / NO      conversation_graph/nodes/entry.py
        LLM limit reached? -> silence          llm_limits.py (usage read before the graph; also checked for menu picks answered by the LLM)
        classify (LLM) + escalation rules      llm/classifier.py, conversation_graph/intent_rules.py
        routing to the next node               conversation_graph/edges.py, intent_rules.py
        answer and workflow nodes              information/, workflows/*
          new lead (unknown number)            workflows/leads.py (consent -> name -> email, then staff;
                                               a name or email answer is classified before it is used)
          finding requested classes            class_search.py (schedule, availability, booking)
          answering information questions      information/answers.py (one or several per message)
          facts for each question              information/facts.py
          grounded replies (LLM)               llm/reply_generator.py + guardrails/grounding.py
          business data                        BusinessTools (MCP adapter)
  12  count LLM usage for the limits (if the LLM was called)    ConversationStore
      build response (text, tappable choices), save state       response_builder.py
      and outcome in one transaction
  13  return the observed state_version
```

A tool error or the deadline hands off with `tool_failure`, or with
`write_outcome_unknown` when a booking, cancellation, checkout or lead change was already
sent to Rezerv in that turn (`orchestration/business_writes.py`): staff then check Rezerv
before replying. A studio policy whose version differs from the request's is read again
without the cache before the message is rejected (step 1).

No database transaction is held open across LLM or MCP calls. Each store operation is
one short transaction.

## Conversation graph (LangGraph)

Steps 6 to 11 are a LangGraph `StateGraph` in `services/whatsapp_ai/src/whatsapp_ai/orchestration/conversation_graph/`:

| File | Holds |
|---|---|
| `state.py` | `TurnState`: what passes between nodes during one turn |
| `nodes/` | One method per step, a file per area: `entry.py` (commands, guardrails, pending reply, classify), `replies.py` (fixed replies, handoffs, information answers), `flows.py` (booking, cancellation, credits), `leads.py` (new leads); `ConversationNodes` in `__init__.py` combines them |
| `edges.py` | Every routing rule (which node runs next), all in code |
| `graph.py` | Wiring, compilation, and `ConversationGraph.decide` used by the orchestrator |
| `intent_rules.py` | Which intents go to staff, are answered, or start a flow |
| `text_commands.py` | STAFF, MENU, YES/NO and numbered replies, read without the LLM |
| `main_menu.py` | The numbered MENU of options this customer may use |

Rules that keep it safe and simple:

- **No checkpointer.** Conversation state is saved by `ConversationStore` together with
  the outcome, in one transaction. The graph state lives for one turn only.
- **Code decides every edge.** The LLM classifies and words grounded replies; it never
  picks the next node or a tool.
- **Business rules stay outside the graph.** Which intents escalate, are answered or
  start a flow is in `intent_rules.py`; answers in `services/whatsapp_ai/src/whatsapp_ai/orchestration/information/`; flows
  in `workflows/`. Nodes and edges only call them.
- **Tracing is always off.** Each run is wrapped in `langsmith.tracing_context(enabled=False)`,
  so no customer text can be sent to LangSmith, whatever the environment says.
- **The diagram is generated** from the compiled graph:
  [conversation-graph.md](conversation-graph.md). A test
  fails while it is out of date; regenerate with
  `uv run python -m services.whatsapp_ai.tests.support.conversation_graph_diagram`.

To add a flow (for example rescheduling):

1. `models/domain.py`: the intent (`Intent`), its workflow states (`WorkflowState`; a
   YES/NO step also goes in `CONFIRMATION_STATES`) and, for a numbered pick, a
   `ChoicePurpose`. List the new intent in the classification prompt (a new prompt
   version under `llm/prompts/`).
2. A new `workflows/` module with the business logic. Use `TurnContext.action_blocker`
   for its permission check, `TurnContext.offer_choices` for a numbered pick and
   `formatting.yes_no_choices` for a confirmation.
3. `nodes/`: one node per step, in the file for its area (`flows.py` for a flow). `graph.py` registers every node automatically, and any
   node that is not an entry node ends the turn.
4. `edges.py` and `intent_rules.py`: the intent in `FLOW_INTENTS` and `_FLOW_START_NODES`,
   a numbered pick in `_SELECTION_NODES`, a YES/NO step in `_CONFIRMATION_NODES`.
5. Optionally, a MENU entry in `main_menu.py` with its fixed text in
   `localization/customer_copy.yaml`.
6. Regenerate the diagram (the command above).

Tests fail when a step is forgotten: an intent missing from the prompt, a flow intent
without a start node, or a confirmation state without its YES and NO nodes.

## Studio settings (AI Agent page)

Every studio's settings come from Rezerv in the studio profile (MCP `get_studio_profile`),
cached for 60 seconds, and are typed in `models/studio.py`. The settings page on the
Rezerv dashboard sets them; the contract is [ai-agent-settings.md](ai-agent-settings.md).

| Setting | Applied in |
|---|---|
| `ai_mode` (`off`, `off_hours`, `off_hours_and_idle`, `always`) and `staff_hours` | `conversation_gate.py`, `business_hours.team_is_replying` |
| `staff_backup_minutes` (answer if the team has not replied in N minutes) | `conversation_gate.staff_reply_is_overdue`, from `received_at` and `recent_messages` |
| `audience` (`everyone`, `members_only`) | `orchestrator.py` (members only), `TurnContext.may_share_information` |
| `allowed_actions` | Each workflow's blocker, the main menu; `lead_capture` turns the new-lead flow on (`workflows/leads.py`, with `ENABLE_LEAD_CAPTURE`) |
| `handover_when_upset` | `intent_rules.escalation_reason` |
| `reply_language` (`client`, `english`) | `orchestrator.py` and `TurnContext.with_language` |
| `tone` (`friendly`, `professional`, `short_and_simple`) | The reply-writing prompt (`reply_generation_v10`) |
| `extra_knowledge` | A studio fact with FAQ and location answers (`information/facts.py`) |
| `privacy_url` | The privacy line under the new-lead consent question (`workflows/leads.py`) |

Refunds, complaints, medical questions, membership freezes and payment problems always
go to staff, whatever the settings (`intent_rules.ESCALATING_INTENTS`).

## Replies and tappable choices

A reply is fixed text (`localization/customer_copy.yaml`), a grounded answer written by
the LLM from trusted facts, or both. The response builder adds the AI disclosure at the
start of a session, and the STAFF line to later handoffs and "not understood" replies.
Class dates in fixed text are written the local way per prewritten language ("Tue 8 Dec,
09:00", "12月8日（周二）09:00"; `short_dates` in the copy file) and prices as "SGD 350".

When a reply asks the customer to pick (the MENU, a class, a booking to cancel, a credit
package) or to confirm (YES/NO), it carries `response.choices`: a WhatsApp list or reply
buttons, with `choices.text` (the question alone) to send with them. `response.text`
keeps the numbered version for channels without buttons. A tap comes back as the
option's number, which `pending_reply` reads like a typed number, so the request never
changes. Built in `orchestration/formatting.py` (`list_choices`, `yes_no_choices`) and
`response_builder.py`; contract in [api-contract.md](api-contract.md).

## Layers

| Layer | Package | Depends on |
|---|---|---|
| HTTP | `services/whatsapp_ai/src/whatsapp_ai/api` | orchestration, models |
| Orchestration | `services/whatsapp_ai/src/whatsapp_ai/orchestration` | models, llm, guardrails, language, localization, integrations (protocols), storage (protocol) |
| Localization | `services/whatsapp_ai/src/whatsapp_ai/localization` | models, llm, language, storage (protocol) |
| LLM | `services/whatsapp_ai/src/whatsapp_ai/llm` | models, guardrails |
| Guardrails | `services/whatsapp_ai/src/whatsapp_ai/guardrails` | language, models |
| Language | `services/whatsapp_ai/src/whatsapp_ai/language` | models |
| Integrations | `services/whatsapp_ai/src/whatsapp_ai/integrations` | models |
| Storage | `services/whatsapp_ai/src/whatsapp_ai/storage` | models |
| Models | `services/whatsapp_ai/src/whatsapp_ai/models` | nothing internal |
| Shared | `packages/rezerv_common` (HTTP errors and middleware, SQL adapters, MCP transport, Anthropic usage, logging) | no service |

The orchestration layer depends only on protocols (`ConversationStore`, `BusinessTools`,
`StudioConfigProvider`, `LLMClient`). `services/whatsapp_ai/src/whatsapp_ai/dependencies.py` wires the real implementations, and
tests wire fakes from `services/whatsapp_ai/tests/fakes/`. `services/whatsapp_ai/src/whatsapp_ai/` never imports from `services/whatsapp_ai/tests/`, and
`tests/test_repository_layout.py` enforces this.

## Languages

Customers may write in any language. The script of the text, then the model's ISO 639
code, decides the language ([detection.py](../services/whatsapp_ai/src/whatsapp_ai/language/detection.py)); AI-written
answers are generated in it, and the grounding check requires the customer's script.

Fixed text has two sources:

| Languages | Fixed text | When the LLM is down |
|---|---|---|
| en, th, zh, ja, id, ms, fil | Prewritten text in `customer_copy.yaml` (English final, the others drafts until approved), plus local YES/NO words | In the language |
| Any other | English text machine-translated once per language (parallel batches), checked with the file's rules and the customer's script, saved in the `fixed_text_translations` table | English |

A turn waits at most 8 seconds for a translation (twice in the rare turn where the
customer switches to a second untranslated language); a slower one finishes in the
background for the next message. A failed language is retried after 5 minutes. Only English fixed text
is sent for translation, never customer text. Command words (STAFF, MENU, YES, NO) stay
English in every translation.

Saved translations are keyed by language and a hash of the English text, so every
replica uses the same wording, a restart costs no model call, and changed English text
is translated again. To correct a translation, run `python -m whatsapp_ai.cli.review_translations`
(export, edit, approve) or update its row and mark it reviewed; replicas load it on
their next start, and a row that breaks the rules is not used:

```sql
UPDATE fixed_text_translations
SET translation_json = '<corrected JSON>', review_status = 'reviewed'
WHERE language = 'ko' AND source_version = '<current version>';
```

Other language safeguards:

- Confirmations are answered `1 (YES)` or `2 (NO)`, which works in every language; the
  prewritten languages also accept local words such as ใช่ or はい.
- Prompt injection: the pattern guard covers the prewritten languages, and the
  classification model flags attempts in any language (`suspected_prompt_injection`).
- Reply language: the prewritten languages are checked by script (Japanese without kana
  only when the model declares Japanese, since kanji alone reads as Chinese). For any other language,
  the model declares the language it wrote in and it must match; a non-Latin customer
  script must also match. A customer writing in Latin letters may be romanizing
  ("annyeong"), so the reply may use the language's own script.

## Safety layers (FR-24)

| Layer | Where | What |
|---|---|---|
| Input | request models, normalization, injection guard | Text only, size limits, normalized text, attacks handed to staff before any model call |
| Decision | conversation graph edges, workflows | Fixed intent and operation allow-lists; verification, studio permissions and feature flags checked in code; model output never grants authority |
| Output | grounding guard, response builder | Replies must cite provided facts, match the language, and contain no unknown links, emails or numbers (every number, single digits included; "8:00" matches "08:00"); disclosure, STAFF line and handoffs are fixed copy |
| Tools | MCP client | Only tools in the reviewed approved-tools snapshot; each call needs the tool verified unchanged in the server's catalog within `MCP_CATALOG_CACHE_SECONDS`, or it fails closed before anything is sent |
| Action | workflows | Bookings, cancellations and checkouts need a verified customer, studio permission, feature flag, pending confirmation, revalidation, idempotency key and a confirmed backend result. The new-lead writes (`create_lead`, `update_lead`) are the only ones for unverified senders: they need the studio's `lead_capture` action, `ENABLE_LEAD_CAPTURE`, an audience other than `members_only` and the sender's YES to the consent question; the AI never stores or repeats the name or email |

## State and retention (FR-05, FR-25)

| Table | Contents | Expiry |
|---|---|---|
| `conversation_states` | Workflow state, language, offered choice IDs, selections, highest `state_version`, revision. **No message text.** | `WORKFLOW_SESSION_TTL_SECONDS` of inactivity |
| `message_claims` | Claim status and the completed response (which contains the proposed reply text and its choices) | `MESSAGE_DEDUP_RETENTION_SECONDS` |
| `conversation_leases` | Lease holder and expiry | `MESSAGE_CLAIM_LEASE_SECONDS` |
| `fixed_text_translations` | Machine-translated fixed text per language and English version, with `review_status`. **No customer data.** | Reviewed rows: never (a few KB per language). Unreviewed rows for older English text: one day after the text changes |
| `conversation_llm_windows` | LLM messages per conversation in the current clock minute and hour, for the rate limits. **No message text.** | Until the window ends |
| `studio_llm_spend` | Estimated LLM cost per studio and studio-local day, for the daily budget. **No customer data.** | 2 days |
| `schema_migrations` | The schema migrations applied to this database (`storage/migrations.py`). **No customer data.** | Never |

The schema is built by numbered migrations, applied on the store's first operation in one
transaction under the PostgreSQL advisory lock. To change it, append a migration; never
edit a released one, and keep changes additive (old replicas and rollbacks run on the new
schema). See the rules at the top of `storage/migrations.py`.

A background loop on every replica deletes expired rows every
`CLEANUP_INTERVAL_SECONDS`. To delete one conversation on request, run:

```bash
python -m whatsapp_ai.cli.delete_conversation --studio-id S --channel whatsapp --conversation-id C
```

## What is deliberately missing

These pieces wait for Rezerv contracts. Nothing stands in for them, so until they exist
the service reports not ready and hands related intents to staff:

- Rezerv's real studio configuration source (D-05). Until then studio settings come
  from the MCP server's `get_studio_profile` tool;
- Rezerv's approved MCP tool contracts (D-03, D-04). The business-tool adapter is built
  and runs against the local MCP server meanwhile, sending `business_id` and the
  customer's `customer_id` with every call. What the AI needs from Rezerv's server is
  listed for the MCP developer ([ask_mcp.md](ask_mcp.md));
- the AI Agent settings in Rezerv's studio profile ([ai-agent-settings.md](ai-agent-settings.md)).
  Without them, studios keep the behaviour from before the settings page;
- approved translations of the fixed copy (D-13). Production startup refuses to run
  without them.
