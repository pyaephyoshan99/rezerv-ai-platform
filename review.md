# Rezerv AI Platform Security Review

**Review date:** 2026-12-01  
**Repository state:** clean working tree before this report  
**Verdict:** **No-go for production; reasonable development baseline after local hardening**

## Executive summary

The first-party service is built with several strong controls. The protected API authenticates before reading request bodies, SQL is parameterized, request models are strict, logs intentionally omit content and credentials, Docker runs as a non-root user, and business writes require code-controlled permissions, feature flags, customer verification, confirmation, revalidation, and idempotency keys. The LLM does not choose tools or workflow edges. I did not find an obvious unauthenticated RCE, SQL injection, command injection, unsafe deserialization, or arbitrary file-read/write path in the tracked service.

That does **not** mean the system is secure enough to expose to production. Two high-risk gaps and several medium-risk gaps remain. The most important flaw is that MCP schema/toolset verification only changes `/ready`; message processing and MCP reads/writes can continue after a catalog mismatch. The current local secret file also gives the AI container unrelated WhatsApp credentials. The ignored WhatsApp proof of concept logs raw customer payloads and has unauthenticated resource-exhaustion paths if exposed through a tunnel.

The repository itself says every integration decision D-01 through D-17 is still open, including MCP authentication and tenant scoping, gateway authentication, customer verification, hosting/network controls, checkout authorization, and retention. Until those contracts are confirmed and enforced, a production security sign-off is not possible.

### Risk summary

| Severity | Count | Meaning |
|---|---:|---|
| Critical | 0 | No direct critical exploit was confirmed from the reviewed code alone. |
| High | 2 | Must fix before any production or real-customer deployment. |
| Medium | 6 | Material defense, integrity, privacy, or availability gaps. |
| Low | 2 | Supply-chain and maintenance hardening gaps. |

An external caller without the gateway credential has a narrow attack surface and is rejected before body parsing on `/api/*`. An attacker who obtains the shared gateway token, compromises the MCP connection/server, or reaches the local proof-of-concept has substantially more capability. Those trust-boundary failures are the realistic penetration paths found in this review.

## Findings

### SEC-01 — High — MCP contract verification does not gate tool calls

**Evidence**

- Catalog comparison and the verification cache exist in `services/whatsapp_ai/src/whatsapp_ai/integrations/mcp_client.py:92-165`.
- `call_tool` goes directly to `_call_once` without requiring a current successful verification (`mcp_client.py:169-206`).
- Business tools are created as soon as an MCP client and snapshot exist, before catalog verification (`services/whatsapp_ai/src/whatsapp_ai/dependencies.py:70-97`).
- `/api/v1/ai/messages` checks only whether an orchestrator exists; it does not require the readiness probe to pass (`services/whatsapp_ai/src/whatsapp_ai/api/routes.py:63-78`).
- The operator command explicitly documents that a tool call does not re-check the catalog (`services/whatsapp_ai/src/whatsapp_ai/cli/snapshot_mcp_tools.py:6-10`).
- README line 146 says the service “refuses” changed schemas, which overstates the actual behavior.

**Impact**

If an MCP server is misconfigured or compromised, or its schema/toolset changes during a rollout, `/ready` may return 503 while message traffic still invokes the old approved names. With write flags enabled, this includes booking, cancellation, checkout, and lead writes. Internal Pydantic models and cross-tenant checks reduce the blast radius, but they do not prove that the remote tool still has the approved semantics.

**Required fix**

Make a recent successful catalog/toolset verification a hard precondition for every business-tool and studio-policy call. Use a circuit breaker shared by readiness and request processing. Invalidate it immediately after any mismatch or transport/auth failure, fail closed, and add tests proving no read or write is invoked while unverified. Correct the README to match the enforced behavior.

### SEC-02 — High — The local AI container receives unrelated high-value secrets

**Evidence**

