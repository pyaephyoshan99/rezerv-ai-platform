# Conversation Graph (generated)

Generated from `services/whatsapp_ai/src/whatsapp_ai/orchestration/conversation_graph/` by
`uv run python -m services.whatsapp_ai.tests.support.conversation_graph_diagram`. Do not edit by hand.

Solid arrows always happen. Dotted arrows are decided in code by
`edges.py`. Every message starts at `commands`; the
turn ends as soon as a node decides it. The LLM is called by `classify`, the information
answers and the short explanations workflows write. For what each step does and the
rules around the graph, see [architecture.md](architecture.md#conversation-graph-langgraph).

```mermaid
---
config:
  flowchart:
    curve: linear
---
graph TD;
	__start__([<p>__start__</p>]):::first
	commands(commands)
	input_guardrails(input_guardrails)
	pending_reply(pending_reply)
	classify(classify)
	menu_selection(menu_selection)
	greeting(greeting)
	thank_you(thank_you)
	intent_handoff(intent_handoff)
	information_not_shared(information_not_shared)
	choice_not_understood(choice_not_understood)
	information_answer(information_answer)
	booking_start(booking_start)
	booking_select(booking_select)
	booking_confirm(booking_confirm)
	booking_decline(booking_decline)
	cancellation_start(cancellation_start)
	cancellation_select(cancellation_select)
	cancellation_confirm(cancellation_confirm)
	cancellation_decline(cancellation_decline)
	check_again(check_again)
	credits_start(credits_start)
	credits_select(credits_select)
	lead_consent_given(lead_consent_given)
	lead_consent_refused(lead_consent_refused)
	lead_name(lead_name)
	lead_email(lead_email)
	__end__([<p>__end__</p>]):::last
	__start__ --> commands;
	classify -.-> __end__;
	classify -.-> booking_start;
	classify -.-> cancellation_start;
	classify -.-> credits_start;
	classify -.-> greeting;
	classify -.-> information_answer;
	classify -.-> information_not_shared;
	classify -.-> intent_handoff;
	classify -.-> thank_you;
	commands -.-> __end__;
	commands -.-> input_guardrails;
	input_guardrails -.-> __end__;
	input_guardrails -.-> pending_reply;
	menu_selection -.-> booking_start;
	menu_selection -.-> cancellation_start;
	menu_selection -.-> credits_start;
	menu_selection -.-> greeting;
	menu_selection -.-> information_answer;
	menu_selection -.-> information_not_shared;
	menu_selection -.-> intent_handoff;
	menu_selection -.-> thank_you;
	pending_reply -.-> __end__;
	pending_reply -.-> booking_confirm;
	pending_reply -.-> booking_decline;
	pending_reply -.-> booking_select;
	pending_reply -.-> cancellation_confirm;
	pending_reply -.-> cancellation_decline;
	pending_reply -.-> cancellation_select;
	pending_reply -.-> check_again;
	pending_reply -.-> choice_not_understood;
	pending_reply -.-> classify;
	pending_reply -.-> credits_select;
	pending_reply -.-> lead_consent_given;
	pending_reply -.-> lead_consent_refused;
	pending_reply -.-> lead_email;
	pending_reply -.-> lead_name;
	pending_reply -.-> menu_selection;
	booking_confirm --> __end__;
	booking_decline --> __end__;
	booking_select --> __end__;
	booking_start --> __end__;
	cancellation_confirm --> __end__;
	cancellation_decline --> __end__;
	cancellation_select --> __end__;
	cancellation_start --> __end__;
	check_again --> __end__;
	choice_not_understood --> __end__;
	credits_select --> __end__;
	credits_start --> __end__;
	greeting --> __end__;
	information_answer --> __end__;
	information_not_shared --> __end__;
	intent_handoff --> __end__;
	lead_consent_given --> __end__;
	lead_consent_refused --> __end__;
	lead_email --> __end__;
	lead_name --> __end__;
	thank_you --> __end__;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```
