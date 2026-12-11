# Gateway Integration Guide

For: the Rezerv messaging gateway (.NET) team. From: the WhatsApp AI team. Updated
2026-12-03 (typing indicator, hand-back, new intents).

The WhatsApp AI answers studio **customers** on WhatsApp. It never talks to Meta and
never sends a message. The gateway receives each customer message, asks the AI for a
reply, and decides whether to send it. The AI only **proposes**; the gateway owns
delivery, message history, who owns the chat (staff or AI) and the final veto.

This guide has two halves: what we need **from** you (sections 1 to 4) and what we
**give back** (sections 5 to 9), then the questions to agree on (section 10). Exact
field rules and limits: [api-contract.md](api-contract.md).

## 1. Who does what

| Gateway | AI Orchestrator |
|---|---|
| Meta webhooks, signatures, provider credentials | Guardrails, language, intent |
| Business number → `business_id` | Workflows, numbered menus, YES/NO confirmations |
| Filtering non-text messages (with fixed replies) | Approved business-tool calls through MCP |
| Message ledger, including staff coexistence echoes | Handoff and Need Attention decisions |
| Customer verification (`customer_verified`) | Short-lived workflow state, deduplication |
| Ownership: takeover, pause, staff activity, `state_version` | Reply proposals with metadata |
| Proposal + outbox in one transaction; final veto; send | **Never** sends messages or stores message text |

## 2. What we need from you: one call per customer message

`POST /api/v1/ai/messages`, once for each inbound **text** message, after it is saved in
your message ledger. Images, voice notes and stickers get your own fixed reply and are
never sent to us.

| You send | What it is | Why we need it |
|---|---|---|
| `Authorization: Bearer ...` | The shared service token (at least 32 characters), until D-06 picks a mechanism | Only the gateway may call us |
| `business_id` | The Rezerv business (the studio) the WhatsApp number belongs to | Every answer and tool call is scoped to this studio |
| `channel` | `whatsapp` (later `facebook_messenger`, `instagram_messenger`, `web_chat`) | Wording and limits per channel |
| `conversation_id` | Your opaque id for the chat (never a phone number) | Our short-lived workflow state is kept per conversation |
| `message_id` | WhatsApp's own message id (`wamid...`) | Deduplication: a retry with the same id gets the same answer |
| `received_at` | When the customer sent it, with a time-zone offset | "Tomorrow", opening hours, the staff backup timer |
| `correlation_id` | Your request id, also in `X-Correlation-ID` | We log it on every line, so we can trace one message together |
| `customer.external_id` | Your opaque id for the sender (never a phone number) | Names an unknown sender when we save a lead |
| `customer.customer_verified` + `rezerv_customer_id` | Whether you matched the number to a Rezerv customer, and which one | Only verified customers can book, cancel, see credits or pay |
| `message.text` | The customer's text, 1 to 4,096 characters | The message we answer |
| `recent_messages` | Up to 10 **delivered** messages before this one, oldest first (**since 2026-12-11** out-of-order history is sorted by `sent_at` instead of rejected with 422, so a late message from a phone that was offline no longer blocks the chat): customer, AI and staff, including replies staff send from the WhatsApp Business app (coexistence echoes) | Context ("and on Saturday?"), and whether the AI disclosure was already shown. A vetoed AI reply was never delivered, so it must not appear. Send an empty list only for a genuinely new conversation |
| `policy_context` | Your ownership snapshot at the time of the call: `ai_allowed`, `human_takeover`, `ai_paused`, `pause_until`, `staff_active`, `business_hours_state`, `state_version`, `studio_policy_version` | We stay silent whenever staff own the chat (section 6) |

## 3. What we need from you: rules on your side

1. **Retries keep the same `message_id`.** We deduplicate on
   `(business_id, channel, message_id)`:
   - a completed duplicate gets the identical stored response;
   - a duplicate still being processed gets `no_action` (`duplicate_in_progress`);
   - the same `message_id` in a **different** conversation gets
     `409 message_id_conflict`. That is a gateway bug: do not retry.
2. **One conversation's messages are answered in order**, across replicas. A second
   message arriving while the first is being answered waits up to
   `CONVERSATION_LOCK_TIMEOUT_SECONDS`, then gets `503 conversation_busy` with
   `Retry-After`. Retry it with the same `message_id`.
3. **`state_version` goes up on every ownership change**: takeover, pause, hand-back to
   the AI, staff activity. It must never go down. We drop a pending menu or YES/NO when
   it rises, so an old "YES" can never book after staff stepped in (D-09).
