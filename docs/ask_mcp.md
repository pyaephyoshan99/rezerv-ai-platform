# What the WhatsApp AI Needs from the Rezerv MCP Server

For: the Rezerv MCP developer. From: the WhatsApp AI team. Date: 2026-11-27, updated
2026-12-01 (new leads), 2026-12-03 (customer bookings).

The WhatsApp AI answers studio **customers** on WhatsApp: it answers questions and books,
cancels and sells packages for them. It reads and changes Rezerv data only through the
Rezerv MCP server. It has no database access.

Today's UAT server (47 tools, list of 2026-11-17) is built for studio **owners and
staff**: a signed-in person, read-only tools, and every call needs a `question`. The
WhatsApp AI is different in three ways:

1. **No one is signed in.** It is a backend service acting for a studio and one of that
   studio's customers.
2. **It must write**: book, cancel and create payment links, always after the customer
   confirms.
3. **Its answers go to customers**, so a tool must never return other customers' data.

This page lists what we need, tool by tool, and the questions to agree on. Please answer
in the table at the end (section 7). Related: [ai-agent-settings.md](ai-agent-settings.md)
(the studio settings the profile tool returns) and the open decisions D-01 to D-04 in
[decisions-and-open-questions.md](decisions-and-open-questions.md).

## 1. Access and sign-in (blocks everything)

- **A service credential for the WhatsApp AI**, not a staff login: one secret or token
  for the service, sent as `Authorization: Bearer ...`, rotatable.
- **Studio scoping:** every call names the studio (`business_id`) and the server checks
  that the credential may act for it. A wrong or unknown studio must fail, never return
  another studio's data.
- **Customer scoping:** customer calls also name `customer_id` (the gateway has verified
  the customer). The server checks that the customer belongs to that studio, and that a
  booking or checkout belongs to that customer. The lead tools are the exception: an
  unknown number has no customer id, so they name the sender by the gateway's opaque
  `external_id` (never a phone number).
