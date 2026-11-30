# 2026-11-30: AI layer and translation of user content (epic E15)

A record of a planning session with the coding agent (Claude Code CLI). Documentation only. The
design is in docs/epics/E15_AI_TRANSLATION.md.

## 1. How we got here
- The frontend team wrote research notes on translating user content: the interface is already
  in three languages (`en`, `et`, `ru`), but posts, comments, issue reports and polls stay in the
  language they were written in. A website translator widget was ruled out there (the strict
  Content Security Policy, the whole page sent to a third party, and it breaks the Vue DOM).
- The owner asked for an analysis of the integration, with security first: the server must never
  become a free "translation proxy" for arbitrary texts.

## 2. Which provider
- **Asked:** the owner proposed "Google Nano over an API" as the cheapest option.
- **Found:** Gemini Nano runs on devices only (Chrome, Android) and has no server API. The
  cheapest server models of Google are the Gemini Flash-Lite ones: by third-party price lists of
  November 2026 about $0.2-1 per million characters translated, against $10-20 for classic
  machine translation APIs.
- **Decided:** Gemini Flash-Lite. Vertex AI with a pinned EU region where the region matters (a
  hosting company's data processing agreement names it); a Google AI Studio key, restricted to the
  server's IP, is the simpler option for an association that installs the platform itself.

## 3. Not a proxy
- **Proposed by the agent and accepted:** no endpoint accepts text; the request names a record
  the caller may read and the server loads it through the owning module; own content is refused;
  quotas per user and per installation are charged before the call; the answer is checked
  (placeholders for links and contacts, the same numbers, the same keys, a sane length) because a
  model can be told by the text to write something else; the client shows plain text only.
- **The point of the quotas:** the "write, translate, delete" pattern cannot be prevented (a
  resident may write anything), so it is bounded: the worst case costs cents per month and is
  visible to the building.

## 4. What and how
- **Decided:** on a click only; into the language of the interface only, without a picker; a
  shared cache so a notice translated once is free for the others; off by default (the server's
  provider and the chairman's setting).
- **Decided:** no translation on publishing, not even of official notices: the cache already
  makes the second reader free.
- **Decided:** the instruction to the model is in English (fewer tokens), one for every target
  language, kept in code.
- **The language of the interface** lives in the client only (the profile's `locale` is the
  language of notifications), so the server checks only that the target is one of the three; a
  strict check would add no protection, the user can switch the interface at will.

## 5. Keys when one server runs several installations
- **Asked:** should every installation get its own provider key?
- **Advised and decided:** no. A provider key has no spending cap of its own (only a project
  has), and a key inside an installation is raw access to the model with any prompt, exactly the
  proxy we want to avoid. Instead one key stays in a gateway on the server, and the installations
  get tokens that only allow the gateway's narrow capabilities. The public project gets a
  provider plugin for such a gateway and a page with its protocol; the gateway is not part of it.

## 6. An AI layer, not only a translation
- **Asked by the owner:** the platform will use the model for more later, for example reading
  text on a photo; plan the translation so that other capabilities plug in easily.
- **Decided:** three layers. Feature modules know their task (sources, cache, checks). Module
  `ai` knows what every capability shares (switches, quotas in the capability's own unit,
  concurrency, error codes, counters). A provider plugin knows the provider. Each capability is a
  narrow typed contract; there is no general "complete this prompt" method anywhere, which keeps
  the rule against a proxy in the architecture itself. E6 (reading a meter from a photo) is the
  next candidate; its answer would be a suggested value the resident confirms.

## 7. Order
- **Decided:** the epic goes before the remaining rollout tasks; there are no real associations
  yet. Backups (E13 R6) stay required before the first one.