4. **Rate limits start at the gateway.** Limit per phone number and studio before
   calling us (proposal: 5 AI messages a minute, 30 an hour), and per credential and
   source in general, answering `429` with `Retry-After` yourselves. We are only the
   second line of defense: at most `MAX_CONCURRENT_REQUESTS` at once
   (`503 service_busy`), 10 AI messages a minute and 60 an hour per conversation, and a
   daily AI budget per studio.
5. **A tap on a list or button comes back as a normal text message** whose text is the
   option's id (`"1"`, `"2"`), with the tap's own `message_id`. Store it in the history
   as the customer's message (section 5, "Tappable choices").
6. **Staff backup time** (`staff_backup_minutes`, from the AI Agent settings page):
   while the team covers chats, hold each customer message. If no staff reply arrives in
   time, send it to us once, unchanged (same `message_id`, original `received_at`). If
   staff reply first, never send it.
7. **The AI goes quiet after a staff reply** (`staff_quiet_hours`): on every staff
   reply, from the Rezerv Inbox and from the Business app, set `pause_until` to the
   reply time plus that many hours.
8. **Unknown numbers:** for a sender you cannot match, send `customer_verified: false`
   and no `rezerv_customer_id`. The AI may then save them as a lead (section 7). The AI
   never sees the phone number, so Rezerv or the gateway attaches it to the lead by
   `external_id`.
9. **No typing indicator while staff own the chat.** Show "typing…" only when the AI
   may answer. While `human_takeover` is true or the AI is paused, the AI stays silent
   (section 6), and the indicator would keep spinning with no reply until WhatsApp
   drops it. When we do return `no_action`, stop the indicator at once.
10. **Hand-back to the AI** is yours to decide, and raises `state_version` (rule 3).
    Until it happens, the AI stays silent in that chat, so a handoff nobody closes
    (staff forget, or it happens at night) leaves the customer with no AI replies at
    all. We suggest both a staff "Hand back to AI" action and an automatic hand-back
    after a quiet period (question 14).
11. **Back to assistant** (**new on 2026-12-11**). A customer waiting for staff may
    choose to return to the AI before staff reply (section 5, "Back to assistant").
    Keep calling us while staff own the chat, as today. When we return
    `release_human_takeover: true`, clear `human_takeover` and raise `state_version`,
    then send the text, **unless a staff member picked the chat up since** (replied,
    claimed or assigned it): then keep the takeover and drop the reply.

Rules 6 and 7 are from [ai-agent-settings.md](ai-agent-settings.md) section 2.

## 4. What we never do

- Send a message, or talk to Meta.
- Store message text: we keep only the workflow step (for example "waiting for YES"),
  and the stored reply for a retried `message_id`, for 7 days.
- Store a name, email or phone number. Lead answers go straight to Rezerv.
- Answer when staff own the chat. Every such call gets `no_action`.
- Promise exactly-once delivery. Your outbox and final veto make sending safe.

## 5. What we give back: the response

Always `200` with one JSON body, unless the request itself is wrong (section 8).

| We return | What it means | What you do with it |
|---|---|---|
| `response.type` | `text` (a reply to send) or `no_action` (stay silent) | `no_action`: send nothing |
| `response.text` | The complete reply, ready to send. It already has the AI disclosure when needed, and the STAFF line after a handoff or a message the AI did not understand | Send it **unchanged**. Never add or cut text |
| `response.choices` (optional) | The same question as a WhatsApp list or reply buttons (below) | Send as an interactive message; if that fails, send `response.text` |
| `needs_attention`, `requires_human`, `attention_reason` | The chat needs a person, and why: `human_requested`, `complaint`, `refund_request`, `membership_freeze`, `payment_problem`, `medical_question`, `negative_sentiment`, `suspected_prompt_injection`, `unsupported_request`, `tool_failure`, `write_outcome_unknown` (**new on 2026-12-10**: a booking, cancellation, checkout or lead change may have happened; staff check Rezerv before replying), `lead_pending` | Put the chat in the Need Attention queue with the reason, and give it to staff (`human_takeover`). The text still goes to the customer ("our team will reply") |
| `suppression_reason` | Why we stayed silent (section 6) | Log it. Do not retry |
| `state_version` | The version our decision saw | Drop the reply if ownership changed since (your final veto) |
| `intents` | Every intent we found, the one we acted on first (`["book_class", "pricing"]`), `[]` for commands and menus. Full list in [api-contract.md](api-contract.md); **new on 2026-12-03:** `my_bookings` ("which classes did I book?") and `thank_you` (a message that only says thanks) | Analytics and the inbox label. **A list since 2026-11-20** (was `intent`). Accept intents you do not know yet: new ones are added over time |
| `language` | The customer's language (`en`, `th`, `zh`...) | Inbox display, staff replies in the same language |
| `workflow_state` | Where the chat is: `idle`, `awaiting_booking_confirmation`, `awaiting_lead_name`... | Display only; we keep the real state |
| `ai_generated`, `disclosure_required`, `marker_preference` | Whether the AI wrote it, whether it carries the AI disclosure, and the studio's AI marker | Mark AI messages in the inbox |
| `release_human_takeover` (**new on 2026-12-11**) | The customer chose to come back to the AI while waiting for staff | Clear `human_takeover` and raise `state_version`, then send the text. If staff picked the chat up meanwhile, keep it with staff and drop the reply (rule 11) |
| `llm_usage` (optional) | Tokens and estimated cost for this message, or null when no AI call was made | Store next to a credit charge, once per `message_id`. For monitoring, not billing |

