---
name: git-ops
description: >-
  Safe git commit and push workflow for Apartment-association-platform-frontend
  and cross-repo task handoffs in the parent home-depot-workspace repository,
  using GITHUB_HOME_DEPOT_TOKEN strictly within authorized repositories.
---

# Git Operations (`git-ops`)

Use this skill whenever committing or pushing changes from `Apartment-association-platform-frontend` (`frontend/`) or pushing frontend-created task/status updates in the parent workspace repository (`..`).

## 1. Repository & Token Scope Boundaries

- **Authorized token:** `GITHUB_HOME_DEPOT_TOKEN` stored in WSL `~/.bashrc`.
- **Allowed repositories ONLY:**
  - `frontend/` -> `https://github.com/Chemoday/Apartment-association-platform-frontend.git`
  - `..` (parent workspace root, ONLY when pushing frontend-owned task/status files such as `tasks/backend/*`) -> `https://github.com/Chemoday/home-depot-workspace.git`
- **NEVER** use `GITHUB_HOME_DEPOT_TOKEN` to commit or push to `../backend`, `../orchestrator`, `../billing`, or any other repository.
- **NEVER** print, echo, log, write to disk, save into `.git/config`, or embed `GITHUB_HOME_DEPOT_TOKEN` into a git remote URL.
- **NEVER** force-push (`--force`, `--force-with-lease` on shared branches), delete repositories, or delete remote branches you did not create.
- Respect `../ops/PAUSE`: if `../ops/PAUSE` exists, stop all operations immediately.

## 2. Repository-Specific Commit Rules

### A. Frontend Repository (`frontend/`)
- Standard Conventional Commits (`feat(scope): ...`, `fix(scope): ...`, `chore(scope): ...`) — **no** `[front]` bracket tag.
- Keep `docs/ux-design/*` or temporary scratch files excluded unless explicitly requested.
- Before committing/pushing application code changes:
  1. Pass `npm run lint` (`eslint .` + `vue-tsc --noEmit` + `check:openapi`), `npm run test`, and `npm run build`.
  2. Complete the `independent-cto-audit` pre-commit/re-audit loop (`APPROVE`).

### B. Parent Workspace Repository (`..` / `home-depot-workspace`)
- Governed by `../AGENTS.md` (Section 3.7) and `../decisions/0005-commit-tags-in-the-root.md`:
  - Commit ONLY root-owned workspace files (`tasks/*`, etc.) — **never** commit files from `frontend/`, `backend/`, `orchestrator/`, or secrets.
  - **Mandatory commit subject prefix:** every commit subject in the root repository **MUST** start with `[front] ` (e.g. `[front] tasks(backend): request emergency services endpoint`). The root `scripts/hooks/commit-msg` hook rejects commits missing a valid tag.
  - Check `git -C .. status --short` first and stage only the explicit files you authored.
  - Only push `..` when explicitly appropriate or requested for a root task handoff.

## 3. Non-Interactive Push Pattern (Windows PowerShell -> WSL)

WSL non-interactive `bash -c` skips `~/.bashrc`, and piping directly from PowerShell injects a UTF-8 BOM. Encode the command in base64 and run inside interactive `wsl bash -i`:

```powershell
$cmd = 'cd /home/chemoday/projects/Github/home_depot/frontend && export GITHUB_HOME_DEPOT_TOKEN && test -n "$GITHUB_HOME_DEPOT_TOKEN" && B=$(printf "x-access-token:%s" "$GITHUB_HOME_DEPOT_TOKEN" | base64 -w0) && timeout 25s env GIT_TERMINAL_PROMPT=0 git -c "http.https://github.com/.extraheader=Authorization: Basic $B" push -u origin <branch>'
$b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($cmd))
wsl bash -ic ('eval $(echo ' + $b64 + ' | base64 -d)')
```

Replace `/frontend` with the parent directory (`/home/chemoday/projects/Github/home_depot`) only when committing/pushing root workspace task files under Section 2.B rules.
