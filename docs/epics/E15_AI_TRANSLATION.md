# E15. AI layer and translation of user content

- **Phase:** 2. **Status:** designed with the owner (2026-11-30); tasks T0-T2 in one pull request,
  the gateway provider (T3) after it; the chat (T4) dropped by the owner (2026-12-04). **Epic issue:**
  [#216](https://github.com/Chemoday/apartment-association-platform/issues/216). Planning
  record: docs/cli_planning/2026-11-30-ai-translation.md.
- **Goal:** a resident who does not read the language of a notice, a forum topic, an issue report
  or a poll presses "Translate" and reads it in the language of their interface. In Estonia a
  board often writes in Estonian while part of the building reads Russian, and the reverse.
- **And a foundation:** the translation is the first *capability* of a small AI layer, so the
  next ones (first E6, reading a meter from a photo) are added as plugins without another
  design of quotas, switches and providers.

This page is the design. Each task writes its part of the binding contract (docs/SCHEMA.md,
docs/API.md, docs/ARCHITECTURE.md, docs/FRONTEND_GUIDE.md, docs/DEPLOYMENT.md) in its first
commit; where they differ, the contract wins.

## 1. Owner decisions (2026-11-30)

- **On a click, never automatically.** The resident presses "Translate" next to a text; there is
  no translation of a whole feed and no translation on publishing. A translation is cached and
  shared: when one resident has translated a notice, the others get it from the cache.
- **Only into the language of the interface.** There is no language picker: the target is the
  language the resident chose for the interface. "Show original" switches back.
- **Off by default, twice.** The server has no AI provider until the operator enables a plugin
  with a key; a building has no translation until the chairman turns on the setting
  `translation.enabled`. The chairman's screen says that texts are then sent to the provider.
- **Never a translation proxy.** Nobody can send the server an arbitrary text to translate: the
  request names a record the caller may read, and the server reads its text itself. A resident
  never translates their own text. Quotas per resident and per installation bound what anyone can
  spend (section 2).
- **Provider: Google Gemini (Flash-Lite class).** "Gemini Nano" runs on devices only and has no
  server API. The plugin `common.ai_google` speaks to the Gemini API with an API key (Google AI
  Studio) or to Vertex AI, with an API key (express mode) or a service account, in the location
  the operator sets (an EU region where the model is offered, else `global`). The operator (a
  self-hosted association, or a hosting company) brings the key and its costs; the project does
  not provide one.
- **The instruction to the model is in English** (shorter, fewer tokens), one for every target
  language, kept in code with a `prompt_version`. Nobody configures a prompt.
- **One installation may serve its key to several installations on the same server through a
  gateway** (provider `common.ai_gateway`, task T3): the key stays in the gateway, the
  installations get tokens that only allow the capabilities of the gateway's protocol. The
  gateway itself is not part of this project.
- **First translatable content:** posts of every type (emergencies and official notices first)
  and their comments, issue reports, polls (title, description, questions, options). Later:
  maintenance notes and document titles. **The building chat is not translated** (owner,
  2026-12-04: task T4 dropped; its messages live two hours and are short).

## 2. Threats and the rules against them

| # | Threat | Rule |
| :-- | :-- | :-- |
| 1 | Arbitrary text sent for translation (a free translator) | No endpoint accepts text. `POST /api/v1/translations` takes `{entity_type, entity_id, target_locale}`; the server loads the text. |
| 2 | Translating what the caller may not read (a board topic, someone else's board thread, a draft poll) by its id | The text comes from the owning module's own read method, with the same visibility as its `GET`. Unknown and not visible are the same `404`. A hidden comment has no text to translate. |
| 3 | "Write, translate, delete" (the server as a proxy) | Own content is refused (`403 OWN_CONTENT`). A second account needs an invitation or a join code from the chairman, and a post is seen by the whole building. Quotas per resident (calls per hour, characters per day) and per installation (characters per month) are charged **before** the call, so a failing call still counts. A resident at the daily limit every day spends at most what the monthly quota of the installation allows (cents at Flash-Lite prices). |
| 4 | Edits to bypass the cache | A new text is a new translation and costs quota. |
| 5 | Prompt injection: the text tells the model to write something else (a phishing link, "no outage", other numbers) | The text is sent as JSON data next to a fixed instruction, the answer must match a JSON schema with the same keys, and the module checks it: no empty field, length within 0.3-3x of the source (a field from 20 characters, and the whole text once it differs by 20 characters or more, so a short text may grow a little; a known residual: a text of a few characters may come back with a short added sentence, which the other checks catch only when it holds a number, link or contact), the same placeholders, no link or contact added, the same numbers. Links, e-mail addresses and phone numbers are replaced by placeholders before the call, so the model can neither see nor change them. A failed check is `503 AI_UNAVAILABLE` and is not cached. The client shows the result as plain text, marked as a machine translation, with "Show original". |
| 6 | Personal data in the text reaches the provider | E-mail addresses, phone numbers, IBANs, personal codes and links are masked (rule 5). Names in free text cannot be masked reliably; the chairman's screen says that texts are sent to the provider, and the association's privacy notice names it. Only paid terms (no training on the data, a data processing addendum). Where the text is processed is the operator's choice of location: `global` by the owner's decision (Google decides), or an EU region where the model is offered (section 10). |
| 7 | Text in logs, spans or errors | Never: neither the source, nor the translation, nor the provider's answer. Logs carry codes and counts only. |
| 8 | A leaked key | The key lives in `.env` like the other secrets, is sent in a header (never `?key=` in a URL), is never logged. The operator's documented limits: a project only for this, a budget alert and a lowered requests-per-minute quota (a budget does not stop spending, a quota does); an AI Studio key restricted to the server's IP and the one API. With a gateway the installations hold no key at all. |
| 9 | A slow provider holds the server | One deadline for the whole call, at most `AI_MAX_CONCURRENT_CALLS` calls at a time per installation, no database transaction open during the call. |

## 3. The AI layer

Three layers, one direction: a feature module knows its task, module `ai` knows what every
capability shares, a plugin knows the provider.

```text
 translation (T2): sources, cache, masking,      ai: AiGate                         plugins
   checks of the answer                   ──►     - enabled? (server, plugin)  ──►    common.ai_google
 meters (E6, later): photo -> a suggested         - quotas in units, charged          (Gemini API key
   value the resident confirms            ──►       before the call                    or Vertex AI)
                                                  - concurrency, deadline             common.ai_gateway (T3)
                                                  - error codes, counters
```

- **Capabilities** are narrow typed contracts in `src/plugins/registry.py`, next to the
  notification channels and the register providers. The translation is
  `TextTranslation.translate(fields, target_locale) -> TranslationResult`; E6 will add its own
  (for example `MeterPhotoReading.read_meter(image, resource, unit) -> MeterGuess`). Every result
  carries `AiUsage` (units, tokens in and out, model, prompt version).
- **There is no general "complete this prompt" method anywhere**: not in a protocol, a plugin, a
  gateway or the API. Each capability is a concrete task with its instruction in code, its answer
  schema and its checks. This is the rule against a proxy, at the level of the architecture.
- **One AI provider plugin at a time** (the loader refuses two). It declares the capabilities it
  offers; the registry keeps them by capability, so routing one capability to another provider
  can later become configuration. It is not built now.
- **Module `ai`** (public service `AiGate`, tables `ai_*`): whether a capability is available on the
  server (a plugin offers it and its switch `AI_<CAPABILITY>_ENABLED` is on); the quotas, counted in
  the capability's own unit (characters for the translation, images for E6) per user per hour and
  per UTC day, and per installation per UTC month (that limit optional), charged with an atomic
  upsert and committed before the call, like the register quota (S-10); a semaphore of concurrent
  calls; one set of error codes (`429 RATE_LIMITED` with `reason` and `capability`, `503 AI_UNAVAILABLE`);
  counters by capability and result. The feature module gives `AiGate` its limits;
  the chairman's switch of a building is the feature module's own building setting.
- **Shared text helpers** (masking placeholders, the number check) live in `src/core/`, so the
  next text capability takes them ready.
- **Rules for every capability** (in docs/ARCHITECTURE.md): its input is only something already
  stored that the caller may read, never text or a file sent "for the AI"; a narrow task with an
  answer schema and checks; a quota in its unit, charged before the call; off by default, turned
  on by the chairman; the answer is a suggestion or a translation, never an action taken for a
  person without their confirmation; no input, output or provider answer in logs.

## 4. The translation (module `translation`)

- **Sources:** a table keyed by `entity_type` (`POST`, `COMMENT`, `ISSUE`, `POLL`), each entry
  calling the owning module's public read method, which applies that module's visibility and
  returns the text and whether it is the caller's own. A test checks that every member of the
  enum has a source. The modules of the content do not know the translation.
- **Fields:** a post `title` and `body`; a comment `body`; an issue `title` and `description`; a
  poll `title`, `description`, each question's `text` and each option's `value`.
- **Before the call:** refuse own content; refuse a text with fewer than 4 characters or no letter
  (`422 NOTHING_TO_TRANSLATE`) or longer than `AI_TRANSLATION_MAX_CHARS` in total
  (`422 TEXT_TOO_LONG`); if the source is clearly in the target language (Cyrillic for `ru`),
  answer `same_language: true` without a call.
- **Cache** `trans_cache`: one row per entity, target language, SHA-256 of the source fields and
  prompt version. Every read loads the source first (visibility, current hash), so a cached row is
  never served to someone who may not read the source, nor after an edit. A new translation of an
  entity deletes its rows with an older hash; a loop deletes rows older than
  `AI_TRANSLATION_CACHE_DAYS` (30), so text edited away does not stay in the cache longer than
  that. **Single flight:** residents who press "Translate" on a new notice at the same moment
  cause one call: the later requests wait in the process for the first one and read its row (an
  installation is one process; no database lock is held during the call).
- **After the call:** the checks of section 2 (rule 5), then the placeholders are restored, the
  row is stored, the answer returned.
- **Building setting** `translation.enabled` (BOOLEAN, default `false`), declared by the module.
  `GET /api/v1/translations` tells every signed-in user whether the translation is available
  (server and building), so the client shows or hides the button.

## 5. Providers and server settings

- `common.ai_google`: the Gemini API (`AI_GOOGLE_API_KEY`, sent as `x-goog-api-key`), Vertex AI with
  an API key (the key with `AI_GOOGLE_VERTEX_PROJECT` and `AI_GOOGLE_VERTEX_LOCATION`), or Vertex AI
  with a service account (`AI_GOOGLE_VERTEX_CREDENTIALS_B64`, the key as base64, so the read-only
  container needs no mounted file; the plugin signs its own token request with the project's
  existing `pyjwt` and `cryptography`). Exactly one way must be configured, or the app does not
  start. `temperature` 0, the answer as JSON with a schema, thinking off (2.x) or minimal (3.x),
  `maxOutputTokens` bounded by the input. Outbound calls through `src/plugins/outbound.py` (only the
  provider's hosts, https, no redirects, one deadline, a capped answer, no text in errors).
- `common.ai_gateway` (T3): `AI_GATEWAY_URL`, `AI_GATEWAY_TOKEN`; the "AI gateway protocol v1"
  page describes one narrow endpoint per capability (`POST /v1/translate`), never a prompt.
- Translation settings: `AI_TRANSLATION_ENABLED` (`true`; the server's switch),
  `AI_TRANSLATION_MODEL` (`gemini-3.5-flash-lite`: measured with the express mode key on 2026-11-30,
  the 2.x models were retired and 3.5 translated better than 3.1), `AI_TRANSLATION_MAX_CHARS`
  (12 000 per request), `AI_TRANSLATION_USER_CALLS_PER_HOUR` (30),
  `AI_TRANSLATION_USER_CHARS_PER_DAY` (20 000), `AI_TRANSLATION_CHARS_PER_MONTH` (`0`: no limit by
  default, owner 2026-11-30; a hosting sets it per package; the usage is counted either way),
  `AI_TRANSLATION_CACHE_DAYS` (30); shared: `AI_MAX_CONCURRENT_CALLS` (4), `AI_TIMEOUT_SECONDS`
  (20).
- **Cost** (third-party price lists of November 2026, to check): Flash-Lite costs about $0.2-1
  per million characters translated. A building of 60 apartments translates about 6 000 characters
  a month by an estimate (each text once per language, the cache serves the others), so a limit
  of 300 000 characters set by a hosting costs at most a few tens of cents.

## 6. Privacy

- The association is the controller; the provider is a processor (or a sub-processor of a
  hosting company). Only paid terms of the provider; with Vertex AI an EU region where the model
  is offered, or `global` (the owner's choice for now: the 3.x Flash-Lite models answer only
  there, section 10).
- The chairman turns the translation on knowing that texts are sent to the provider: the help
  text of the setting says so. The association names the provider in its own privacy notice;
  the platform's template notice (epic E13 R4c) covers join requests only, which are never
  translated, so it does not change.
- Only the translatable fields are sent, masked; never names of authors, apartment numbers or
  badges. The provider gets no user id.
- Cached translations are resident content like their sources: never logged, deleted by age and
  on edits (section 4).

## 7. Tasks and pull requests

- PR 1: the layer and the translation
  - T0 this page, the planning record and the contract (docs only)
  - T1 the AI layer: module `ai` (`AiGate`, migration of the `ai_*` tables, settings), the
    capability contracts, the shared text helpers, `common.ai_google` (both transports),
    `post_json` in the outbound helper
  - T2 the translation: module `translation` (cache, sources in `communication`, `issues` and
    `governance`, checks, the loop, the building setting, the API)
- PR 2: T3 the gateway provider `common.ai_gateway` and the protocol page
- ~~PR 3: T4 the chat~~ dropped by the owner (2026-12-04): the chat stays untranslated, so
  docs/ARCHITECTURE.md section 12 keeps no translation cache next to `chat_messages`.

## 8. Frontend work (notes for the handoff)

PR 1:
- `GET /api/v1/translations` once per session and after the language changes: show "Translate"
  only when `available` is true; never on the caller's own content (`is_mine` / `mine`).
- `POST /api/v1/translations` with `target_locale` = the interface language; no picker.
- Show the result as plain text only (no `v-html`, no Markdown), with a "Machine translation"
  mark and "Show original". Keep it per entity and `content_version`; drop it when the entity's
  `edited_at` changes or the language changes; cancel requests on a change of route or language
  (`AbortController`).
- Errors: `403 OWN_CONTENT`, `403 TRANSLATION_DISABLED`, `404 SOURCE_NOT_FOUND`,
  `422 NOTHING_TO_TRANSLATE`, `422 TEXT_TOO_LONG`, `429 RATE_LIMITED` (`reason`,
  `retry_after_seconds`), `503 AI_UNAVAILABLE`; texts in three languages.
- The chairman's settings screen gets `translation.enabled` with a line that texts are sent to the
  provider.

## 9. Not now

- A language picker, translation of a whole thread at once, translation on publishing.
- A second provider, routing by capability, a self-hosted translation engine.
- E6 (meter photos): designed on its own, on this layer.

## 10. To check when implementing

- Checked on 2026-11-30 with an express mode key (project of Google AI Studio): the 2.x models
  are gone; `gemini-3.1-flash-lite` and `gemini-3.5-flash-lite` answer on `global` only (the
  regional EU endpoints answer `404`, also for `gemini-2.5-flash`); no thought tokens with
  `thinkingLevel` `MINIMAL`; a notice of two fields costs about 340 tokens in and 70 out (about
  $0.0003). Open: whether a regular Vertex AI project with billing gets the models in an EU
  region; retention for abuse monitoring; the retirement date of 3.5 Flash-Lite.
- **Decided by the owner (2026-11-30):** the location `global` is accepted: Google, the provider
  the associations trust, decides where a translation is processed; no EU region is required.
  The provider project runs with billing (Vertex AI does not run without it), so its paid terms
  apply. The model stays `gemini-3.5-flash-lite`: it translated well in the live check, and 2.5
  Flash-Lite is no longer offered on Vertex AI.
- Whether an AI Studio key can be restricted to an IP address for the Gemini API.