- Compose passes the whole `services/whatsapp_ai/.env` into the AI container (`docker-compose.yml:19`).
- The current ignored `.env` contains non-empty Meta verify token, app secret, phone-number ID, and long-lived access-token variables in addition to AI/MCP credentials. Values were not printed or copied into this report.
- Those Meta variables are not settings used by the tracked WhatsApp AI service, but they remain available through the container process environment.
- All local write flags are currently enabled. This is development configuration, but it increases impact if the local token or container is compromised.
- Positive controls: `.env` is git-ignored, has mode `0600`, and no real secret was found in the three-commit Git history by the high-confidence pattern scan.

**Impact**

A dependency compromise, debug endpoint, process-inspection bug, or code-execution issue in the AI container would expose credentials capable of validating or sending WhatsApp traffic even though that container does not need them. Secret reuse also makes rotation and incident response harder.

**Required fix**

Split the proof-of-concept/Meta variables into a separate file. Do not use a broad `env_file` for the AI container; explicitly inject only the variables that service needs, preferably as Docker/Kubernetes secrets or files. Keep separate credentials per service and environment. Rotate any credential that has been copied, logged, or shared outside this workstation.

### SEC-03 — Medium — Gateway authentication is a provisional, broad bearer-token trust boundary

**Evidence**

- One static bearer token authorizes every protected operation and all studios (`services/whatsapp_ai/src/whatsapp_ai/api/security.py`). Comparison is constant-time, which is good, but there is no token identity, audience, expiry, per-studio scope, request signature, nonce, or timestamp freshness check.
- `received_at`, history, customer verification, ownership state, and `state_version` are all gateway assertions. `state_version` is only constrained to be non-negative (`services/whatsapp_ai/src/whatsapp_ai/models/requests.py:111-122`).
- Authentication may be disabled in development/test, while the default bind address is `0.0.0.0` (`config.py:68-75,182-203`). A direct `python -m whatsapp_ai` run can therefore be exposed to the LAN if auth is disabled. Bandit independently flagged the all-interface default.
- The actual local `.env` currently uses token authentication, so the auth-disabled exposure is a configuration hazard rather than the current state.
- D-06 (gateway authentication), D-07 (customer verification), and D-09 (ownership/version rules) are still open.

**Impact**

Disclosure of one token lets a caller impersonate the gateway across tenants, fabricate verified-customer and policy state, exhaust LLM budget, and attempt enabled business workflows. A very large forged `state_version` can also pin later legitimate messages as stale for that conversation.

**Required fix**

Confirm D-06 and use mTLS or short-lived signed service JWTs with issuer, audience, expiry, environment, and caller identity. If tenant scope belongs in the credential, enforce it against `business_id`. For request-level replay resistance, sign the body plus a bounded timestamp and unique message ID. Enforce loopback binding whenever auth is disabled, cap counters to a defined integer range, and reject implausible version jumps according to the confirmed gateway contract.

### SEC-04 — Medium — Authenticated availability controls are incomplete

**Evidence**

- The body-size middleware waits indefinitely while receiving a body (`packages/rezerv_common/src/rezerv_common/http/request_limits.py:68-89`). Authentication runs first, which protects against unauthenticated slow bodies, but a valid-token caller can occupy concurrency slots.
- Uvicorn is configured with a graceful-shutdown timeout but no request/header/body timeout (`services/whatsapp_ai/src/whatsapp_ai/__main__.py:29-40`).
- There is a per-process concurrency ceiling and per-conversation LLM rate limit, but no gateway/studio/global request-rate limit in this service.
- A token holder can create many conversation IDs, filling the database and consuming the studio budget or all concurrent request slots.

**Impact**

A leaked token or faulty gateway can degrade or deny service. Reverse-proxy controls may mitigate this, but no ingress configuration is present in the repository, so the protection cannot be verified.

**Required fix**

