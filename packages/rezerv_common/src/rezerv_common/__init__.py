"""Code shared by the Rezerv AI services.

Logging, HTTP errors and middleware, SQL adapters, Anthropic usage helpers, the MCP
transport and settings rules. Nothing here may import a service package (services depend
on this package, never the other way round); tests enforce it.
"""
