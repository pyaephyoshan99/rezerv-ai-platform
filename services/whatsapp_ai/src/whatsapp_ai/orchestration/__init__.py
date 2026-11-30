"""Orchestration: everything that decides what to do with one customer message.

Pipeline (run in this order by orchestrator.py):
- orchestrator.py: the message pipeline; claim, lease, gate, graph, save.
- conversation_gate.py: when the AI must stay silent.
- llm_limits.py: per-conversation rate limits and the studio's daily LLM budget.
- conversation_graph/: the LangGraph steps of one turn, with their routing rules,
  text commands and main menu.
- response_builder.py: the final customer text and the state to save.

Used by the graph steps:
- information/: answers to information questions, from trusted facts.
- workflows/: booking, cancellation and credit purchase flows.
- turn_context.py: everything one turn needs, and helpers that build decisions.
- class_search.py: finding the classes a customer asked about.
- business_hours.py: opening hours in the studio timezone.
- formatting.py: language-neutral rendering of classes, bookings and prices.
"""