Enforce header, body-read, total-request, and upstream idle timeouts at the ingress and/or ASGI layer. Add rate limits by authenticated caller and studio, cap new conversations, and alert on abnormal message-ID/conversation-cardinality growth. Document and test the ingress limits as part of production configuration.

### SEC-05 — Medium — The studio LLM budget is non-atomic and fails open

**Evidence**

- Budget usage is read before the model call (`services/whatsapp_ai/src/whatsapp_ai/orchestration/llm_limits.py:85-95`) and recorded only after the call (`llm_limits.py:97-116`).
- Conversation leases serialize one conversation, not all conversations for a studio, so concurrent conversations can all pass the same budget check.
- Any database error while recording usage is logged and ignored, allowing later calls to continue with an understated total.

**Impact**

The configured daily budget is an advisory threshold, not a hard spending control. Parallel requests can overshoot it, and a persistent counter-write failure can bypass it entirely. A caller with the gateway credential can intentionally exploit this across fresh conversation IDs.

**Required fix**

Reserve budget atomically in PostgreSQL before each LLM call using a locked/upserted studio-day row, then reconcile the reservation with actual usage. Decide and document a fail-closed or tightly bounded fallback when the counter store is unavailable. Add a concurrent multi-conversation test.

### SEC-06 — Medium — Customer-facing payment and privacy URLs are not domain constrained

**Evidence**

- Checkout validation accepts any HTTPS URL (`services/whatsapp_ai/src/whatsapp_ai/models/business.py:191-208`).
- That URL is sent directly to the customer (`services/whatsapp_ai/src/whatsapp_ai/orchestration/workflows/credits.py:79-111`).
- `privacy_url` accepts any `HttpUrl`, including plain HTTP, even though the design document says HTTPS in production (`services/whatsapp_ai/src/whatsapp_ai/models/studio.py:156-157`).

**Impact**

A compromised or mis-scoped MCP/studio-config source can turn the trusted assistant into a phishing delivery channel. HTTPS alone proves transport encryption, not ownership of the destination.

**Required fix**

Allowlist production payment-provider hostnames and exact URL shapes, reject credentials, non-default ports, IP literals, local/private hosts, and unexpected redirects, and require `https` for privacy links in deployed environments. Prefer backend-signed checkout objects containing studio/customer/package identifiers and verify those claims before sending the link.

### SEC-07 — Medium — “Grounding” is syntactic, not semantic

**Evidence**

- The model supplies its own `fact_ids`; the guard checks only that at least one ID exists and that IDs are known (`services/whatsapp_ai/src/whatsapp_ai/guardrails/grounding.py:76-86`).
- The remaining deterministic checks cover language, links, email addresses, and multi-digit numbers (`grounding.py:88-102`).
- It does not verify that ordinary textual claims are entailed by the cited facts. Studio FAQ answers, descriptions, and `extra_knowledge` are also untrusted natural language placed into the model context.

**Impact**

A model can cite a valid but unrelated fact and produce unsupported text that contains no new URL, email, or multi-digit number. Prompt instructions reduce likelihood but are not a security boundary. This primarily threatens answer integrity and brand/customer safety; deterministic workflow permissions still prevent the model from directly granting itself write authority.

**Required fix**

Use deterministic templates for high-risk answers and policy/financial text. For generated answers, validate structured claims against specific fact fields rather than model-declared citations, keep studio text as delimited untrusted data, and add adversarial evaluations for semantic contradictions and instruction-bearing facts. Do not describe the current check as full factual grounding.

### SEC-08 — Medium — The ignored WhatsApp proof of concept leaks PII and is resource-exhaustible

**Evidence**

- `whatsapp_poc.py` prints the raw signed body and parsed payload (`whatsapp_poc.py:309-321`), which include customer phone numbers and message text.
- It reads the full body before signature verification and has no body limit.
- `processed_messages`, histories, ownership sets, and background tasks are in-memory and unbounded (`whatsapp_poc.py:44-51,346-359`).
- Signature verification itself uses HMAC-SHA256 and constant-time comparison, which is correct.
- This file is git-ignored and explicitly local-only, but a Meta webhook normally reaches it through a public tunnel, making these paths relevant whenever it is used with real traffic.

