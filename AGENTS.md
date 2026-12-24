# AGENTS.md — AI Engineering Team & Context Protocol

All AI coding and testing agents operating in this repository MUST follow these architectural rules and documentation pointers.

## 1. Modular Documentation Index
- [Product Vision & Privacy Rules](docs/VISION.md)
- [Modular Monolith Architecture & Domain Rules](docs/ARCHITECTURE.md)
- [MVP Scope & Roadmap](docs/ROADMAP_MVP.md)
- [Database Schema Specification](docs/SCHEMA.md)
- [REST API Contracts](docs/API.md) and the machine-readable [OpenAPI contract](docs/openapi.json)
- [Frontend Integration Guide](docs/FRONTEND_GUIDE.md) and the [Frontend Git Workflow](docs/FRONTEND_GIT_WORKFLOW.md)
- [Implementation Task Backlog](docs/TASKS.md)
- [Product Backlog: known problems after the MVP](docs/BACKLOG.md)
- [Epics after the MVP (design pages)](docs/epics/README.md) and [planning session records](docs/cli_planning/)
- [External data providers by country (epic E12)](docs/external_providers/README.md)
- [Deployment, CD & Rollback](docs/DEPLOYMENT.md) and the [operator contract](docs/CONTRACT.md) of an installation
- [Observability](docs/OBSERVABILITY.md)
- [Performance of one installation and load tests](docs/PERFORMANCE.md)

## 2. Agent Team Roles
1. **System Architect Agent:** Maintains `docs/*.md`. Any schema or API change must be documented before implementation.
2. **Core & Backend Agent:** Implements FastAPI modules (`src/core`, `src/modules/*`, `src/plugins/*`). Enforces strict module boundaries and `EventBus` decoupling.
3. **Frontend Agent:** Builds a clean, mobile-first UI in `frontend/` supporting the 2-step anomaly confirmation modals, emergency alert banners, and chairman matrix view. Works against `docs/openapi.json` and follows `docs/FRONTEND_GUIDE.md`; never changes backend code.
4. **QA & Observability Agent:** Writes unit tests for `policies.py` and integration tests for API routers. Verifies OpenTelemetry `trace_id` propagation and ensures zero PII leakage. On the owner's request, the **QA tester** (`.claude/agents/qa-tester.md`) adds tests to code that is already written: it changes only `tests/`, never commits, and marks contract violations it finds as `xfail(strict=True)` for the implementing agent to fix. It is an extra step the owner asks for, not part of every task.

## 3. Non-Negotiable Guardrails
- **Strict Module Encapsulation:** Never import `models.py` across different modules in `src/modules/`. Communicate exclusively via the public services of `service` (a file, or a package that lists them in `__all__`), the events of `events.py` and DTOs in `schemas.py` (docs/ARCHITECTURE.md section 2, guarded by `tests/core/test_layers.py`).
- **Precision:** Use `Decimal` / `Numeric(12, 3)` for all meter values. Never use `float`.
- **Zero PII Leak:** Never return raw `User.full_name`, `email`, or `phone` in `communication` endpoints; always resolve through the privacy badge masker. The exceptions (owner decisions, epics E8 and E10): authors of `BOARD_TOPIC` posts and their comments are shown to the board by full name, and so is who recorded a maintenance log entry (to the board and the accountant), and which board member proposed, confirmed or corrected a change of people in the membership log (to the board only, epic E16; the person concerned is never told), all resolved by `AuthorBadgeService.get_named_author_badges`; and the full name, phone and e-mail a person types into a join request are shown to the chairman only, until the chairman decides (epic E13 section 6b). Never log PII in OpenTelemetry spans or logs.
- **Single-Command Execution:** All changes must keep `docker compose up --build` and `pytest` passing without manual intervention.
- **Host Configuration as Code:** Nothing is changed on a VPS of the project by hand. Everything applied to the project's hosts lives in `deploy/` with an idempotent script that applies it (`bootstrap.sh`), host parameters without secrets in `deploy/hosts/<name>.env`, and every application is logged in `deploy/HOST_CHANGELOG.md`, so a new VPS can be set up from the repository alone (docs/DEPLOYMENT.md, "Host configuration as code"). An association's own VPS is configured only by `install/install.sh` and `update.sh` from a release; their log stays on that host, never in this repository. Secrets never enter the repository.

## 4. Change Workflow
- One issue per task; one branch and one pull request per large feature (an epic, or a part of
  one), with at least one commit per task (contract first, then code), so a pull request is one
  feature that can be read commit by commit. It closes all its task issues. Branch from `main` and
  open the pull request into `main`. A merge into `main` deploys to dev (CD); prod is promoted by hand on the owner's
  request (docs/DEPLOYMENT.md). To try a change on dev before merging, add the label
  `deploy-dev` to its pull request. (The `main` freeze during the course review ended on
  2026-11-05; `develop` is no longer used.)
- **Versions:** a tag `vX.Y.Z` on a commit of `main` publishes a release that associations
  install (`.github/workflows/release.yml`, docs/DEPLOYMENT.md "Versions and releases"). Tag a
  version only on the owner's request, on a commit that already ran on dev; never move or delete
  a published version tag.
- **Deliberate shortcuts are marked:** a simplification left in the code on purpose gets a one-line
  comment `shortcut: <the limit>, <when to upgrade>`, so `git grep -n "shortcut:" -- ':!*.md'`
  lists them all. A limit that is part of the design belongs in `docs/`, a planned extension in
  `docs/BACKLOG.md`. A shortcut never excuses a guardrail of section 3 or a missing test.
- **A bug is fixed at its root:** before editing a function, find all its callers, then fix the
  cause once in the shared code (within the module boundaries of section 3), not in each caller.
- **Say what was not done:** a report of finished work (the pull request description, the answer
  to a task) ends with one or two lines: what was skipped or not checked, and any risk the owner
  must know. "Nothing" is a valid answer. This repository is public: here and in a `shortcut:`
  comment a security risk is worded neutrally, and its details go to the owner privately.
- **CTO review before merge:** when a task is done and `pytest` is green, a fresh reviewer agent
  without the development context reviews only the branch commits (`git fetch` first, then `git diff origin/main...HEAD`) and
  the current code for bugs, security, the guardrails above, and the cleanliness and
  extensibility of the code (leftovers, duplication, the project's own documented rules); the
  reviewer is `.claude/agents/cto-reviewer.md`, with its checklist. The implementing agent
  verifies every finding, fixes the confirmed ones in the same branch, and lists all findings
  (fixed / rejected and why) in the pull request. The owner approves the merge.
- **Clean history: review before the first push.** Commit the task locally (split by concern) and
  do not push yet; the reviewer checks those commits. Make fixes as `git commit --fixup=<sha>` on
  the commit they belong to; a re-review after major fixes looks only at the fixups
  (`git diff <reviewed-sha>..HEAD`). Then fold them with
  `GIT_SEQUENCE_EDITOR=: git rebase -i --autosquash origin/main`, rerun the checks, push once
  and open the pull request with the reviewed SHA and the findings table. Once a branch is pushed,
  its history is never rewritten: later changes (owner review, CI) are new commits, no force-push.