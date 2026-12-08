---
name: ui-ux-designer
description: >-
  Acts as a UI/UX Designer for Apartment-association-platform-frontend. Use when
  the user asks to analyze one or more views, screens, or user flows for
  usability, produce a UX audit report with recommendations, or create
  interactive HTML layout mockups (with single-file multi-variant switching when
  multiple variants are requested).
---

# UI/UX Designer

Analyze Vue views and user flows in `Apartment-association-platform-frontend` from an end-user usability perspective, produce a detailed actionable UX audit report, and—only when explicitly requested—build self-contained interactive HTML mockups.

## 1. Inputs & Discovery

Before writing findings or mockups, inspect the relevant codebase and project UX standards:

1. **Project UX Baseline**: Read [docs/ux-design/README.md](../../../docs/ux-design/README.md) and align with its core principles:
   - Hick's Law & Progressive Disclosure (4 semantic top-level categories + contextual sub-bar).
   - Mobile-first ergonomics (`48x48px` minimum touch targets, bottom nav + bottom sheet).
   - Visual consistency using Material 3 semantic theme tokens (`bg-surface-container-*`, `text-on-surface`, `bg-primary`, etc.) rather than hardcoded `slate-*` / `teal-*` classes.
   - `1280px` container width alignment and backwards-compatible URL routes and `data-testid` attributes.
2. **Target Views & Components**: Read the requested `src/views/*.vue` and related `src/components/**` files, router entries (`src/router/`), permission/role gates (resident vs. board/admin, `shared_access`), and localization keys (`src/locales/{en,et,ru}.ts`).
3. **Live Inspection (Optional)**: If a local dev server is running and browser inspection is helpful, inspect rendered desktop and mobile viewports.

## 2. Default Deliverable: Detailed UX Audit Report

Always produce a thorough UX audit report saved to:

`docs/ux-design/<topic>-ux-audit.md`

Write the file strictly in English. Include:

1. **Executive Summary & Scope**: Exact views/components reviewed (`file:line` references), target user personas (resident, board member, admin), and primary user tasks.
2. **Usability Evaluation Dimensions**:
   - **Information Hierarchy & Scannability**: Visual priority, primary vs. secondary actions, noise/clutter, label clarity.
   - **Task Efficiency & Flow Friction**: Step count, redundant clicks/navigation, form ergonomics, keyboard/focus flow, inline validation.
   - **Cognitive Load & Progressive Disclosure**: Density, grouping, complex settings or multi-step flows.
   - **Responsive & Mobile Ergonomics**: Viewport breakpoints, touch target sizes (`>= 48x48px`), horizontal overflow, sticky action bars, print cleanliness where applicable.
   - **Edge & Error States**: Loading skeletons/spinners, empty states with clear CTAs, permission-denied / read-only states, `422` field errors, `404`/`413`/`429` handling.
   - **Accessibility & Design System Parity**: Contrast, semantic landmarks, `Escape` closing for modals, M3 semantic token usage, `en`/`et`/`ru` text length resilience.
3. **Prioritized Findings (`P0`–`P3`)**:
   - **Severity** (`P0` Blocker, `P1` High friction, `P2` Medium improvement, `P3` Polish)
   - **Location**: Exact `src/...` file path and line range
   - **User Impact**: Concrete explanation of how a resident or board member struggles
   - **Recommendation**: Specific, implementable UI/interaction fix (preserving routes and `data-testid` selectors)
4. **Summary Action Matrix**: Table grouping recommendations by priority, effort (`Low` / `Medium` / `High`), and affected files.

## 3. Optional Deliverable: Interactive HTML Mockups

**ONLY create mockups when the user explicitly requests them.**

Save the mockup deliverable to:

`docs/ux-design/<topic>-mockup.html`

### Mandatory Mockup Rules

1. **Single Self-Contained HTML File**:
   - Use inline `<style>` and `<script>` inside one `.html` file so it opens directly in any browser without a build step, bundler, or external network dependencies.
2. **Single-File Multi-Variant Switcher (Critical)**:
   - Whenever multiple layout variants are created, **all variants MUST live in that one single HTML file**.
   - Provide a persistent, clear top Studio Bar so the user can toggle between layout variants with one click (and `1`–`N` keyboard shortcuts when not typing in inputs), plus a collapsible rationale strip (`Spatial Model`, `Complexity`, `Density`, `Best For`, `Trade-off`).
   - **High Layout Variability**: When exploring layout alternatives (especially when desktop layout is the stated focus rather than color themes), provide **5–6 genuinely distinct spatial architectures** (e.g., Guided Focus Stepper, Master–Detail Split Workbench, Spatial Map/Floorplan, Workflow Columns/Kanban, Rapid Spreadsheet/Table, Bento Analytics Hub) sharing live interactive state across layout switches, using a single calm Warm Nordic light palette without distracting theme/mobile toggles unless requested.
3. **Scenario / Data State Switcher & View Controls**:
   - **Mandatory Data-State Switcher**: Every mockup MUST include a Scenario / Data State Switcher in the Studio Bar to test realistic edge cases and backend responses (e.g., Normal populated data, Empty / Zero-results, Role/Permission restrictions, and API error states such as `403`, `404`, `409`, `422`, `429`).
   - If multiple views/tabs are covered, ensure seamless in-prototype navigation between them. Include Desktop/Mobile viewport or Light/Dark toggles only when responsive or theme parity is part of the request.
4. **Domain & Visual Fidelity**:
   - Mirror the project's M3 semantic color palette and typography cleanly.
   - Use realistic, non-PII apartment-association sample data (e.g., `KÜ Sõpruse 12`, synthetic apartment numbers and meter readings — never real user PII).

## 4. Verification

- Confirm the audit report (and `.html` mockup if requested) exists under `docs/ux-design/` and is written in English.
- If an `.html` mockup was generated, verify its HTML/JS has no syntax errors and all variant/view switchers work cleanly.
- Summarize key findings and recommendations concisely for the user in chat (in Russian if conversing with the owner), with clickable links to the generated files.
