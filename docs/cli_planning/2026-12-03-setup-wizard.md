# 2026-12-03: The setup wizard in the app (epic E13, task R7)

A record of a planning session with the coding agent (Claude Code CLI). Documentation only. The
design is in docs/epics/E13_ROLLOUT.md section 6a, "The setup wizard (R7)"; the contract in
docs/API.md section 1, "Setting up the building in the app".

## 1. How we got here
- The test installation internal-dev was installed from scratch as a simulated production
  association: real mode, an invented address the register does not know, e-mail through a
  testing mailbox. It worked; the first chairman signed in and found an empty building that only
  the server administrator could fill, with two commands inside the container.
- The owner picked R7 next, ahead of the private orchestrator, together with a few security
  fixes and the planning of a change of owner (B-10).

## 2. Questions and the owner's answers
1. **Where does the draft live?** The agent proposed the browser (the core already takes a full
   list in one transaction) or a draft on the server (continue on another device). Owner: the
   browser.
2. **A spreadsheet in the wizard?** The agent proposed downloading the template and uploading it
   again. The owner suggested listing the column names instead of a file to download, and then
   asked whether the CSV would go through the command line, which would be unacceptable. The
   agent explained that the file is picked in the browser and sent to an endpoint; the commands
   are only the administrator's spare path. Owner: the upload in the browser, inside the wizard.
   The agent kept an optional "download the draft" next to the column list, because a register
   draft saves typing the apartments' numbers, areas and floors.
3. **Who?** The chairman only.
4. **Phone or computer?** The first setup only on a computer.
5. **Only the first filling?** Yes; later changes are R8.
6. **The installer's next steps** point to the app instead of the commands: yes.
7. **The register's daily quota** stays as it is: the wizard uses the existing register
   endpoints, and the draft only reads the stored block. (A technical point the agent explained;
   nothing to decide.)
8. **Parking spaces and garages:** the wizard asks for their number and drafts them `1` to `N`.

## 3. What the agent found in the code
- The core (`src/app/filling/`) is pure where it matters: the layout check, the draft, the
  template reader and the one-transaction writer are reusable as they are.
- Its problems were English sentences without codes; the endpoints need stable codes so the
  frontend can show them in the chairman's language. The codes are added next to the text, and
  the commands print exactly what they printed before.
- The register helpers were private to the command; they move into a shared function that reads
  the stored block only (the command's re-fetch by a building code stays in the command).
- Nothing told a client that a building still needs setting up; `GET /setup` adds that signal.

## 4. Decided
- Endpoints under `/api/v1/setup`: the state, a draft (also as the template file), reading an
  uploaded file, a check, and apply; every request after the state needs the setup open.
- Rows travel as text cells by column, as in the CSV, so a number is never a float.
- Built in one branch: the contract, a refactoring of the core (codes, the shared register
  helper; no change of behaviour), then the endpoints and the installer's text.
