# What the WhatsApp AI Needs from the Rezerv MCP Server

For: the Rezerv MCP developer. From: the WhatsApp AI team. Date: 2026-11-27, updated
2026-12-01 (new leads), 2026-12-03 (customer bookings), 2026-12-08 (two phases; tool
names use "business").

The WhatsApp AI answers a business's **customers** on WhatsApp: it answers questions and
books, cancels and sells packages for them. It reads and changes Rezerv data only through
the Rezerv MCP server. It has no database access.

Today's UAT server (47 tools, list of 2026-11-17) is built for business **owners and
staff**: a signed-in person, read-only tools, and every call needs a `question`. The
WhatsApp AI is different in three ways:

1. **No one is signed in.** It is a backend service acting for a business and one of that
   business's customers.
2. **It must write**: book, cancel and create payment links, always after the customer
   confirms.
3. **Its answers go to customers**, so a tool must never return other customers' data.

This page has two phases:

- **Phase 1: the existing monolithic backend.** What we need from today's MCP server to
  go live. Sections 1 to 7.
- **Phase 2: the new Customer and Staff services**, where one staff user can work for
  many businesses (1 staff : N businesses). What changes for us, and what should stay the
  same. Section 8.

Please answer in the tables of questions (sections 7 and 8.4). Related:
[ai-agent-settings.md](ai-agent-settings.md) (the business settings the profile tool
returns) and the open decisions D-01 to D-04 in
[decisions-and-open-questions.md](decisions-and-open-questions.md).

## Customer tools and business workspace tools