### What you do with a `text` reply

```
store the proposal and an outbox job in one transaction
outbox worker: wait the staff-priority window
               re-check ownership and state_version
               changed -> drop it; else send response.text (or choices) as is
needs_attention -> Need Attention queue with attention_reason
```

### Tappable choices

When `response.choices` is set, send it as a WhatsApp **interactive** message instead of
plain text (allowed without a template inside the 24-hour customer-service window):

- `style: "list"`: an interactive list with body `choices.text`, button
  `button_label`, and one section with one row per option (`id`, `title`,
  `description`), up to 10 rows.
- `style: "buttons"`: reply buttons with body `choices.text` and one button per option
  (`id`, `title`), up to 3. YES/NO is two buttons, ids `1` and `2`.
- Use `choices.text`, not `response.text`: it leaves out the numbered options, which the
  list or buttons already show.
- When the customer taps, the webhook carries `interactive.list_reply.id` or
  `interactive.button_reply.id`. Forward it as an ordinary text message whose
  `message.text` is that id (rule 5 in section 3).
- Without `choices`, or if the interactive send fails, send `response.text` as plain
  text: it lists the options as numbers.
- A tap on an old list or button, after the question closed, gets a fixed reply ("that
  list has expired", or after a handoff "our team has your message"), never a guess.
  A Yes on an old booking or cancellation question is checked again and asked anew,
  with new buttons; it never books or cancels by itself.

Limits: [api-contract.md](api-contract.md), "Response (tappable choices)".

### Back to assistant

A handoff after the customer asked for staff, or after a message the AI did not
understand, ends with "Want to keep chatting with the assistant in the meantime? Reply
MENU." and one reply button, "Back to assistant" (id `1`). Send it like any other
buttons. Then, as usual, give the chat to staff and keep calling us for each message:

```
customer: STAFF
AI:       Our team will reply ... Want to keep chatting with the assistant in the
          meantime? Reply MENU.                          [Back to assistant]
you:      human_takeover = true, state_version + 1
customer: taps the button ("1") or types MENU
AI:       You're back with the assistant! ...           release_human_takeover: true
you:      staff picked it up since? -> drop the reply, keep the takeover
          otherwise                 -> human_takeover = false, state_version + 1, send
```

We already stay silent when a staff message came after the handoff, `staff_active` is
true, the AI is paused, or it is the team's hours in the off-hours modes. Complaints,
refunds, medical and payment questions, and failures never offer the way back. Full
rules: [api-contract.md](api-contract.md), "Back to assistant".

## 6. When the AI stays silent

Checked in this order; the first match returns `no_action`:

| Condition | suppression_reason |
|---|---|
| `state_version` lower than the highest already seen | `stale_state_version` |
| `human_takeover` | `human_takeover` |
| `ai_paused`, or `pause_until` in the future | `ai_paused` |
| `ai_allowed == false` | `ai_not_allowed` |
| studio `ai_mode == off` | `ai_mode_off` |
| `ai_mode == off_hours` and studio open (or `business_hours_state == "open"`) | `staff_hours` |
| `ai_mode == off_hours_and_idle`, studio open and `staff_active` | `staff_active` |

Also silent, without raising `needs_attention`: a duplicate still being processed
(`duplicate_in_progress`), a conversation sending too fast (`rate_limited`), and a studio
over its daily AI budget (`llm_budget_exceeded`). The message was handled; do not retry.

## 7. What we give back: new leads

When an unknown number wants to book, buy or join, the AI (if the studio turned it on)
asks: consent (YES/NO, with the studio's privacy link), then the name, then the email
(optional). Each answer goes straight to Rezerv through the MCP server; you see only the
messages. At the end you get a normal handoff: `needs_attention: true`,
`attention_reason: "lead_pending"`, so staff see the new lead in the queue. If the
person says NO, or sends a complaint instead of a name, it is a handoff the same way and
nothing more is saved.

## 8. What we give back: errors

Every error has one shape: `{ "error": { "code": "...", "message": "..." } }`.

| HTTP | code | You do |
|---|---|---|
| 401 | `unauthorized` | Fix the token; do not retry as is |
| 403 | `studio_not_authorized` | The studio has no AI set up; route to staff |
| 409 | `studio_policy_mismatch` | Refresh `studio_policy_version`, then retry. We re-read the policy without our cache before answering 409, so right after a settings change you get no 409 for the new version |
| 409 | `message_id_conflict` | The same `message_id` in another chat: a gateway bug. Do not retry |
| 413 | `request_too_large` | Trim `recent_messages` |
| 422 | `unsupported_input`, `validation_error` | Fix the payload; non-text should never reach us |
| other 4xx | `bad_request` | Fix the request; do not retry as is |
| 503 | `conversation_busy` | Retry after `Retry-After`, same `message_id` |
| 503 | `not_ready`, `service_busy` | Retry with backoff |
| 503 | `authentication_not_configured` | Our service is misconfigured; alert |
| 500 | `internal_error` | Retry with the same `message_id` |

If the AI model or the MCP server fails, we do **not** return an error: you get `200`
with a handoff and `attention_reason: "tool_failure"`, so the customer is never left
without an answer. When the failure came after a booking, cancellation, checkout or lead
change was sent to Rezerv, the reason is `write_outcome_unknown` instead: show staff that
the change may have happened, so they check Rezerv before replying. Treat an
`attention_reason` you do not know yet like `tool_failure`.

## 9. Customer commands

Customers can always type **STAFF** to be handed to the team, or **MENU** for a numbered
list of what the AI can do. Numbered replies and YES/NO are accepted only while a menu
or confirmation is open (menus 15 minutes, workflow choices 10 minutes).

## 10. Questions

| # | Question | Answer |
|---|---|---|
| 1 | Gateway-to-AI sign-in: is the shared bearer token OK for now, or mTLS, JWT or service mesh (D-06)? | |
| 2 | How do you decide `customer_verified` and find the `rezerv_customer_id`? Can it change mid-chat (D-07)? | |
| 3 | Can you send the last 10 **delivered** messages, including Business-app staff replies? What does "delivered" mean, and how do you show non-text messages (D-08)? | |
| 4 | Our planned member reminders are WhatsApp templates. Will a delivered reminder appear in `recent_messages`, and with which role, so the AI understands a reply like "yes, book me"? | |
| 5 | Which events raise `state_version`, including hand-back? What do `staff_active` and `business_hours_state` mean exactly (D-09)? | |
| 6 | How long is the staff-priority wait, and does the outbox re-check ownership before every send (D-15)? | |
| 7 | Staff backup and quiet time (section 3, rules 6 and 7): can you run the hold timer and set `pause_until` after each staff reply? Timed pause, or a per-chat switch? | |
| 8 | Will you send `response.choices` as lists and buttons, and return a tap as the option id? | |
| 9 | Are the `llm_usage` field names OK for you to store? | |
| 10 | Rate limits per phone number and studio at the gateway: OK with 5 a minute and 30 an hour? | |
| 11 | For a lead, who attaches the phone number to the lead, Rezerv or the gateway, by `external_id`? | |
| 12 | Deleting a chat's AI state on request: is an operator command inside our container enough, or do you need to trigger it (D-17)? | |
| 13 | When can we test end to end on staging with a test WhatsApp number? | |
| 14 | How does a chat go back to the AI after a handoff: a staff action, automatically after a quiet period (how long, and per studio?), or both (section 3, rule 10)? | |
| 15 | Back to assistant (rule 11): can you clear `human_takeover` on `release_human_takeover`, and veto it when a staff member claimed or is typing in the chat? Should a studio be able to turn the offer off? | |

D-06 to D-17 are in [decisions-and-open-questions.md](decisions-and-open-questions.md).
