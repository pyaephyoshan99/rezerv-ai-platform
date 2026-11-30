"""Multi-step flows that change business data: booking, cancellation and credits.

Each flow spans several messages (numbered choice, then YES/NO or a checkout link) and
keeps its step in the conversation state between them.
"""
