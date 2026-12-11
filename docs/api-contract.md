# API Contract

Internal API, called only by the Rezerv messaging gateway. Never expose it publicly.
The interactive docs and `/openapi.json` are disabled, because the service exposes only
three routes (FR-22). This page is the contract.

| Method | Path | Auth | Purpose |
|---|---|---|---|
| GET | `/health` | none | Liveness: the process is serving requests |
| GET | `/ready` | none | Readiness: every required dependency is present and healthy |
| POST | `/api/v1/ai/messages` | gateway | Propose a reply to one inbound text message |

## Authentication

`Authorization: Bearer <INTERNAL_API_TOKEN>` (at least 32 characters). This is
provisional until Rezerv approves the gateway auth mechanism (decision D-06).

Authentication runs **before** the body is read, so an unauthenticated caller always
gets `401`, whatever the payload looks like.

## POST /api/v1/ai/messages

### Request

```json
{
  "business_id": "studio_101",
  "channel": "whatsapp",
  "conversation_id": "conv_8f3a2c",
  "message_id": "wamid.HBgLNjU5ODc2NTQzMjEVAgARGBI",
  "received_at": "2026-11-03T21:30:00+08:00",
  "correlation_id": "req_01JEXAMPLE",
  "customer": {
    "external_id": "wa_7c1e9b0d",
    "rezerv_customer_id": "customer_123",
    "customer_verified": true
  },
  "message": { "type": "text", "text": "And on Saturday?" },
  "recent_messages": [
    { "role": "customer", "text": "What time do you open?", "sent_at": "2026-11-03T21:28:00+08:00" },
    { "role": "ai", "text": "We are open Monday to Friday 07:00-21:00. Reply STAFF to speak to our team.", "sent_at": "2026-11-03T21:28:05+08:00" }
  ],
  "policy_context": {
    "ai_allowed": true,
    "human_takeover": false,
    "ai_paused": false,
    "state_version": 18,
    "staff_active": false,
    "pause_until": null,
    "business_hours_state": null,
    "studio_policy_version": "policy-v1"
  }
}
```

