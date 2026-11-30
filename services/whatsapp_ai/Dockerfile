# syntax=docker/dockerfile:1

# ---- Build stage: install locked runtime dependencies into a virtual environment ----
FROM python:3.12-slim-bookworm AS build

COPY --from=ghcr.io/astral-sh/uv:0.9.22 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /service

# Dependencies first, so code changes do not invalidate the dependency layer: the lockfile,
# the root pyproject.toml, and the pyproject.toml of this service and the packages it uses.
COPY pyproject.toml uv.lock .python-version README.md ./
COPY packages/rezerv_common/pyproject.toml packages/rezerv_common/
COPY services/whatsapp_ai/pyproject.toml services/whatsapp_ai/
RUN uv sync --frozen --no-dev --package rezerv-whatsapp-ai --no-install-workspace

# Then the shared package and this service, installed as regular (non-editable) packages:
# the runtime image needs only the virtual environment, not the source tree.
COPY packages/rezerv_common/src packages/rezerv_common/src
COPY services/whatsapp_ai/src services/whatsapp_ai/src
RUN uv sync --frozen --no-dev --package rezerv-whatsapp-ai --no-editable

# ---- Runtime stage: no build tools, non-root user ----
FROM python:3.12-slim-bookworm AS runtime

RUN groupadd --system --gid 10001 whatsapp \
    && useradd --system --uid 10001 --gid whatsapp --no-create-home whatsapp

ENV PATH="/service/.venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /service
# Files stay root-owned: the service user can read but not modify its own code.
COPY --from=build /service/.venv /service/.venv

USER whatsapp
EXPOSE 8001

# Host and port come from APP_HOST and APP_PORT (see services/whatsapp_ai/src/whatsapp_ai/__main__.py).
CMD ["python", "-m", "whatsapp_ai"]
