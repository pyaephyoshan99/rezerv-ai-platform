# Architecture Diagrams

The WhatsApp AI (`services/whatsapp_ai`) as currently built (2026-11-29). The diagrams
are Mermaid: they render on GitHub, in VS Code with a Mermaid preview extension, or at
https://mermaid.live.

Color key: **green** = built and connected · **yellow** = development-only stand-in ·
**red** = waiting for Rezerv (see [decisions-and-open-questions.md](decisions-and-open-questions.md)).

---

## 1. System context: where the service sits

```mermaid
flowchart LR
    customer(["Customer<br/>WhatsApp"])
    meta["Meta WhatsApp<br/>Cloud API"]
    gateway["Rezerv messaging gateway (.NET)<br/>history · ownership · outbox · send<br/>lists and buttons · backup timer"]
    orchestrator["WhatsApp AI<br/>(this service, FastAPI)"]
    postgres[("PostgreSQL<br/>claims · leases · workflow state<br/>translations · LLM usage counters")]
    llm["LLM<br/>Claude (Anthropic API)"]
    studio["Studio profile + AI Agent settings<br/>hours · AI mode · audience · tone · FAQ<br/>(set on the Rezerv dashboard)"]
    mcp["Rezerv MCP server<br/>studio profile · classes · credits · bookings · checkout"]
    booking[("Rezerv booking API<br/>and database")]

    customer <--> meta <--> gateway
    gateway -- "POST /api/v1/ai/messages<br/>text + last 10 messages + ownership" --> orchestrator
    orchestrator -- "proposed reply (+ tappable choices) or no_action" --> gateway
    orchestrator <--> postgres
    orchestrator -- "classify + grounded reply" --> llm
    orchestrator -- "approved tools (local development server)" --> mcp
    mcp --> studio
    mcp --> booking

    classDef done fill:#d4edda,stroke:#2e7d32,color:#1b3d1f
    classDef dev fill:#fff3cd,stroke:#b8860b,color:#5c4400
    classDef blocked fill:#f8d7da,stroke:#c62828,color:#5c1a1a
    classDef external fill:#e8eaf6,stroke:#3949ab,color:#1a237e
    class orchestrator,postgres,llm done
    class mcp dev
    class studio blocked
    class customer,meta,gateway,booking external
```

---

## 2. Inside the service: layers and modules

