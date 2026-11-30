"""Structural rules for this service (FR-22). Import boundaries: tests/test_repository_layout.py."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

# Reactive-only: nothing beyond these routes may be exposed.
ALLOWED_ROUTES = {
    ("GET", "/health"),
    ("GET", "/ready"),
    ("POST", "/api/v1/ai/messages"),
}


def test_only_reactive_routes_are_exposed(app: FastAPI) -> None:
    exposed_routes = {
        (method.upper(), path)
        for path, operations in app.openapi()["paths"].items()
        for method in operations
    }

    assert exposed_routes <= ALLOWED_ROUTES


@pytest.mark.parametrize("documentation_path", ["/docs", "/redoc", "/openapi.json"])
def test_documentation_routes_are_disabled(client: TestClient, documentation_path: str) -> None:
    assert client.get(documentation_path).status_code == 404
