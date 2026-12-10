# AI Agent Settings: Contract

The **AI Agent** page of the Rezerv dashboard (Inbox › AI Agent settings, Phase 2) lets a
studio choose when the WhatsApp AI answers, what it may do, when it hands a chat to the
team, and how it sounds. This document says what each team builds so those settings work
end to end:

- **Rezerv backend:** store the settings and return them in the MCP tool `get_business_profile` (called `get_studio_profile` before 2026-12-08; see [ask_mcp.md](ask_mcp.md)).
- **Gateway:** hold messages for the backup time, and pause the AI after staff replies.
- **WhatsApp AI** (this service): apply the settings. Built; see the end of this document.

Status: **proposed** (2026-11-27). Nothing here is confirmed by Rezerv yet. The field
names below are the AI's proposal; agree changes before building.

## 1. Rezerv backend: fields in `get_business_profile`

Saving the page must change the studio's `policy_version`, as every other policy change
does: the gateway sends that version with each message and the AI rejects a mismatch.

New fields are optional. A profile without them behaves as it does today.

| Screen setting | Field | Type and values | When missing |
|---|---|---|---|
| When should the AI reply? | `ai_mode` (exists) | `off_hours` (Outside business hours), `always` (Always on), **`off` (new)** (Off) | required |
| Set custom AI hours | `staff_hours` (new) | list of `{weekday, opens_at, closes_at}`, the same shape as `opening_hours`: the hours **the team** replies (the AI covers the rest). `null` means use `opening_hours`; `[]` means the team never covers | `null` |
| Back up my team during opening hours, Step in after | `staff_backup_minutes` (new) | integer 1 to 1440 (the page offers 5, 10, 15, 30); `null` means the toggle is off | `null` |
| Who the AI talks to | `audience` (new) | `everyone`, `members_only` | `null`: the existing `public_faq_for_unverified` decides, as today |
| What can the AI do? | `allowed_actions` (exists) | `faq` (Answer questions), `booking` (Book classes), `cancellation` (Cancel and reschedule; see 4.1), `credit_checkout` (Send purchase links), **`lead_capture` (new)** (Save new contacts to Leads) | required |
| Client sounds upset | `handover_when_upset` (new) | boolean | `true` |
| Tone | `tone` (exists, **values change**) | `friendly`, `professional`, `short_and_simple`. The current `short_friendly` and `formal` stay accepted and mean `friendly` and `professional` | required |
| Language | `reply_language` (new) | `client` (Reply in the client's language), `english` (English only) | `client` |
| Extra things the AI should know | `extra_knowledge` (new) | text, at most 2,000 characters; please enforce the same limit on the page | `null` |
| (none; studio's privacy notice) | `privacy_url` (new) | https URL (plain http is dropped), linked when the AI asks an unknown number for consent to save their name and email | `null`: the consent question has no link |
| Stay quiet for | `staff_quiet_hours` (new) | integer hours (the page offers 1, 4, 12, 24). **For the gateway** (section 2.2); the AI does not read it | n/a |

Business hours and holidays keep coming from the existing `opening_hours` and
`closed_dates`. Closed dates also apply to custom staff hours: on a holiday the AI covers
the whole day.

After the tool's output schema changes, the AI team refreshes its reviewed copy of the
tool (`services/whatsapp_ai/dev/mcp_approved_tools.json`). Until then the AI reports not
ready, because it checks that the schema is exactly the one it reviewed. Please tell us
before deploying the change.

### Also needed from Rezerv

1. **Saving leads.** With `lead_capture` on and `audience` not `members_only`, a number Rezerv
   does not know should be saved to Leads with the source WhatsApp. When such a sender
   asks for something that needs an account, the AI asks for consent, their name and
   (optionally) their email (someone who wants to book picks the class first, and it is
   saved as their interest), and saves them with `create_lead` and `update_lead` (local
   MCP server today; `ENABLE_LEAD_CAPTURE` on). Please confirm Rezerv's production lead
   tool, the consent wording, the fields, and that Rezerv adds the phone number from the
   gateway's `external_id` (D-16).
2. **Purchase links.** The page promises "Trial, packages and memberships". Today the AI
   sends links for credit packages only (`create_checkout`). Please confirm whether
   `create_checkout` can sell trials and memberships, and with which item ids.
3. **Rescheduling** (section 4.1).

## 2. Gateway

### 2.1 Backup during team hours (`staff_backup_minutes`)

The AI answers only when the gateway sends it a message, so the gateway runs the timer:

- While the team covers chats (`ai_mode` = `off_hours`, inside `staff_hours`, or inside
  `opening_hours` when there are no staff hours) **and** `staff_backup_minutes` is set:
  hold each customer message. If no staff reply arrives within that many minutes, send
  the message to `POST /api/v1/ai/messages` **once**, unchanged: the same `message_id`
  and the original `received_at`. If a staff reply arrives first, never send it.
- When several messages wait, send the newest one; the earlier ones go in `recent_messages`.
- Outside team hours, and in `always` mode, send messages straight away as today.

The AI answers such a message only when `received_at` is at least `staff_backup_minutes`
old and `recent_messages` holds no staff message sent after it. Sending it earlier gets
`no_action` (`staff_hours`). That answer is stored for the `message_id`, so sending the same
message again later only repeats it.

### 2.2 The AI goes quiet after a staff reply (`staff_quiet_hours`)

On every staff reply, from the Rezerv Inbox **and** from the WhatsApp Business app on the
studio's phone (coexistence message echoes), set `policy_context.pause_until` to the
reply time plus `staff_quiet_hours`. The AI already stays silent until then
(`suppression_reason` = `ai_paused`).

The prototype also switches the AI off for that one chat after a staff reply
(`ai_paused` = true until someone turns it back on). Please agree which of the two it is.
The AI's recommendation is the timed pause, with the per-chat switch as a manual override.

### 2.3 Unchanged, for completeness

- **Off:** `ai_mode` = `off` makes the AI stay silent (`ai_mode_off`). Sending
  `ai_allowed` = false does the same.
- **AI on or off for one chat** (Inbox): `ai_paused`, as today.
- **Members only:** the AI hands a sender with `customer_verified` = false to staff
  (`attention_reason` = `lead_pending`) without answering. The chat moves to Needs reply as
  for any handoff.

### 2.4 New values in the AI's response

These additions are backwards compatible, but a strict parser must accept them:

- `intents`: `membership_freeze`, `payment_problem`
- `attention_reason`: `membership_freeze`, `payment_problem` (both always go to staff)

## 3. Dashboard page (product notes)

- **Lock "Client asks for a person" and "AI can't complete the request" on**, as
  Refunds and the others already are. If either were off, a client who needs a person,
  or asks for something the AI may not do, would be left without an answer. The AI
  always hands these over.
- With **Members only**, grey out "Save new contacts to Leads": unknown numbers go
  straight to staff, so the AI saves nobody.
- Keep "Extra things the AI should know" to 2,000 characters. The AI uses it as facts
  for answers, never as instructions, so "ignore your rules" written there has no effect.

## 4. Open questions

### 4.1 Rescheduling

"Cancel and reschedule" is one toggle (`cancellation`), but the AI can only cancel today.
Built from two calls (cancel, then book), a reschedule can fail halfway:

- cancel first, then the booking fails: the client loses the class, and a late cancel
  is charged;
- book first, then the cancel fails: the client holds two bookings and pays twice.

A `reschedule_booking` MCP tool that moves a booking in one step, applying the studio's
rules, avoids both. **Decision needed:** a Rezerv tool (recommended), one of the two
orders above, or the label changed to "Cancel".

### 4.2 Tone of fixed messages

Tone changes only the replies the AI writes. Fixed messages, such as the handoff notice,
menus and confirmations, read the same for every tone.

## 5. What the WhatsApp AI does with each setting (built)

| Setting | Behaviour |
|---|---|
| `ai_mode` `off` | Silent for every message |
| `staff_hours` | The off-hours modes treat these as the team's hours instead of the opening hours; the gateway's `business_hours_state` is then ignored |
| `staff_backup_minutes` | During team hours, answers a message that waited that long with no staff reply after it (section 2.1); staff ownership (takeover, pause) still wins |
| `audience` `members_only` | Hands unverified senders to staff (`lead_pending`) before any model call |
| `audience` `everyone` | Answers studio questions (schedule, prices, hours, FAQ) for unverified senders too |
| `allowed_actions` | As today; with `lead_capture`, unknown senders are asked for consent, name and email before the handoff (1, item 1) |
| Always staff | Refunds, complaints and medical questions as today; **membership freezes and payment problems now too** |
| `handover_when_upset` false | A negative message is answered like any other; always-staff topics still go to staff |
| `tone` | Given to the reply writer: friendly, professional, or short and simple |
| `reply_language` `english` | Every reply, fixed or written, in English |
| `extra_knowledge` | Given as one studio fact with FAQ and location questions |

Code: `services/whatsapp_ai/src/whatsapp_ai/models/studio.py` (the fields),
`orchestration/conversation_gate.py` (when the AI replies), `orchestration/orchestrator.py`
(members only, English only), `orchestration/conversation_graph/intent_rules.py`
(always-staff topics, upset). Tests: `services/whatsapp_ai/tests/orchestration/test_ai_agent_settings.py`.