```mermaid
flowchart TB
    subgraph API["services/whatsapp_ai/src/whatsapp_ai/api: HTTP layer"]
        direction LR
        ctx["RequestContextMiddleware<br/>correlation ID · request log · last-resort 500"]
        conc["ConcurrencyLimitMiddleware<br/>503 service_busy"]
        auth["GatewayAuthenticationMiddleware<br/>bearer token, before body is read"]
        size["BodySizeLimitMiddleware<br/>413"]
        routes["routes.py<br/>/health · /ready · /api/v1/ai/messages"]
        ctx --> conc --> auth --> size --> routes
    end

    subgraph ORCH["services/whatsapp_ai/src/whatsapp_ai/orchestration: decisions"]
        orchestrator["orchestrator.py<br/>13-step pipeline"]
        gate["conversation_gate.py<br/>when to stay silent: ownership · AI mode<br/>staff hours · backup after N minutes"]
        router["conversation_graph/ (LangGraph)<br/>commands → guardrails → pending → classify → step"]
        menu["conversation_graph/<br/>main_menu.py · text_commands.py · intent_rules.py"]
        answers["information/<br/>answers.py · facts.py"]
        workflows["workflows/<br/>booking · cancellation · credits · payments · leads"]
        builder["response_builder.py<br/>disclosure · STAFF line · handoff text<br/>tappable choices"]
        hours["business_hours.py"]
        search["class_search.py<br/>find requested classes"]
        limits["llm_limits.py<br/>rate limits · studio budget"]
    end

    subgraph SAFE["Language, localization, guardrails, LLM"]
        language["services/whatsapp_ai/src/whatsapp_ai/language<br/>normalization · script detection · dates"]
        copy["services/whatsapp_ai/src/whatsapp_ai/localization<br/>customer_copy.yaml · machine translation · saved translations"]
        guards["services/whatsapp_ai/src/whatsapp_ai/guardrails<br/>injection_guard · grounding"]
        llm["services/whatsapp_ai/src/whatsapp_ai/llm<br/>client · classifier · reply_generator · versioned prompts"]
    end

    subgraph INT["services/whatsapp_ai/src/whatsapp_ai/integrations: outside systems"]
        tools["business_tools.py<br/>BusinessTools protocol"]
        mcpclient["mcp_client.py<br/>sessions · auth · catalog check"]
        studiocfg["studio_config.py<br/>provider protocol + 60 s cache"]
        mcptools["mcp_business_tools.py<br/>approved tools · business_id · result checks"]
        mcpstudio["mcp_studio_config.py<br/>get_studio_profile"]
    end

    subgraph STORE["services/whatsapp_ai/src/whatsapp_ai/storage: state"]
        storeif["conversation_store.py<br/>interface"]
        sqlstore["sql_store.py + sql_statements.py"]
        pg["postgres_store.py"]
        lite["sqlite_store.py (local only)"]
        cleanup["cleanup.py<br/>expired-row deletion"]
    end

    models["services/whatsapp_ai/src/whatsapp_ai/models<br/>requests · responses · domain · business · studio · decisions"]
    wiring["main.py + dependencies.py<br/>app factory and wiring"]

    routes --> orchestrator
    orchestrator --> gate & router & builder & limits
    limits --> storeif
    gate --> hours
    router --> menu & answers & workflows & language & guards & llm
    answers --> llm
    workflows --> tools & search
    answers --> search
    search --> tools
    builder --> copy
    tools --> mcptools --> mcpclient
    orchestrator --> studiocfg
    studiocfg --> mcpstudio --> mcpclient
    orchestrator --> storeif
    storeif --> sqlstore --> pg & lite
    cleanup --> storeif
    wiring --> API & ORCH & INT & STORE
    ORCH & SAFE & INT & STORE --> models

    classDef done fill:#d4edda,stroke:#2e7d32,color:#1b3d1f
    classDef dev fill:#fff3cd,stroke:#b8860b,color:#5c4400
    classDef blocked fill:#f8d7da,stroke:#c62828,color:#5c1a1a
    class ctx,conc,auth,size,routes,orchestrator,gate,router,menu,answers,workflows,builder,copy,hours,search,limits,language,guards,llm,tools,studiocfg,storeif,sqlstore,pg,cleanup,models,wiring done
    class lite,mcptools,mcpstudio,mcpclient dev
```

---

## 3. One message, end to end

```mermaid
sequenceDiagram
    autonumber
    participant G as Gateway
    participant A as API middleware
    participant O as Orchestrator
    participant C as Studio config
    participant S as PostgreSQL store
    participant R as Conversation graph (LangGraph)
    participant L as LLM
    participant T as Business tools (MCP)

    G->>A: POST /api/v1/ai/messages
    A->>A: correlation ID, concurrency, auth, size
    A->>O: validated request
    O->>C: get studio policy (cached 60 s)
    C-->>O: policy, or unknown (403) / version mismatch (409)
    O->>S: claim (studio, channel, message_id)
    S-->>O: claimed / duplicate → stored response / in progress → no_action
    O->>S: acquire conversation lease (else 503 conversation_busy)
    O->>S: load workflow state
    O->>O: conversation gate: takeover, pause, AI mode, staff hours, backup time
    alt AI must stay silent
        O-->>G: no_action + suppression_reason
    else members only and the number is unknown
        O-->>G: handoff (lead_pending), no model call
    else AI may reply (whole decision limited to 20 s)
        O->>R: run the graph (turn context)
        R->>R: STAFF / MENU, injection guard, pending number or YES/NO
        opt free text
            R->>L: classify (intent, language, details)
            L-->>R: validated classification
        end
        opt information question
            R->>L: write reply from trusted facts
            L-->>R: reply, checked by grounding guard
        end
        opt schedule, prices, booking, cancellation, credits
            R->>T: approved operation (pending D-03)
            T-->>R: typed result
        end
        R-->>O: decision: reply, workflow step or handoff
        O->>O: build text (disclosure, body, STAFF line) and tappable choices
        O->>S: save state + completed response (one transaction)
        O->>S: release lease
        O-->>G: text reply (+ list or buttons) + metadata (state_version echoed)
    end
```

---

## 4. How the conversation graph decides

A readable summary of the LangGraph graph. The exact node-by-node graph, generated from
the code, is [conversation-graph.md](conversation-graph.md).

