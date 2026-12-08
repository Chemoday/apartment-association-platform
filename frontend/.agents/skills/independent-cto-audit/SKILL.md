---
name: independent-cto-audit
description: >-
  Runs an independent read-only CTO engineering audit on a completed feature
  branch, epic, or set of changes in Apartment-association-platform-frontend
  against AGENTS.md security, API contract, concurrency, localization, and test
  invariants before merging to main.
---

# Independent CTO Audit

Perform a strict, **read-only** architectural, security, and engineering quality review of changes in `Apartment-association-platform-frontend` against [AGENTS.md](../../../AGENTS.md).

**Rule:** Never modify application source files, tests, or docs while acting as the independent CTO auditor. Report findings with exact evidence so the author can fix them.

## 1. Scope Inspection

1. Identify the diff and changed files (e.g., `git status`, `git diff main...HEAD`, `git log main..HEAD --oneline`).
2. Read the changed files completely enough to verify surrounding invariants, callers, routes, stores, mocks, locales, and tests.

## 2. Mandatory Audit Checklist

Verify every applicable invariant from `AGENTS.md`:

### A. Security, Privacy & Fail-Closed Invariants
- Access predicates (`canAccessRoute`, `hasSharedAccess`, `canAccessDocuments`, `canAccessIssues`, `canAccessChat`, `isObjectInTarget`, etc.) MUST return `false` when `me === null`, `apartment_kind` is unknown, or `target_scope` is unknown.
- `sharedAccess` MUST never default to `true` when `me` is unloaded.
- `src/router/security.test.ts` tests real `useSessionStore()` in `me: null` and `shared_access: undefined` states.
- Zero `v-html` (`vue/no-v-html`); dynamic SVG/HTML uses declarative Vue bindings.
- External `:href` values pass through `safeHttpUrl()`; phone links pass through `safeTelHref()`.
- One-time tokens/codes in URL fragments (`#token`, `#code=...`) are extracted and stripped in `createAuthGuard` (`src/router/access.ts`) before components mount and stored only in volatile memory (never `localStorage`, `sessionStorage`, or telemetry).
- `scrollBehavior` (`src/router/index.ts`) validates `to.hash` against `/^[#][A-Za-z][\w-]*$/` before `{ el: to.hash }`.
- Join-request PII (`full_name`, `phone`, `email`) and bulk invitation lists are never persisted to browser storage or logged to telemetry.

### B. API Contract & Mock Parity
- Endpoints, payloads, and error shapes match `docs/API.md` and `docs/openapi.json`.
- `422 VALIDATION_ERROR` reads `err.fieldErrors ?? err.payload?.errors` (not `payload.detail`).
- `413 FILE_TOO_LARGE`, `429 RATE_LIMITED` (`retry_after_seconds`), and `404 NOT_FOUND` (demo mode) are explicitly handled where documented.
- `src/api/schema.d.ts` stays in sync (`npm run check:openapi` passes).
- Pure parsing, filtering, validation, and access logic lives in `src/utils/*.ts` and is shared by both `src/server/routes/*` and `src/api/offline/*`.

### C. Concurrency, State Machines & Lifecycle
- Async `GET` loads triggered by filter/page/language/session changes cancel in-flight requests via `AbortController` or `useQueryResource`, abort on `onBeforeUnmount`, and ignore `REQUEST_ABORTED`.
- Multi-step flows (`preview` -> `send`) snapshot inputs before `await` and discard stale responses if inputs changed.
- No automatic `POST`/`PUT`/`DELETE` in `onMounted` from URL query params without immediate `router.replace` cleanup and prior-error guards.
- `FileReader.readAsText` validates `file.size` first, attaches `reader.onerror`, and calls `reader.abort()` in `onBeforeUnmount`.
- All `setTimeout`, `setInterval`, and `window`/`document` listeners are cleared in `onBeforeUnmount`.
- Views reading `route.query` on mount also watch `route.query` for same-route navigation updates.

### D. Localization, Printing & Accessibility
- Every new UI string and backend `error_code` exists identically across `src/locales/en.ts`, `src/locales/et.ts`, and `src/locales/ru.ts`.
- Literal `@` in `vue-i18n` messages is escaped as `{'@'}`.
- Printable views hide `AppLayout` chrome (`print:hidden`) and avoid trailing blank pages (`last:print:break-after-auto`).
- Modals close on `Escape` and clean up listeners on unmount.

### E. Test Honesty & Backlog Truthfulness
- Custom encoders/decoders (QR, CSV, Base32) have structural/round-trip tests.
- New screens have component or integration tests covering state transitions and negative statuses (`400`/`403`/`404`/`422`/`429`).
- Backlog acceptance checkboxes in `docs/backlog/` are only checked if both behavior and tests genuinely exist and pass.

### F. Mandatory Verification Gates
Run (do not skip) and record exact results:
- `npm run lint` (`eslint .` + `vue-tsc --noEmit` + `check:openapi`)
- `npm run test`
- `npm run build`

## 3. Audit Report Format

Present the audit report clearly with:
1. **Verdict**: `APPROVE`, `APPROVE WITH MINOR COMMENTS`, or `CHANGES REQUESTED`.
2. **Gate Results**: Exact pass/fail status and scope for `lint`, `test`, and `build`.
3. **Findings** (grouped by `Critical`, `High`, `Medium`, `Low`):
   - `file:line` reference
   - Violated invariant or failure scenario
   - Concrete remediation
4. **Checklist Summary**: Brief pass/fail/N-A status across sections A–E.

## 4. Re-Audit Loop After Fixes (Pre-Commit / Pre-Merge Gate)

1. If an audit verdict is `CHANGES REQUESTED` (or fixes are applied after `APPROVE WITH MINOR COMMENTS`), the fix commit/PR **MUST NOT** be treated as approved until a **follow-up independent re-audit** completes on the fixed code (prefer running the re-audit before committing fix changes, or immediately re-auditing the fix commit before pushing/merging).
2. During a re-audit:
   - Inspect all modified/fixed files and verify each prior finding is resolved cleanly without introducing regressions, missing declarations, or partial fixes.
   - Re-run all mandatory verification gates (`npm run lint`, `npm run test`, `npm run build`) on the exact post-fix tree and verify zero failures.
   - Emit an updated verdict (`APPROVE`, `APPROVE WITH MINOR COMMENTS`, or `CHANGES REQUESTED`). Repeat the fix → re-audit cycle until `APPROVE` before final commit/merge.