**Impact**

Customer PII can be copied into terminal, IDE, shell-history capture, or log aggregation. An unauthenticated client can send a very large body before signature rejection; valid or replayed events can grow memory and background work without bound.

**Required fix**

Remove raw-body/payload printing, use the repository's redacted structured logger, enforce a small body limit before reading, limit background concurrency, bound/expire deduplication and history, and use persistent idempotency if the POC handles real traffic. Keep it localhost-only behind a tunnel with provider/IP/rate controls, or remove it after gateway integration.

### SEC-09 — Low — The development console has a vulnerable transitive dependency

**Evidence**

- `pip-audit 2.10.1` scanned the installed environment and reported 42 current advisory records for `pillow==12.3.0`, all fixed in Pillow 13.0.0.
- Pillow is pulled only by `gradio==6.31.0` in the optional `console` group (`pyproject.toml:16-19`, `uv.lock`). It is excluded from the runtime image.
- The current console has no image-upload component, binds to `127.0.0.1`, disables public sharing, and disables analytics, reducing exploitability.
- No known vulnerability was reported for the installed runtime dependency set; the two local workspace packages cannot be looked up on PyPI and were reviewed as source instead.

**Required fix**

Upgrade Gradio to a version that permits Pillow 13, then refresh `uv.lock` and re-run the full test/audit suite. Until then, keep the console localhost-only and do not add untrusted image/file processing.

### SEC-10 — Low — Supply-chain verification is not automated

**Evidence**

- Python dependencies are pinned and hashed in `uv.lock`, which is good.
- Docker base images (`python:3.12-slim-bookworm`, `postgres:16-alpine`, and the uv image) use mutable tags rather than reviewed digests.
- No CI, Dependabot/Renovate, CodeQL/Semgrep, secret-scanning, SBOM, container-scanning, or scheduled dependency-audit configuration exists in the repository.

**Impact**

Security regressions and newly disclosed dependency/base-image vulnerabilities rely on a person remembering to check. A mutable tag can resolve to a different image without a source change.

**Required fix**

Pin deployment images by digest, generate an SBOM, scan the built runtime image and lockfile in CI, run secret scanning and Ruff/Bandit on every change, and schedule advisory scans. Define an update SLA by severity.

## Controls that are already strong

- Authentication is middleware and runs before request-body buffering; token comparison is constant-time.
- Request models reject extra fields, trim strings, bound message/history lengths, require offset-aware timestamps, and reject phone-like conversation/customer references.
- Error responses do not include validation values, tracebacks, model output, schemas, or exception messages.
- Structured logging deliberately omits customer text, histories, results, credentials, and payment data; LangSmith tracing is forcibly disabled.
- SQL statements use bound parameters. Tenant and conversation keys include studio and channel, and optimistic revisions plus leases reduce races.
- MCP tool names come from a reviewed allowlist; model output never chooses an operation. Results are parsed into internal models, and schedule/bookings/balances receive explicit studio/customer checks where those IDs exist.
- Writes default off, require studio permission and a feature flag, and customer mutations require verified customers. Booking/cancellation revalidate before write and use stable idempotency keys.
- Docker uses a multi-stage build, a narrow `.dockerignore`, root-owned code, and a non-root runtime user.
- Compose publishes the development API and PostgreSQL only on `127.0.0.1`.
- Real `.env` is ignored and mode `0600`; the current Git history scan found only dummy test credentials.
- The app disables OpenAPI/docs endpoints and the Uvicorn server banner.

## Review coverage and results

### Files and folders