```mermaid
flowchart TD
    start(["Normalized customer text"]) --> cmd{"Exactly STAFF or MENU?"}
    cmd -- STAFF --> handoff_human["Handoff: human_requested"]
    cmd -- MENU --> menu["Menu of permitted options<br/>(list to tap, or numbers)"]
    cmd -- no --> inject{"Prompt injection pattern?"}
    inject -- yes --> handoff_injection["Handoff: suspected_prompt_injection<br/>(text never sent to the model)"]
    inject -- no --> pending{"Menu or YES/NO pending?"}
    pending -- "valid number (typed or tapped)" --> selection["Run the selected step"]
    pending -- "YES / NO (typed, or tapped 1 / 2)" --> confirm["Confirm or cancel the write"]
    pending -- "other text" --> classify["LLM classification"]
    classify --> failed{"Model failed?"}
    failed -- yes --> handoff_failure["Handoff: tool_failure"]
    failed -- no --> escalate{"Escalation rule?<br/>human · complaint · refund · medical<br/>membership freeze · payment problem · unknown<br/>negative sentiment (if the studio hands it over)"}
    escalate -- yes --> handoff_rule["Handoff with matching reason"]
    escalate -- no --> verified{"Verified and permitted?"}
    verified -- no --> handoff_lead["Handoff: lead_pending / unsupported_request"]
    verified -- yes --> route{"Intents (one or more)"}
    route -- "greeting" --> greeting["Fixed greeting"]
    route -- "hours · location · FAQ · schedule<br/>availability · prices · memberships" --> information_answer["One grounded answer to every question<br/>(studio policy + business tools)"]
    route -- "book · cancel · buy credits" --> workflow["Guided workflow<br/>(questions in the same message answered first)"]

    classDef handoff fill:#f8d7da,stroke:#c62828,color:#5c1a1a
    classDef nomodel fill:#e8eaf6,stroke:#3949ab,color:#1a237e
    classDef model fill:#d4edda,stroke:#2e7d32,color:#1b3d1f
    class handoff_human,handoff_injection,handoff_failure,handoff_rule,handoff_lead handoff
    class menu,selection,confirm,greeting nomodel
    class classify,information_answer model
```

---

## 5. Workflow states

```mermaid
stateDiagram-v2
    [*] --> idle
    idle --> awaiting_menu_selection: MENU
    awaiting_menu_selection --> idle: option answered or expired (15 min)

    idle --> awaiting_class_selection: book
    awaiting_class_selection --> awaiting_booking_confirmation: class picked, bookable
    awaiting_booking_confirmation --> completed: YES, re-checked, backend confirmed
    awaiting_booking_confirmation --> idle: NO or expired (10 min)

    idle --> awaiting_cancellation_selection: cancel
    awaiting_cancellation_selection --> awaiting_cancellation_confirmation: booking picked, terms shown
    awaiting_cancellation_confirmation --> completed: YES, re-checked, backend cancelled
    awaiting_cancellation_confirmation --> idle: NO or expired

    idle --> awaiting_credit_package_selection: buy credits
    awaiting_credit_package_selection --> checkout_link_issued: backend issued a secure link

    idle --> human_handoff: escalation, failure or STAFF
    awaiting_booking_confirmation --> human_handoff: unclear backend result
    awaiting_cancellation_confirmation --> human_handoff: unclear backend result
    awaiting_credit_package_selection --> human_handoff: no link issued

    human_handoff --> idle: next customer message
    completed --> idle: next customer message
    checkout_link_issued --> idle: next customer message
```

---

## 6. What is connected in your local setup today

```mermaid
flowchart LR
    app["Orchestrator container<br/>localhost:8001"]
    pg[("PostgreSQL container<br/>localhost:55432")]
    claude["Anthropic API<br/>claude-haiku-5-5"]
    mcp["Local Rezerv MCP server<br/>localhost:8003"]

    app -- "connected" --> pg
    app -- "connected" --> claude
    app -- "connected (approved tools)" --> mcp

    classDef done fill:#d4edda,stroke:#2e7d32,color:#1b3d1f
    classDef dev fill:#fff3cd,stroke:#b8860b,color:#5c4400
    classDef blocked fill:#f8d7da,stroke:#c62828,color:#5c1a1a
    class app,pg,claude done
    class mcp dev
```

With this setup, greetings, opening hours, location and FAQ questions are answered. Schedule,
pricing, booking, cancellation and credit questions use the connected MCP tools.
