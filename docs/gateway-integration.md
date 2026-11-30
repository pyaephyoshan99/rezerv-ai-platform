# Gateway Integration Guide

For the Rezerv messaging gateway (.NET) team. It covers what the gateway must send,
what it must do with each response, and what this service never does.

## Responsibilities

| Gateway | AI Orchestrator |
|---|---|
| Meta webhooks, signatures, provider credentials | Guardrails, language, intent |
| Business number → `business_id` | Workflows, numbered menus, YES/NO confirmations |
| Filtering non-text messages (with fixed replies) | Approved business-tool calls through MCP |
| Message ledger, including staff coexistence echoes | Handoff and Need Attention decisions |
| Customer verification (`customer_verified`) | Short-lived workflow state, deduplication |
| Ownership: takeover, pause, staff activity, `state_version` | Reply proposals with metadata |
| Proposal + outbox in one transaction; final veto; send | **Never** sends messages or stores message text |

## Calling the service

1. **One call per inbound text message**, after it is in the ledger.
2. **Retries reuse the same `message_id`.** The service deduplicates on
   `(business_id, channel, message_id)`:
   - completed duplicate → the identical stored response;
   - duplicate still processing → `no_action` with `duplicate_in_progress`;
   - the same `message_id` in a **different** conversation → `409 message_id_conflict`.
     The stored answer of the other conversation is never returned. Do not retry.

   A conversation sending messages too fast, or a studio over its daily LLM budget, also
   gets `no_action` (`rate_limited`, `llm_budget_exceeded`). Do not retry these: the
   message was handled, the AI just stays silent.
3. **Messages in one conversation are processed in order** across replicas. A second
   message arriving while the first is processing waits up to
   `CONVERSATION_LOCK_TIMEOUT_SECONDS`, then gets `503 conversation_busy` with
   `Retry-After`. Retry it.
4. **`recent_messages`** holds up to 10 messages that were actually **delivered**,
   oldest first, excluding the current message. Include staff messages, including
   coexistence echoes. The AI decides whether to show the disclosure from this history,
   so a vetoed (never delivered) AI reply must not appear in it. Send an empty list only
   for a genuinely new conversation.
5. **`policy_context`** is the gateway's ownership snapshot at the time of the call.
6. **Rate limiting belongs to the gateway (or ingress) first.** Limit per phone number
   and studio before calling the service (proposed: 5 LLM-backed messages a minute, 30
   an hour), and per credential and source in general, answering `429` with
   `Retry-After`. The service only adds a second line of defense: at most
   `MAX_CONCURRENT_REQUESTS` requests at once (`503 service_busy`), 10 LLM messages a
   minute and 60 an hour per conversation, and a daily LLM budget per studio.

## Handling the response

```
response.type == "no_action"  -> send nothing (suppression_reason says why)
response.type == "text"       -> store proposal + outbox job in one transaction
                                 outbox worker: wait staff-priority window,
                                 re-check ownership and state_version,
                                 drop if changed, else send response.text as is
needs_attention == true       -> put the conversation in the Need Attention queue
                                 with attention_reason
```

- Send `response.text` unchanged. It already contains the disclosure, when required,
  and the STAFF instruction.
- `marker_preference` is the studio's AI marker for gateway-side rendering.
- `llm_usage` is optional token usage for this message, or null. It can be stored next
  to a credit charge; keyed by `message_id`, it never needs to be counted twice.
- The service never promises exactly-once delivery. The outbox and the final veto make
  delivery safe.

### Tappable choices (optional)

When `response.choices` is set, send it as a WhatsApp **interactive** message instead
of plain text (allowed without a template inside the 24-hour customer-service window):

- `style: "list"` -> an interactive list: body `choices.text`, button `button_label`,
  one section with one row per option (`id`, `title`, `description`).
- `style: "buttons"` -> interactive reply buttons: body `choices.text`, one button per
  option (`id`, `title`).
- Use `choices.text`, not `response.text`: it leaves out the numbered options, which
  the list or buttons already show.
- When the customer taps, WhatsApp's webhook carries `interactive.list_reply.id` or
  `interactive.button_reply.id`. Forward it to the AI as an ordinary text message whose
  `message.text` is that id (for example `"1"`), with the tap's own WhatsApp message id
  as `message_id`, and store it in the history as the customer's message.
- Without `choices`, or if the interactive send fails, send `response.text` as plain
  text: it lists the options as numbers.

Details and limits: [api-contract.md](api-contract.md), "Response (tappable choices)".

## Ownership rules the service applies (FR-20)

Evaluated in this order. The first match returns `no_action`:

| Condition | suppression_reason |
|---|---|
| `state_version` lower than the highest already seen | `stale_state_version` |
| `human_takeover` | `human_takeover` |
| `ai_paused`, or `pause_until` in the future | `ai_paused` |
| `ai_allowed == false` | `ai_not_allowed` |
| studio `ai_mode == off` | `ai_mode_off` |
| `ai_mode == off_hours` and studio open (or `business_hours_state == "open"`) | `staff_hours` |
| `ai_mode == off_hours_and_idle`, studio open and `staff_active` | `staff_active` |

## Customer commands

Customers can always type **STAFF** to be handed to the team, or **MENU** for a numbered
list of what the AI can do. Numbered replies and YES/NO are accepted only while a menu
or confirmation is pending (menus 15 minutes, workflow choices 10 minutes).

## Open items for the gateway team

See [decisions-and-open-questions.md](decisions-and-open-questions.md): D-06 (auth mechanism), D-07
(verification procedure), D-08 (`recent_messages` delivery), D-09 (`state_version`
rules) and D-15 (staff-priority wait and final veto).
