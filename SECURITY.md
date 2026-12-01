# Security Policy

OWASP legacy2mcp is an [OWASP Incubator Project](https://owasp.org/projects/legacy2mcp).
For what the tool validates and audit-logs today (and what it doesn't yet),
see the [security model](docs/security.md).

## Supported versions

Security fixes go into the latest released version on
[PyPI](https://pypi.org/project/legacy2mcp/).

## Reporting a vulnerability

Please report security issues in legacy2mcp itself privately. Do not open a
public GitHub issue for an undisclosed vulnerability.

- **OWASP Vulnerability Disclosure Program (preferred):** submit through
  the [OWASP VDP on Bugcrowd](https://bugcrowd.com/engagements/owasp-vdp-pro).
  OWASP routes the report to the project leaders. See
  [owasp.org/security](https://owasp.org/security) for how the program works.
- **GitHub private vulnerability reporting:** open the
  [Report a vulnerability](https://github.com/OWASP/legacy2mcp/security/advisories/new)
  page (private vulnerability reporting is enabled for this repository).
- **Email:** the project leader at balaji.venkatasubramaniyar@owasp.org.
  Questions about the OWASP disclosure process itself can go to
  security@owasp.org (not for exploit details).

Please include a description of the issue, the affected version or commit,
steps to reproduce, and the possible impact.

## Scope

This policy covers legacy2mcp itself: its CLI, the generated MCP server,
the adapters, and the safety controls (read-only default, write-operation
gating, database allowlists, audit logging).

It does not cover vulnerabilities in the backend systems you point
legacy2mcp at, or in third-party dependencies that are already publicly
disclosed elsewhere.

## Disclosure

We'll confirm the report, assess impact, prepare a fix, and disclose
responsibly once users have a version to update to.

Fixed vulnerabilities are published as
[GitHub Security Advisories](https://github.com/OWASP/legacy2mcp/security/advisories)
and noted in the [CHANGELOG](CHANGELOG.md). Each advisory says which
versions are affected, which version contains the fix, and any temporary
workaround. We request a CVE where one is warranted, with help from OWASP
Foundation staff when needed.