- **The `question` argument:** the UAT tools require it. Is it required for a service
  caller? If so, we will send a short neutral sentence ("customer asks for tomorrow's
  yoga classes"), never the customer's own words.

## 2. Tool by tool

"Today" is the closest UAT tool. Our side already works against a local mock server with
the shapes in the "We call" column, so tools with these names and shapes are the easiest
for us. We can adapt to other names if you prefer: say which.

| We call | What it must do | Closest UAT tool today | What we need |
|---|---|---|---|
| `get_studio_profile` | Studio name, timezone, opening hours, holidays, locations, FAQ, `policy_version`, and the AI Agent settings | `get_studio_info` (no AI settings, no version, no output schema) | **New tool**, fields in [ai-agent-settings.md](ai-agent-settings.md) section 1 |
| `list_schedule` | Upcoming classes for customers, filtered by date, class name and location, with an id we can book | `list_schedule` | Confirm the filters, and that each session's id is the one booking takes. Customer-safe fields only |
| `check_availability` | Spots left and whether one session can still be booked | `get_class_session` (also returns the **attendee roster**) | A capacity-only answer (spots left, bookable or not) **without the roster** |
| `check_booking_eligibility` | Can this customer book this session: credits or membership, booking window, already booked | none | **New tool**: yes or no, the reason, and the credits needed and available |
| `create_booking` | Book after the customer says YES | none | **New write tool** (rules in section 3) |
| `list_customer_bookings` | **All** the customer's upcoming bookings, each marked cancellable or not: answers "which classes did I book?" and starts a cancellation | `list_class_bookings` (by customer) | Confirm it returns every upcoming booking of that customer only, with `is_cancellable` and the cancellation terms (late-cancel fee or credit lost) on each |
| `cancel_booking` | Cancel after the customer says YES | none | **New write tool**; return whether a fee applied or a credit was kept |
| `get_credit_balance` | Credits the customer can use to book | `list_customer_packages`, `list_membership_credit_periods` | One number "credits available to book", or tell us how to compute it from the two |
| `list_memberships` (ours lists prices) | Memberships the studio sells, with prices | `list_pricing_catalog` (your `list_memberships` lists customers' memberships) | Confirm `list_pricing_catalog` gives sellable memberships with prices and currency |
| `get_pricing` | Drop-in and class prices | `list_pricing_catalog` | Confirm, or say where drop-in prices live |
| `list_credit_packages` | Packages a customer can buy online, with prices | `list_pricing_catalog` | Mark which items are sold online, and the item id checkout needs |
| `create_checkout` | A payment link for one package, trial or membership | none | **New write tool**: returns the link and its expiry. Which item types can it sell? |
| `get_checkout_status` | Whether that link was paid, and the credits granted | none | **New tool** |

Also needed for the AI Agent settings page:

| Need | Why | Proposal |
|---|---|---|
| Save a new WhatsApp contact to Leads | "Save new contacts to Leads (source WhatsApp)" | Two write tools, as our local mock server has them (below) |
| Reschedule a booking | "Cancel and reschedule" | `reschedule_booking` moving a booking to another session in one step. Two calls (cancel, then book) can leave the customer without a class, or double-booked |

### New leads: what we call today

An unknown number that wants to book or buy is asked for consent, then their name, then
their email (optional). Each answer goes straight to Rezerv; the AI stores none of it.
Our local mock server has these two tools, and the AI already calls them:

| Tool | Arguments | Returns |
|---|---|---|
| `create_lead` | `business_id`, `external_id`, `customer_verified` (always false), `consent_at` (ISO date-time with offset, when the person said YES), `interest` (optional, up to 100 characters, for example `book_class: Morning Yoga · Tue 1 Dec 09:00`) | `lead_id`, `status` |
| `update_lead` | `business_id`, `external_id`, `name` (optional, up to 100), `email` (optional, up to 254) | `lead_id`, `status` |

- `create_lead` should be an **upsert by (`business_id`, `external_id`)**: a retry or a
  second conversation returns the same lead instead of a new one. That makes it safe
  without an `idempotency_key`.
- `update_lead` sends only the fields it has, and fails with a typed error when the lead
  does not exist.
- Lead source: WhatsApp (from the channel), set by Rezerv.
- The studio's privacy notice link comes from the studio profile (`privacy_url`, see
  [ai-agent-settings.md](ai-agent-settings.md)); the AI shows it under the consent
  question.
- **Still open on our side:** Rezerv may prefer creating a customer profile (status
  lead) and booking a trial for it instead. If so, these two tools change; we will
  confirm before you build them.

## 3. Rules for the write tools

`create_booking`, `cancel_booking`, `create_checkout` (and later `reschedule_booking`; the
lead tools above follow the same rules, except that `create_lead` is made safe by the
upsert instead of a key):

- **Idempotency:** each call carries an `idempotency_key`. The same key with the same input
  returns the first result, and does nothing again. The same key with different input
  fails. Please tell us how long keys are remembered.
- **Confirmed results only:** return the final state (`confirmed`, `cancelled`,
  link `pending`). Never return success for something that did not happen.
- **Checked on your side:** capacity, eligibility, credits, the booking window and
  ownership are checked again at write time. Our earlier checks are only for the message.
- **Typed errors** we can turn into a clear reply, for example `class_full`,
  `not_eligible`, `insufficient_credits`, `already_booked`, `outside_booking_window`,
  `not_cancellable`, `not_found`. Please send the full list.
- **Annotations:** set `readOnlyHint` = false on writes and true on reads. We refuse to
  start if a tool we only read is marked as a write.

## 4. Contracts and changes

- **Publish an `outputSchema` for every tool we use.** We check that each tool's input and
  output schemas are exactly the ones we reviewed, and report "not ready" when they change,
  so a silent change can never make the AI act on data it misreads.
- **Tell us before changing a schema**, or bump a toolset version we can pin
  (`MCP_REQUIRED_TOOLSET_VERSION`).
- **Times:** ISO 8601 with offset, or a stated studio timezone. **Money:** amount plus a
  three-letter currency code.

## 5. Customer data safety

These tools answer customers, not staff:

- Never return other customers' names, contacts or rosters (for example, the attendee
  roster in `get_class_session`).
- Return only what that customer may see about their own account.
- If the existing tools cannot be limited this way, separate customer-facing tools (or a
  customer scope on the credential) are fine.

## 6. Test environment

- The new tools on **UAT first**, including the writes.
- A test studio with test customers that have credits, a membership and upcoming
  bookings, so we can test booking, cancelling and checkout end to end.
- A test payment flow for checkout links (a sandbox payment, or a way to mark a link paid).

Suggested order: **(1)** sign-in and scoping, `get_studio_profile`, and the read tools;
**(2)** booking and cancelling; **(3)** checkout, leads and reschedule.

## 7. Questions

| # | Question | Answer |
|---|---|---|
| 1 | How does a backend service sign in, and how is it scoped to one studio (section 1)? | |
| 2 | Is `question` required for service calls? | |
| 3 | Will you add `get_studio_profile` with the AI Agent settings, or should we combine `get_studio_info` with a separate settings tool? | |
| 4 | Can `list_schedule`, `list_class_bookings` and `list_pricing_catalog` be used as they are for customers (fields, filters, ids)? | |
| 5 | Can we get session availability without the attendee roster? | |
| 6 | Will you add `check_booking_eligibility`, `create_booking` and `cancel_booking`? Timeline? | |
| 7 | How should "credits available to book" be worked out? | |
| 8 | Will you add `create_checkout` and `get_checkout_status`? Which item types (package, trial, membership)? | |
| 9 | Leads: can you add `create_lead` (upsert by `external_id`) and `update_lead` as in section 2, or will leads be customer profiles with status lead? | |
| 10 | Will you add `reschedule_booking` (one step)? | |
| 11 | Idempotency key lifetime, and the full list of error codes for the writes? | |
| 12 | Will every tool publish an `outputSchema`, and how will schema changes be announced or versioned? | |
| 13 | When can we have a UAT test studio with test customers and a test payment flow? | |
