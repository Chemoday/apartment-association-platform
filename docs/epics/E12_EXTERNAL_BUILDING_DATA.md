# E12. External building data providers

- **Phase:** 2-3. **Status:** designed on 2026-11-14, documentation only (task X0
  [#139](https://github.com/Chemoday/apartment-association-platform/issues/139)); epic
  [#140](https://github.com/Chemoday/apartment-association-platform/issues/140). Planning record:
  docs/cli_planning/2026-11-14-external-building-data.md.
- **Goal:** facts about the building (a *building passport*) and the legal calendar of the
  association are filled from open public registers through country plugins, so that the board
  does not type what a state register already knows. Without a plugin, or while a register is
  down, everything works as today.
- **Country pages:** [docs/external_providers/](../external_providers/README.md), one folder per
  country.
- **Related:** the building template and the setup wizard (E13 R3 and R7, section 6a; the
  apartment list proposal of X3 feeds both), the text-only building passport groundwork of E8 and
  the equipment of E10 part B, elections of the board
  (docs/BACKLOG.md B-9), several buildings per association (B-1), notifications (E1).

This page is the design. Each task writes its part of the binding contract (docs/SCHEMA.md,
docs/API.md, docs/ARCHITECTURE.md, docs/FRONTEND_GUIDE.md) in its first commit; where they differ,
the contract wins.

## 1. How this epic is organised

The epic is a long-lived umbrella with two parts:

- **Core phases** (section 4) are written once for every country. They are finite and are ticked
  off in the epic issue. Estonia is the first country that goes through them.
- **Countries** (section 5) are added over time. Estonia, the first country, is delivered by the
  core phases X1-X5 themselves. Every later country gets its own issue, its pages under
  `docs/external_providers/{country_code}/` and its pull requests, all linked to the epic issue.

The epic issue is closed when the core phases are done and no country is in progress. A new
country later reopens it.

## 2. Owner decisions (2026-11-14)

- **Two directions are taken:** the building passport (facts about the building and its
  apartments) and the legal calendar of the association (board mandates, the annual report).
- **Live local events are not taken for now:** planned outages of electricity, water or heating,
  weather warnings and road works would need many external providers per country.
- **The response is unchanged without a plugin:** the building response gets an optional block
  `registry_facts`, `null` when no provider is enabled or nothing has been fetched yet.
  `registry_facts` holds facts about the building only, never about persons, so it is visible to
  every user of the building like the rest of `GET /api/v1/property/building` (docs/API.md: "no
  people in the payload"). The legal calendar (X4) is a separate, board-only resource. Not to be
  confused with the existing `registry_code`, the association's code in the business register.
- **Phases do not depend on the country:** they are described once; a country only adds its
  provider and its pages.
- **Open:** who holds the access to a register that needs a contract (section 7).

## 2a. Owner decisions (2026-11-15)

- **A country block, no common layer yet.** `registry_facts` is the block of the building's
  country: `{"country_code": "EE", "schema": "ee/1", ...}`, an OpenAPI `oneOf` by country. The
  client knows the building's country and renders the block with a view made for that country,
  with its own translations. Fields shared by every country are extracted only once two or three
  countries are verified, from what they really return, not from desk research.
- **The core takes only what a core feature needs,** through small optional methods of the
  provider, added together with the feature: the apartment list for the setup wizard (X3), the
  validity of an energy certificate for a reminder (X2). A country without the data answers
  "none". The DTOs of these methods are the only cross-country shape.
- **Typed per country.** Each country block (`ee/1`) is a typed DTO that its provider returns
  and the core stores and serialises; it is defined with the plugin contracts
  (`src/plugins/registry.py`, or a per-country schema module the registry exposes), so the
  plugin-DTO rule of docs/ARCHITECTURE.md holds and the OpenAPI `oneOf` has a model per
  country.
- **No research of every country in advance.** A country is checked live when it is taken up
  (the rules of docs/external_providers/README.md).
- **Everyone in the building sees the building passport** once the chairman has accepted it,
  the register's apartments and their areas included: public register data about the building,
  without people. This is on purpose different from the app's own apartment list with areas
  (`GET /api/v1/property/apartments`, chairman and board only, docs/API.md section 1): the
  register's `units` are never joined with memberships, residents or the app's apartments in
  this payload. The contract commit of X1/X2 repeats this next to "no people in the payload" in
  docs/API.md.
- The `schema` value (`ee/1`) changes with an incompatible change of a block, so a client can
  tell versions apart.

## 3. Principles

- **Optional and non-blocking.** A provider is a plugin enabled by configuration
  (`ENABLED_PLUGINS`, docs/ARCHITECTURE.md). Its failure, a timeout or a changed format never
  blocks a request, the start of the instance or any flow; the data simply stays as it was.
- **Plugins stay plugins.** As every plugin, a provider receives and returns plain DTOs defined in
  `src/plugins/registry.py` and has no database access. The core decides what is stored and
  shown.
- **No personal data comes in.** Personal ID codes and birth dates are never stored. Person
  fields of a source (for example who ordered an energy certificate, or the expert who issued it)
  are dropped at the plugin boundary: the DTOs have no field for them. The only exception is the
  board of the association in the legal calendar (X4): names, roles and mandate dates, shown to
  the board only and never matched to app users automatically. It is a new exception to the
  zero-PII guardrail: the contract commit of X4 adds it to AGENTS.md (section 3) and
  docs/VISION.md, with its purpose (the legal calendar), legal basis (public register data) and
  retention.
- **Owners of apartments are never fetched.** Land registers with ownership are out of scope.
- **The chairman confirms.** Fetched facts are proposals until the chairman accepts them; they
  never overwrite data entered by hand.
- **Every fact keeps its source:** the register, when it was fetched, and the attribution its
  license requires.
- **The core owns all storage:** stored facts and any download cache belong to the core (or the
  file storage of E11), never to a plugin. Credentials of a register that needs a contract are
  environment settings read through the plugin registry's settings, never in the repository.
- **Numbers are exact:** areas, volumes and heights are `Decimal` in the DTOs and `Numeric` in the
  schema, never `float`.
- **Outbound requests are bounded:** a host allowlist per provider, short timeouts, a response
  size cap, a generic User-Agent without data of the association or the user.
- **No network in tests.** Providers are tested against recorded, anonymised responses; the rest
  of the code against a fake provider.

## 4. Core phases (the same for every country)

| Task | What | Notes |
| :--- | :--- | :--- |
| X0 ([#139](https://github.com/Chemoday/apartment-association-platform/issues/139)) | This page and the country pages | documentation only |
| X1 ([#146](https://github.com/Chemoday/apartment-association-platform/issues/146)) | **Provider framework.** The provider protocol, outbound request rules, stored blocks with source, fetch time and attribution, the chairman starts a lookup, `registry_facts` (the country block, section 2a) in `GET /api/v1/property/building` (`null` without a provider) | a fake provider for the tests; the demo uses the real plugin where it is enabled |
| X2 ([#147](https://github.com/Chemoday/apartment-association-platform/issues/147)) | **Building passport.** Address -> the register's building id -> the country block (Estonia: [ee/building_facts.md](../external_providers/ee/building_facts.md)) | the chairman confirms; the reminder before an energy certificate expires is X2b ([#148](https://github.com/Chemoday/apartment-association-platform/issues/148)): 180 and 30 days before and on the day (owner, 2026-11-15); the daily quota of register calls is [#152](https://github.com/Chemoday/apartment-association-platform/issues/152) |
| X3 | **Apartment list proposal:** apartment numbers, areas and floors from the register, apartments only (no non-residential parts) | feeds the building template of E13 R3 now and the setup wizard of E13 R7 later (E13 section 6a, owner 2026-11-21); never overwrites apartments entered by hand |
| X4 | **Legal calendar.** A core entity with manual entry for every country (board members' roles and mandate dates, the representation rule, the annual report deadline), pre-filled from a register where one exists | works where no register exists (section 5); names visible to the board only; reminders through E1 |
| X5 | **Refresh and discrepancies.** A periodic refresh, a hint when the register differs from the app ("register: 48 apartments, app: 47"), the state of each source | an unavailable source is shown, never fatal |

The order is X1 -> X2 -> X3 (with E13 R3) -> X4 -> X5. X4 does not depend on
X2 and can move earlier.

## 5. Countries

| Country | Building passport | Legal calendar | State of the research | Pages |
| :--- | :--- | :--- | :--- | :--- |
| EE Estonia | address service and building register reachable without a key (checked live); license and terms not verified | business register: open data files without a contract; an API with a contract (terms not verified) | address service and building register **verified** on 2026-11-14, residential building parts on 2026-11-15; the rest from desk research | [ee/](../external_providers/ee/sources.md) |
| FI Finland | cadastre open with a free key; building data behind a data permit | business register open, the board not in the open API | not verified | [fi/](../external_providers/fi/sources.md) |
| LV Latvia | address, cadastre and building data reported as open data | enterprise register reported as open, board included | not verified | [lv/](../external_providers/lv/sources.md) |
| LT Lithuania | address data and energy certificates open; building data under a paid contract | legal entities open, the board not | not verified | [lt/](../external_providers/lt/sources.md) |
| DE Germany | cadastre depends on the federal state; energy certificates not public | reportedly no register of the owners' communities: manual entry only | not verified | [de/](../external_providers/de/sources.md) |
| PL Poland | address, parcel and building ids open; energy certificates by web search only | reportedly no register of the board: manual entry only | not verified | [pl/](../external_providers/pl/sources.md) |

Germany and Poland, where no such register is reported, are the reason why the legal calendar
(X4) is a core feature with manual entry and a register only pre-fills it.

### 5.1 Before a second country (issue #199)

The core still names Estonia in a few places. That is cheap while Estonia is the only country,
and is changed when a second one is really built (not before, as long as nobody asks for one):

- **The facts of the register.** `RegistryFacts = EEBuildingFacts` in `src/plugins/registry.py`
  (and the import of `src/plugins/countries/ee/facts.py` there) becomes a discriminated union
  `Annotated[EEBuildingFacts | XXBuildingFacts, Field(discriminator="country_code")]`. The blocks
  already carry `country_code` and `schema` (`ee/1`), so stored blocks keep loading
  (`property/registry.py`, `load_block`).
- **The OpenAPI contract changes with it:** `registry_facts`, `accepted` and `proposal` of the
  property schemas become a union, and the frontend gets the new contract (a frontend task).
- **The form of a register code.** `NewBuilding._estonian_registry_code` in
  `property/schemas.py` checks the 8 digits of an Estonian code by itself, although every
  provider has `valid_code`. The rule moves to the provider; a building created while the
  country's plugin is disabled still needs a check, so keep the general form check (1 to 20
  letters, digits or `-`) and check the country's form when the plugin is present.
- **The default country.** `"EE"` is the default in `property/schemas.py` (`NewBuilding`, the
  register search), `property/models.py` (`country_code`, also the server default),
  `property/__main__.py` (`--country` of `create-building` and `find-building`) and the demo
  data (`core/seed.py`). It comes from a setting of the installation instead; the demo stays
  Estonian.
- **A country page** in `docs/external_providers/<cc>/` and a row in the table above, as for
  Estonia.

## 6. Out of scope

- Live local events (outages, weather, road works) - see section 2.
- Paid commercial data brokers.
- Ownership of apartments (land registers), owners' names, mortgages.
- Drawings, floor plans and permit documents attached to a building record.

## 7. Open questions

- **Access to registers that need a contract** (for example an API of a business register):
  each installation signs its own contract and enters its credentials, or a managed service
  holds the contracts and passes the facts on (docs/BACKLOG.md B-1 mentions such a managed
  plane). Without either, only sources open without a contract are used.
- Size of open data files: some registers publish only whole-country files; a small instance
  should not download and filter them every night.
- How often each source is refreshed, and how a discrepancy is resolved.