The WhatsApp AI uses **customer tools** only: tools that act for one customer of one
business. It never needs the **business workspace tools** that owners and staff use
(rosters, reports, other customers' records, settings changes).

We propose the MCP server keeps the two apart:

- **Customer toolset:** the tools in section 2. Scoped by `business_id` and, where
  personal, `customer_id`. Never returns other customers' data.
- **Business workspace toolset:** today's staff tools. Scoped by the signed-in staff
  user and the business they are working in.
- **The WhatsApp AI's credential can list and call only the customer toolset.** A tool it
  cannot see is a tool it can never misuse.

In Phase 1 this can be a separate tool list (or a customer scope on the credential) on
the same server. In Phase 2 it matches the split naturally: the customer toolset is
served by the Customer service, the workspace toolset by the Staff service. Question 14
asks which way you will go.

---

# Phase 1: the existing monolithic backend

## 1. Access and sign-in (blocks everything)

- **A service credential for the WhatsApp AI**, not a staff login: one secret or token
  for the service, sent as `Authorization: Bearer ...`, rotatable.
- **Business scoping:** every call names the business (`business_id`) and the server
  checks that the credential may act for it. A wrong or unknown business must fail,
  never return another business's data.
- **Customer scoping:** customer calls also name `customer_id` (the gateway has verified
  the customer). The server checks that the customer belongs to that business, and that
  a booking or checkout belongs to that customer. The lead tools are the exception: an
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
| `get_business_profile` | Business name, timezone, opening hours, holidays, locations, FAQ, `policy_version`, and the AI Agent settings | `get_studio_info` (no AI settings, no version, no output schema) | **New tool**, fields in [ai-agent-settings.md](ai-agent-settings.md) section 1 |
| `list_schedule` | Upcoming classes for customers, filtered by date, class name and location, with an id we can book | `list_schedule` | Confirm the filters, and that each session's id is the one booking takes. Customer-safe fields only |
| `check_availability` | Spots left and whether one session can still be booked | `get_class_session` (also returns the **attendee roster**) | A capacity-only answer (spots left, bookable or not) **without the roster** |
| `check_booking_eligibility` | Can this customer book this session: credits or membership, booking window, already booked | none | **New tool**: yes or no, the reason, and the credits needed and available |
| `create_booking` | Book after the customer says YES | none | **New write tool** (rules in section 3) |
| `list_customer_bookings` | **All** the customer's upcoming bookings, each marked cancellable or not: answers "which classes did I book?" and starts a cancellation | `list_class_bookings` (by customer) | Confirm it returns every upcoming booking of that customer only, with `is_cancellable` and the cancellation terms (late-cancel fee or credit lost) on each |
| `cancel_booking` | Cancel after the customer says YES | none | **New write tool**; return whether a fee applied or a credit was kept |
| `get_credit_balance` | Credits the customer can use to book | `list_customer_packages`, `list_membership_credit_periods` | One number "credits available to book", or tell us how to compute it from the two |
| `list_memberships` (ours lists prices) | Memberships the business sells, with prices | `list_pricing_catalog` (your `list_memberships` lists customers' memberships) | Confirm `list_pricing_catalog` gives sellable memberships with prices and currency |
| `get_pricing` | Drop-in and class prices | `list_pricing_catalog` | Confirm, or say where drop-in prices live |
| `list_credit_packages` | Packages a customer can buy online, with prices | `list_pricing_catalog` | Mark which items are sold online, and the item id checkout needs |
| `create_checkout` | A payment link for one package, trial or membership | none | **New write tool**: returns the link and its expiry. Which item types can it sell? |
| `get_checkout_status` | Whether that link was paid, and the credits granted | none | **New tool** |

`get_business_profile` was called `get_studio_profile` in earlier versions of this page.
Our code and local mock server still use the old name; we rename on our side once you
confirm the name.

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
- The business's privacy notice link comes from the business profile (`privacy_url`, see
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
- **Times:** ISO 8601 with offset, or a stated business timezone. **Money:** amount plus a
  three-letter currency code.

## 5. Customer data safety

These tools answer customers, not staff:

- Never return other customers' names, contacts or rosters (for example, the attendee
  roster in `get_class_session`).
- Return only what that customer may see about their own account.
- If the existing tools cannot be limited this way, a separate customer toolset (see
  "Customer tools and business workspace tools" above) or a customer scope on the
  credential is fine.

## 6. Test environment

- The new tools on **UAT first**, including the writes.
- A test business with test customers that have credits, a membership and upcoming
  bookings, so we can test booking, cancelling and checkout end to end.
- A test payment flow for checkout links (a sandbox payment, or a way to mark a link paid).

Suggested order: **(1)** sign-in and scoping, `get_business_profile`, and the read tools;
**(2)** booking and cancelling; **(3)** checkout, leads and reschedule.

## 7. Phase 1 questions

| # | Question | Answer |
|---|---|---|
| 1 | How does a backend service sign in, and how is it scoped to one business (section 1)? | |
| 2 | Is `question` required for service calls? | |
| 3 | Will you add `get_business_profile` with the AI Agent settings, or should we combine `get_studio_info` with a separate settings tool? | |
| 4 | Can `list_schedule`, `list_class_bookings` and `list_pricing_catalog` be used as they are for customers (fields, filters, ids)? | |
| 5 | Can we get session availability without the attendee roster? | |
| 6 | Will you add `check_booking_eligibility`, `create_booking` and `cancel_booking`? Timeline? | |
| 7 | How should "credits available to book" be worked out? | |
| 8 | Will you add `create_checkout` and `get_checkout_status`? Which item types (package, trial, membership)? | |
| 9 | Leads: can you add `create_lead` (upsert by `external_id`) and `update_lead` as in section 2, or will leads be customer profiles with status lead? | |
| 10 | Will you add `reschedule_booking` (one step)? | |
| 11 | Idempotency key lifetime, and the full list of error codes for the writes? | |
| 12 | Will every tool publish an `outputSchema`, and how will schema changes be announced or versioned? | |
| 13 | When can we have a UAT test business with test customers and a test payment flow? | |
| 14 | Will the customer tools be a separate toolset from the business workspace tools, or a customer scope on the credential? | |

---

# Phase 2: the new Customer and Staff services (1 staff : N businesses)

## 8. What changes, and what should not

### 8.1 What we expect

- The **Customer service** owns customers, bookings, credits, packages and checkouts. The
  customer toolset (section 2) is served from it.
- The **Staff service** owns staff users and the business workspace. One staff user can
  belong to many businesses, so a staff login alone never says which business a call is
  for.
- The WhatsApp AI still acts as a **service**, not as a staff user. It does not need a
  staff identity in either phase.

### 8.2 What should stay the same for the WhatsApp AI

- **Every call names `business_id`**, already the Phase 1 rule. Because staff work across
  businesses in Phase 2, the business must always be explicit, never taken from a login.
- **The same tool names, arguments and output schemas.** If Phase 2 only moves where a
  tool is served, the AI needs no change. If a schema changes, bump the toolset version
  (section 4), and we update and re-review before switching.
- **Customer data safety** (section 5) and the **write rules** (section 3) apply to the
  Customer service unchanged.

### 8.3 What may change on our side

- **The MCP address:** one server for both services, or one per service. We can call
  more than one server if needed, but one MCP endpoint for the customer toolset is
  simplest.
- **The business profile:** opening hours, FAQ and the AI Agent settings are business
  data, not customer data. If they move to the Staff service, `get_business_profile`
  must still be callable with the AI's service credential (read-only, one business).
- **Handing a chat to staff:** the AI never calls staff tools. It returns
  `needs_attention` to the gateway, and the gateway puts the chat in that business's
  inbox. With 1 staff : N businesses, a staff user sees the chat under the right
  business; that is the gateway's and the Staff service's routing, not an MCP tool.

### 8.4 Phase 2 questions

| # | Question | Answer |
|---|---|---|
| 15 | Will the customer toolset be served by the Customer service, and through one MCP endpoint or one per service? | |
| 16 | Which service owns `get_business_profile` (hours, FAQ, AI Agent settings), and can the AI's service credential read it? | |
| 17 | Will Phase 2 keep the Phase 1 tool names and schemas, or should we plan for a new toolset version? | |
| 18 | Does the service credential change in Phase 2 (new issuer, new scopes per service)? | |
| 19 | When a staff user belongs to several businesses, how is a handed-off WhatsApp chat shown to them (per business inbox)? Is anything needed from the AI beyond `business_id` and `attention_reason`? | |
| 20 | Rough timeline for Phase 2, so we know how long Phase 1 tools need to last? | |
