# Security Policy

## Supported versions

| Version | Supported          |
| ------- | ------------------ |
| 1.0.x   | :white_check_mark: |

## Reporting a vulnerability

**Please do not open a public GitHub issue for security vulnerabilities.**

Report security issues through one of these channels:

1. **GitHub Security Advisories (preferred):**  
   [Create a private vulnerability report](https://github.com/laithtak/Quorum/security/advisories/new)

2. **Repository maintainer:** Open a draft security advisory or contact the maintainer through GitHub.

We aim to acknowledge reports within 72 hours and will work with you on a fix and coordinated disclosure timeline.

## Scope

This policy covers the Quorum repository, including:

- `council-ai` Python package and CLI
- Web UI (`web/`)
- GitHub Actions workflows
- Docker images published from this repo

Out of scope: third-party LLM provider APIs, misconfiguration of API keys in user environments, and issues in dependencies already tracked upstream.

## Safe harbor

We appreciate good-faith security research. Do not access data that is not yours, disrupt services, or violate applicable laws.

## Development web boundary · P0 gate

Run only on a trusted local machine. Both Compose variants publish on
127.0.0.1. The frontend proxies HTTP and WebSocket requests to the API.
Browser origins are restricted to http://localhost and http://127.0.0.1
on ports 3000 and 8000. Do not proxy this service to the public internet.

Clients must retain the HttpOnly, SameSite=Strict cookie issued by configure
and include it when connecting to the socket or using session routes. A
session ID alone grants no access. The server retains a token digest in
memory. Non-browser clients can omit Origin but still need the cookie.
Use one trusted host for both transports. Cookies are host-scoped across
ports. Local HTTP cannot protect against network interception.

Browser configuration supports known provider identifiers, model IDs, packs,
counselor parameters and bounded round settings. Explicit endpoint overrides,
inline keys, arbitrary provider options and client-controlled middleware
(including disk or shared caches) are rejected before constructing providers.
Keep configuration free of secrets, including free-form text. Use the local
Python SDK for administrator-controlled custom endpoints. Server environment,
provider SDKs and DNS must be trusted. Enforce independent network egress
restrictions before any shared deployment.

This change addresses part of the roadmap P0 gate. It does not authorize
public deployment. Session creation still has no user authentication, quota
or rate limit. A cookie proves possession only. Add identity, retention,
spend controls, verified network policy, transport security and independent
deployment review before reconsidering exposure.
