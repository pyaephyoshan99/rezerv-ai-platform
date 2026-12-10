"""Structural rules for this service (FR-22). Import boundaries: tests/test_repository_layout.py."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.routing import BaseRoute, Route

# Reactive-only: nothing beyond these routes may be exposed.
ALLOWED_ROUTES = {
    ("GET", "/health"),
    ("GET", "/ready"),
    ("POST", "/api/v1/ai/messages"),
}


def test_only_reactive_routes_are_exposed(app: FastAPI) -> None:
    # The routes the app serves, not its OpenAPI schema: a route left out of the schema
    # (include_in_schema=False) would still be reachable.
    assert served_routes(app.routes) == ALLOWED_ROUTES


def served_routes(routes: list[BaseRoute], prefix: str = "") -> set[tuple[str, str]]:
    """Return every (method, path) the routes serve, including routers they include.

    FastAPI keeps an included router as one internal route that points at the router;
    any other kind of route (a mount, a websocket) fails the test instead of being missed.
    """
    served = set()
    for route in routes:
        if isinstance(route, Route):
            served |= {(method, prefix + route.path) for method in route.methods or ()}
        elif hasattr(route, "original_router"):
            included_prefix = prefix + route.include_context.prefix
            served |= served_routes(route.original_router.routes, included_prefix)
        else:
            raise AssertionError(f"unexpected route type {type(route).__name__}")
    return served


@pytest.mark.parametrize("documentation_path", ["/docs", "/redoc", "/openapi.json"])
def test_documentation_routes_are_disabled(client: TestClient, documentation_path: str) -> None:
    assert client.get(documentation_path).status_code == 404