| Field | Rules |
|---|---|
| all | Unknown fields are rejected; strings are trimmed; timestamps need an offset |
| `business_id`, `message_id`, `rezerv_customer_id` | Opaque printable ASCII without spaces, 1 to 256 characters. `business_id` is the Rezerv business (the studio) |
| `conversation_id`, `customer.external_id` | Opaque; values that look like phone numbers are rejected |
| `channel` | `whatsapp`, `facebook_messenger`, `instagram_messenger`, `web_chat` |
| `correlation_id` | `[A-Za-z0-9._:-]`, 1 to 128 characters |
| `customer` | `customer_verified=true` requires `rezerv_customer_id`; `false` requires it absent |
| `message.type` | Must be `"text"`; anything else returns `422 unsupported_input` |
| `message.text` | 1 to 4,096 characters (WhatsApp's own limit), not blank |
| `recent_messages` | At most `CONVERSATION_MAX_MESSAGES` (10) **delivered** messages, oldest first, excluding the current one (history out of order, such as a late message from a phone that was offline, is sorted by `sent_at`, not rejected); `role` is `customer`, `ai` or `staff`; each text at most 2,000 characters |
| `policy_context.state_version` | Integer ≥ 0 |
| `policy_context.business_hours_state` | `"open"`, `"closed"` or null; only `"open"` changes behavior (pending D-09) |

### Response (text)

```json
{
  "conversation_id": "conv_8f3a2c",
  "correlation_id": "req_01JEXAMPLE",
  "state_version": 18,
  "intents": ["business_hours"],
  "language": "en",
  "response": { "type": "text", "text": "On Saturday we are open 08:00-18:00.\n\nReply STAFF to speak to our team." },
  "workflow_state": "idle",
  "requires_human": false,
  "needs_attention": false,
  "attention_reason": null,
  "ai_generated": true,
  "disclosure_required": false,
  "suppression_reason": null,
  "marker_preference": "Rezerv AI",
  "release_human_takeover": false,
  "llm_usage": { "model": "claude-haiku-5-5", "calls": 2, "input_tokens": 2480, "output_tokens": 455,
                 "estimated_cost_usd": 0.004755 }
}
```

- `response.text` is complete and ready to send. When `disclosure_required` is true,
  the text already starts with the AI disclosure. When the session starts with just a greeting, it is one welcome message
  that includes the disclosure, with the studio opening line as its first line. Later AI replies end with the STAFF
  instruction only when the AI could not help: a handoff (including a tool failure) or a
  message it did not understand. STAFF works at any time either way.
- `state_version` echoes the version this decision observed. The gateway must drop the
  proposal if ownership changed since.
- A pending menu, selection or YES/NO confirmation is dropped when staff own the
  conversation (`human_takeover` or a pause) or when `state_version` is higher than the
  AI last saw. After a hand-back, an old number or YES therefore starts nothing; the
  customer begins again. This relies on the gateway raising `state_version` on every
  ownership change (D-09).
- `intents` lists every intent detected in the message, with the one the reply acts on first:
  "How much is a class? Book me into yoga" gives `["book_class", "pricing"]`. It is `[]`
  when the reply answers no intent (commands, menus, numbered replies the AI did not
  understand, suspected prompt injection, `no_action`).
  **Breaking change (2026-11-20):** this replaces `intent`, which was a single value or
  null; the gateway must read the `intents` list.
- `requires_human` and `needs_attention` are true exactly when `attention_reason` is set.
  The conversation then belongs in the Need Attention queue.
- `release_human_takeover` is true when a customer waiting for staff chose to come back
  to the assistant ("Back to assistant", below). Default false.
- `llm_usage` (optional, informational) is the token usage the LLM provider reported for
  this message, summed over its calls (usually classification plus reply). It is `null`
  when no LLM call was made: commands, numbered and YES/NO replies, suppressed messages.
  A retried `message_id` returns the same values, so record usage once per `message_id`.
  `input_tokens` includes cached tokens and `output_tokens` includes thinking tokens.
  `estimated_cost_usd` is estimated from the configured LLM prices (cached input counted
  at the full price, so it errs high) and is `null` when no prices are configured. It is
  for monitoring, not billing.
  **Draft, pending gateway agreement:** field names may still change.
- **LLM limits.** A message that would call the LLM gets `no_action` when its
  conversation already sent `LLM_RATE_LIMIT_PER_MINUTE` (default 10) such messages this
  clock minute, `LLM_RATE_LIMIT_PER_HOUR` (default 60) this clock hour or
  `LLM_RATE_LIMIT_PER_DAY` (default 100) this studio-local day
  (`suppression_reason: rate_limited`), or when the studio's estimated LLM cost today
  reached `STUDIO_DAILY_LLM_BUDGET_USD` (`llm_budget_exceeded`, off by default). Commands,
  YES/NO and numbered replies in a flow are never limited; a main-menu pick answered by
  the LLM is limited like a written message. The AI stays silent and does not raise
  `needs_attention`; the conversation stays visible in the inbox as usual.
  **Draft, pending gateway agreement.**

### Response (tappable choices)

A reply that asks the customer to pick (the MENU, a class, a booking to cancel, a credit
package, or YES/NO) also carries `response.choices`:

```json
"response": {
  "type": "text",
  "text": "Which class would you like?\n1. Yoga Flow · Wednesday 2026-11-04, 09:30 · Main Studio\n2. ...\nJust reply with the number of your choice.\n\nReply STAFF to speak to our team.",
  "choices": {
    "style": "list",
    "text": "Which class would you like?\n\nReply STAFF to speak to our team.",
    "button_label": "See classes",
    "options": [
      { "id": "1", "title": "Yoga Flow", "description": "Wednesday 2026-11-04, 09:30 · Main Studio" },
      { "id": "2", "title": "Yoga Flow", "description": "Thursday 2026-11-05, 09:30 · Main Studio" }
    ]
  }
}
```

- **Send `choices.text` with the list or buttons, not `response.text`.** It is the same
  reply without the numbered options and without "reply with a number / YES / NO", so the
  customer does not see every option twice. It already has the disclosure or STAFF line when the reply needs one.
- `style` is `list` (a WhatsApp list message opened with `button_label`, such as "See
  classes", up to 10 rows) or `buttons` (reply buttons, up to 3; YES/NO is two buttons
  with ids `1` and `2`).
- Titles are at most 24 characters, descriptions at most 72, and button titles and
  `button_label` at most 20, all in the customer's language. Longer values are already
  cut, with an ellipsis.
- **A tap must come back as a normal message whose text is the option's `id`.** The AI
  reads it exactly like the customer typing that number.
- `response.text` still lists the options as numbers, so `choices` may be ignored.
  `choices` is left out (null) when `choices.text` would be longer than 1,024 characters,
  the limit of an interactive message body, and for silence. A handoff has choices only
  for the "Back to assistant" button (below).
- Added 2026-11-29; optional and backwards compatible. **Draft, pending gateway agreement.**

### Back to assistant

A handoff the customer may leave, because they asked for staff (`human_requested`) or the
AI did not understand them (`unsupported_request`), ends with "Want to keep chatting with
the assistant in the meantime? Reply MENU." and carries one reply button:

```json
"choices": { "style": "buttons", "text": "...", "button_label": null,
             "options": [ { "id": "1", "title": "Back to assistant", "description": null } ] }
```

While staff own the chat (`human_takeover: true`), the AI stays silent as usual, except
when the customer taps that button (text `1`) or types MENU, and all of these hold:

- no staff message in `recent_messages` was sent after the handoff;
- `staff_active` is false;
- the AI would be allowed to answer once the chat is released: not paused, AI allowed,
  `ai_mode` not off, and not inside the team's hours in the off-hours modes.

Then the reply is "You're back with the assistant! 😊 What can I help you with? Type
MENU to see your options." with `release_human_takeover: true`, no `attention_reason`
and no choices. Otherwise the response is the usual `no_action` (`human_takeover`).

- **The gateway decides.** On `release_human_takeover: true` it sets `human_takeover`
  to false and raises `state_version` (an ownership change), then sends the text. If a
  staff member picked the chat up since (replied, claimed or assigned it), it keeps the
  takeover and drops the reply: the usual final veto.
- Handoffs staff must handle (`complaint`, `refund_request`, `membership_freeze`,
  `payment_problem`, `medical_question`, `negative_sentiment`,
  `suspected_prompt_injection`, `tool_failure`, `write_outcome_unknown`, `lead_pending`)
  never offer the way back. Neither does a members-only studio to an unknown number.
- The offer lasts until the AI answers again, a pause, or a hand-back that raises
  `state_version`. Any other message while staff own the chat stays silent.
- When the gateway did not take the chat over, the AI is answering anyway: the button
  gets the same "You're back" text with `release_human_takeover: false`, and MENU shows
  the menu.
- When the studio set staff hours (`staff_hours`), the handoff names when the team is
  back ("Our team is back at Wednesday 10:00 and will reply to you then.") instead of
  the studio's next opening.
- Added 2026-12-11; optional and backwards compatible (a gateway that ignores the flag
  only keeps the chat with staff). **Draft, pending gateway agreement.**

### Response (suppressed)

```json
{ "response": { "type": "no_action", "text": null }, "ai_generated": false,
  "disclosure_required": false, "suppression_reason": "human_takeover", "...": "..." }
```

### Enumerations

| Field | Values |
|---|---|
| `language` | The customer's language as a lowercase ISO 639 code (`en`, `th`, `ko`, `hi`, `es`…), or null. `en`, `th`, `zh`, `ja`, `id`, `ms` and `fil` have prewritten fixed text; any other language gets machine-translated fixed text |
| `intents` | A list of: greeting, thank_you, faq, class_schedule, class_availability, book_class, cancel_class, my_bookings, buy_credits, credit_balance, membership_info, pricing, business_hours, location, human_request, complaint, refund_request, membership_freeze, payment_problem, medical_question, unknown; empty for commands and menus |
| `workflow_state` | idle, awaiting_menu_selection, awaiting_class_selection, awaiting_booking_confirmation, awaiting_cancellation_selection, awaiting_cancellation_confirmation, awaiting_credit_package_selection, checkout_link_issued, awaiting_lead_consent, awaiting_lead_name, awaiting_lead_email, human_handoff, completed |
| `attention_reason` | human_requested, complaint, refund_request, membership_freeze, payment_problem, medical_question, negative_sentiment, suspected_prompt_injection, unsupported_request, tool_failure, write_outcome_unknown, lead_pending |
| `suppression_reason` | stale_state_version, human_takeover, ai_paused, ai_not_allowed, ai_mode_off, staff_hours, staff_active, duplicate_in_progress, rate_limited, llm_budget_exceeded |

### Errors

Every error body has the same shape:

```json
{ "error": { "code": "studio_policy_mismatch", "message": "The gateway studio policy version is out of date." } }
```

| HTTP | code | Gateway action |
|---|---|---|
| 401 | `unauthorized` | Fix the credential; do not retry as is |
| 403 | `studio_not_authorized` | Studio has no trusted configuration; route to staff |
| 409 | `studio_policy_mismatch` | Refresh the studio policy version, then retry. Before answering 409 the service reads the policy again without its cache, so a 409 means Rezerv's configuration really has another version |
| 409 | `message_id_conflict` | The `message_id` was already used in another conversation. Do not retry: it is a gateway bug (each WhatsApp message has its own id) |
| 413 | `request_too_large` | Trim `recent_messages`; the body limit is `MAX_REQUEST_BODY_BYTES` |
| 422 | `unsupported_input` | Non-text message reached the service; send fixed text instead |
| 422 | `validation_error` | Fix the payload |
| other 4xx | `bad_request` | Fix the request; do not retry as is |
| 503 | `conversation_busy` | Retry after `Retry-After` with the same `message_id` |
| 503 | `not_ready`, `service_busy` | Retry with backoff |
| 503 | `authentication_not_configured` | Service misconfigured; alert |
| 500 | `internal_error` | Retry with the same `message_id` (the claim is released) |

Model, MCP and deadline failures are **not** HTTP errors. They return `200` with a staff
handoff and `attention_reason: "tool_failure"`. A question the studio's information does
not answer is handed off with `unsupported_request` instead.

When the failure comes after a booking, cancellation, checkout or lead change was sent to
Rezerv (the call timed out or its connection dropped, its answer could not be read, or
the deadline stopped the turn), the reason is `write_outcome_unknown`: the change may have
happened although the customer was not told. Staff should check Rezerv before replying.
A change Rezerv refused (the tool's own error answer) stays `tool_failure`.

## Correlation IDs

Send `correlation_id` in the body, and optionally the same value in `X-Correlation-ID`.
Every response carries `X-Correlation-ID`. On the message endpoint it is the body's
`correlation_id`, including on errors raised after the body was validated. Every log
line for the request includes it.

## curl examples

```bash
curl -s http://localhost:8001/health
curl -s -i http://localhost:8001/ready

curl -s -i -X POST http://localhost:8001/api/v1/ai/messages \
  -H "Authorization: Bearer $INTERNAL_API_TOKEN" \
  -H "Content-Type: application/json" \
  -H "X-Correlation-ID: req_01JEXAMPLE" \
  -d @request.json
```