- Physical inventory: **18,748 files** outside `.git`.
- Tracked first-party inventory: **185 files**, including application/shared packages, tests, prompts, YAML/JSON contracts, Docker/Compose, documentation, and `uv.lock`.
- First-party Python/config source measured by the repository checks: about **22,000 lines**; Bandit scanned **10,245 executable source lines** (tests excluded from Bandit's issue count but executed by pytest).
- Generated/vendor groups were inventoried rather than manually line-reviewed: `.venv`, `__pycache__`, `.pytest_cache`, `.ruff_cache`, compiled libraries, fonts, and package metadata. Their dependency versions were covered by the lockfile/environment audit.
- Ignored local artifacts were also examined: `.env` (metadata only; values kept secret), `whatsapp_poc.py`, `rate_test.sh`, `local_mcp_tools.json`, evaluation reports, and stale bytecode. Five evaluation reports contained no detected email addresses or high-confidence API-key patterns; one phone-like match per report appears in synthetic evaluation content and should still be treated as sensitive output.
- No world-writable first-party file or first-party file larger than 1 MB was found outside the environment/caches.

### Commands run

| Check | Result |
|---|---|
| `ruff check .` (includes Ruff `S` security rules) | Passed |
| `ruff format --check .` | 167 files already formatted |
| `pytest -q` | **907 passed, 59 skipped** in 8.38 s |
| Python `compileall` | Passed |
| Bandit 1.9.4 over packages/service/tools/local POC | One false-positive hardcoded auth-mode word; one medium all-interface bind warning reflected in SEC-03 |
| pip-audit 2.10.1 over installed environment | 42 advisory records in dev-only Pillow 12.3.0; no other installed distribution reported vulnerable |
| Current + all-commit high-confidence secret scan | No production credential found; one dummy test-token match |
| Dangerous primitive search | No first-party `eval`, `exec`, pickle/marshal, shell subprocess, `yaml.load`, or dynamic SQL sink found |

### Skipped or unverified checks

- 26 live LLM tests and one staging MCP test require explicit real-service opt-in.
- 32 PostgreSQL-backed store tests require `TEST_DATABASE_URL`; SQLite/fake coverage passed, but production PostgreSQL behavior was not exercised in this run.
- Docker daemon access was unavailable, so the built image and OS packages were not scanned. The Dockerfile was reviewed statically.
- No live service, real gateway, real MCP server, cloud IAM, secret manager, ingress, WAF, TLS/mTLS, database grants/encryption, backup, logging backend, or network policy was penetration-tested.
- This was a source/configuration review and automated static/dependency analysis, not proof that external infrastructure is secure.

## Production go-live checklist

1. Fix SEC-01 and make MCP verification a request-path gate.
2. Split secrets and remove unrelated Meta credentials from the AI container.
3. Confirm and implement D-01 through D-17, especially D-02, D-03, D-04, D-06, D-07, D-09, D-12, D-14, and D-17.
4. Replace or harden the shared bearer-token model; verify inbound TLS/mTLS and tenant scope.
5. Add atomic LLM budget reservation plus caller/studio request-rate limits and ingress timeouts.
6. Constrain checkout/privacy destinations and complete end-to-end authorization tests against staging MCP.
7. Remove PII logging and resource-exhaustion paths from the webhook POC before using real traffic.
8. Upgrade the vulnerable development dependency and add automated advisory/secret/container scanning.
9. Run the skipped PostgreSQL, live LLM, staging MCP, concurrency, and adversarial prompt suites.
10. Perform an external infrastructure and authenticated penetration test after the real gateway/MCP contracts and production deployment exist.

## Final answer to “can others penetrate it?”

There is no evidence here of an easy unauthenticated takeover of the tracked API. Nevertheless, the platform is **not yet secured well enough for production**. A stolen gateway token, compromised/mismatched MCP server, over-privileged local container, or exposed webhook POC creates credible paths to cross-tenant actions, phishing, cost/availability abuse, or customer-data leakage. Treat the current state as a strong development implementation with unresolved production trust boundaries, not as a completed security boundary.
