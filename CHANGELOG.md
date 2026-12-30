# Changelog

All notable changes to LINAGORA AI Gateway, newest first. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html), as described in
[CONTRIBUTING.md](CONTRIBUTING.md#releases). Numbers refer to pull requests.

## [Unreleased]

## [1.10.1] - 2026-12-30

### Security

- Caddy keeps an access log of both hosts, to trace where a request came from: date, IP address, method, host, path,
  status, sizes and duration. It leaves out headers (keys, cookies), query strings and bodies, and its files are deleted
  after 180 days.

## [1.10.0] - 2026-12-30

### Changed

- Models: `qwen3.8` and `qwen3-embedding-8b`, at the N3 Confidential level, move from OVHcloud to Scaleway under the same
  names. `qwen3.8` now costs €0.60 / €3.30 per million tokens (€0.12 for cached input), and its answers are limited to
  32,768 tokens. `qwen3-embedding-8b` keeps its price and returns equivalent vectors.
- Models: a request that asks a Scaleway chat model for more output than it allows (`max_tokens`) gets the model's limit,
  instead of Scaleway's refusal (HTTP 400). OpenCode configurations made while OVHcloud served `qwen3.8` keep working.
- Models: `mistral-small-3.2` moves to the N3 level, served by Scaleway in France; it no longer had an EU endpoint on
  OpenRouter.
- Models: DeepSeek V4.1 Flash at Scaleway takes the name of the version it serves, `deepseek-v4.1-flash-1214-scaleway`, at
  the same price: Scaleway has replaced version 1017 with 1214.
- Models: `qwen3.8-scaleway`, `qwen3-embedding-8b-scaleway`, `mistral-small-3.2-scaleway` and
  `deepseek-v4.1-flash-1017-scaleway` leave the catalogue. Keys that list them can still call them.
- Operations: `declare-modeles-directs.py` updates the whole declaration of a model, prices included. A model still
  declared by the OpenRouter allowlist under the same name is reported and left as it is.

### Deprecated

- Models: `nox-4b` will be withdrawn on 2027-01-31. No other model takes its place.

### Removed

- Models: `bge-m3` and `bge-multilingual-gemma2`, replaced by `qwen3-embedding-8b`. OVHcloud no longer serves any model.
- Models: `d3-ultra`, whose free service no longer exists.
- Operations: the `OVH_QWEN_API_BASE`, `OVH_QWEN_API_KEY` and `VLLM_SR_API_KEY` variables, which nothing reads any more,
  and `creer-cle-vllm-sr.py`, which created the last one.
- Operations: `mesurer-vecteurs.py`, which compared the embeddings of OVHcloud and Scaleway.

## [1.9.3] - 2026-12-30

### Security

- Superset takes the visitor's identity only from a token that the portal signs for each request, no longer from plain
  headers. Any other request gets a 403, even with a valid Superset cookie.
- LiteLLM and Superset no longer receive the portal's cookies.
- Superset and its cache have their own Docker network, out of reach of LiteLLM and the portal. LiteLLM loses raw network
  access (`NET_RAW`).
- An existing installation needs a new secret, `PORTAL_IDENTITY_SECRET`, before the upgrade: see phase 6 of the
  installation runbook.

## [1.9.2] - 2026-12-29

### Security

- LiteLLM 1.108.35, a long-term support release that fixes security flaws. The guard follows a function that LiteLLM
  renamed, so streamed answers are still charged at the declared price; the test bench now checks it.
  The portal still takes a deleted key as gone, although LiteLLM now returns it with a `deleted` status.
  A key that has used up its budget still gets a 429, not the 422 that LiteLLM now returns by default.
- `ai-api.linagora.com` opens only the model endpoints to the Internet, instead of everything under `/v1/`. Any other path
  returns 404.

## [1.9.1] - 2026-12-23

### Fixed

- The OpenRouter sync reports a model that OpenRouter no longer publishes (HTTP 404) and carries on with the others,
  instead of stopping there.
- `deepseek-v4.1-flash-1214` and `deepseek-flash-latest` leave out Perplexity, ModelRun and Venice, whose shorter context
  or output would have been declared for the models. `qwen3.8-public` leaves out CoreWeave and Crusoe, whose cached input
  price would have raised the model's declared one.

## [1.9.0] - 2026-12-23

### Added

- Operations: `convertir-cles-experimentales.mjs` moves an Experimental key to the N3 level once all its models have left
  the trial. The key keeps its secret, budget and expiry, and the portal's audit log records the change
  (`KEY_LEVEL_CHANGED`). A key that still has an Experimental model stays Experimental.

### Changed

- Models: the fifteen Scaleway models leave the trial for the N3 Confidential level, under the same names and at the
  same prices. They run in France, and the portal also lists them for N1 Public and N2 Internal data.

## [1.8.1] - 2026-12-20

### Fixed

- The OpenRouter sync sends a `User-Agent` header: the EU domain refuses Python's default one (HTTP 403).

## [1.8.0] - 2026-12-20

### Added

- Models: Mistral 5 Flash (`mistral-5-flash`) and Mistral 5 Nano (`mistral-5-nano`), Mistral's public preview of
  17 December 2026, at the N2 Internal level through OpenRouter. They run in the EU zone on Mistral's EU endpoint
  (`api.eu.mistral.ai`), which trains on neither prompts nor completions and retains neither (ZDR); the portal also
  lists them for N1 Public data. Their provider routing denies data collection and requires a zero-retention endpoint.

### Fixed

- The OpenRouter sync reads the EU regional endpoints (`mistral/eu`, `google-vertex/eu`) from the EU domain, where
  OpenRouter publishes them: they are no longer part of the global endpoint list, which made the sync report models of
  the EU zone as having no endpoint there.

## [1.7.0] - 2026-12-15

### Added

- Models: DeepSeek V4.1 Flash 1214, the December 14 update of DeepSeek V4.1 Flash, at the N1 Public level through
  OpenRouter. No provider serves it in the EU: it runs in the world zone, capped at the price of V4.1 Flash ($0.21 /
  $0.84 per million tokens), without Featherless, whose shorter context and output would have been declared for the
  model (#253).
- Models: DeepSeek Flash Latest (`deepseek-flash-latest`), OpenRouter's alias for the latest DeepSeek Flash model, now
  DeepSeek V4.1 Flash 1214, with the same zone, price cap and providers. The OpenRouter sync declares an alias with the
  endpoints, prices and limits of its current target, and its plan reports a change of target (#253).
- Operations: a bench of the gateway's modules (`infra/banc`) runs on every pull request. It starts the production
  LiteLLM image with its configuration and the guard, against a fake model, a fake quota service and a RabbitMQ, and
  checks that each kind of request (chat, streamed chat, embeddings, transcription) gets its answer and that the
  guard's refusals (forbidden parameters, audio whose duration cannot be read) reach the caller as the refusal text.
  The gateway itself does not change.

### Fixed

- `deepseek-v4-flash` runs outside the EU, by providers that do not collect the data and at most at its previous price
  ($0.13 / $0.495 per million tokens), without CoreWeave, whose shorter context would have been declared for the model,
  nor Wafer, whose cached input price would have raised the model's declared one. Its only European provider stopped
  serving it, and every request had failed since December 10 (#255).
- The world zone no longer includes Novita, whose published headquarters are now in China, nor Cohere, now in Canada:
  it keeps only providers headquartered in the United States, as it was defined. The models that still allowed one of
  them are declared again with their current providers, prices and limits (#256).
- `glm-5.3-flash` leaves out ModelRun, whose shorter context and output (393,216 and 32,768 tokens) would have been
  declared for the model once declared again (#256).

## [1.6.1] - 2026-11-22

### Fixed

- Operations: the acceptance test no longer reports two false failures. Its OpenCode check sends a system message,
  as OpenCode does, without which `mistral-small-3.2-scaleway` answered in text instead of calling the tool; its
  cache check waits for the spend of its requests, which the next check could otherwise count as its own (#246).
- A request the gateway refuses gets the refusal text alone as its error message, with the `invalid_request_error`
  type. Transcriptions returned the text inside a Python dictionary, with the type `None`; the image API and
  `/v1/completions` put `400:` and the dictionary before it; the chat, embeddings, video, Anthropic Messages and
  Responses APIs also copied it into `provider_specific_fields`. The acceptance tests now check the text of each
  refusal (#248).

## [1.6.0] - 2026-11-22

### Added

- Catalog: a level page whose models run at two hosts or more offers a Host filter, which keeps only the models a
  given host runs, for instance the models Scaleway serves at the Experimental level. It combines with the other
  filters and stays in the page address (#244).

## [1.5.0] - 2026-11-22

### Added

- Operations: `mesurer-vecteurs.py` measures how far the vectors of `qwen3-embedding-8b` at OVHcloud are from those
  of `qwen3-embedding-8b-scaleway` on the same French and English texts, short, long and very long, against each
  host's own noise between two runs, so that administrators can decide whether moving the model to Scaleway changes
  the index (#241).

## [1.4.2] - 2026-11-21

### Changed

- `deepseek-v4-pro`: price cap raised to $1.32 / $3.96 per million tokens. Its previous providers no longer serve it
  below the old cap; six providers fall under the new one (#239).

### Fixed

- The OpenRouter sync skips OpenRouter's service tiers (flex, priority), which provider preferences do not reach, and
  keeps the endpoints priced exactly at a model's price cap. `deepseek-v4-pro` had been declared on a flex endpoint
  only and refused every request since November 20 (#239).

## [1.4.1] - 2026-11-21

### Security

- The gateway refuses `/v1/messages` and `/v1/responses` for OpenRouter models: LiteLLM sent both to OpenRouter's
  Responses API without the provider preferences declared for the model, so OpenRouter could pick a provider outside
  its execution zone. `/v1/chat/completions`, used by OpenCode and the portal, keeps them; Claude Code and Codex keep
  the directly declared models (#236).

## [1.4.0] - 2026-11-21

### Added

- Models at the Experimental level, through Scaleway, for a trial before the N3 models move from OVHcloud to
  Scaleway: `qwen3.8-scaleway` and `qwen3-embedding-8b-scaleway`, twins of the N3 `qwen3.8` and
  `qwen3-embedding-8b`; `gpt-oss-120b`, `llama-3.3-70b`, `gemma-4-26b`, `qwen3-235b`, `qwen3.5-397b` and
  `qwen3.6-35b`, new to the gateway; and Scaleway versions of `mistral-small-3.2`, `mistral-medium-3.5`, `glm-5.3`,
  `deepseek-v4-flash` and `deepseek-v4.1-flash-1017`, which OpenRouter also serves, under the same names followed by
  `-scaleway` (#227, #228, #229).
- Models: Whisper Large v3 (transcription, priced per minute of audio) and LightOnOCR 3 (OCR, free output) at the
  Experimental level, through Scaleway; the catalog shows both API types and their prices (#225, #230).
- Transcription takes WAV, FLAC, MP3 and OGG Opus files of 25 MB at most; the gateway refuses an audio file whose
  duration it cannot read, such as M4A, MP4 or WebM, before it reaches the provider (#230).
- Model pages and "How to use it" explain transcription and OCR, with call examples in curl, Python and JavaScript;
  the model monitoring probes both API types (#226, #232).
- Operations: `supprimer-modele-direct.py` removes a directly declared model from LiteLLM, and
  `lire-quotas-scaleway.py` reads the rate limits of a Scaleway model; the runbook covers the trial, the end of life
  of a Scaleway model and its quotas (#231).

### Fixed

- Reporting writes LINAGORA in capitals, as the label of its own hosting (#227).

## [1.3.3] - 2026-11-11

### Fixed

- An administrator no longer finds their own budget raise in their approval queue, under "Awaiting a manager's
  agreement", when another administrator or another manager of the team decides on it: like a manager, they follow it
  in "My requests" (#202).

## [1.3.2] - 2026-11-11

### Fixed

- An administrator's own budget raise no longer waits forever when nobody else can decide on it (no other
  administrator, no other manager of the team): the administrator decides on it alone, and the audit log says so
  (#200).

## [1.3.1] - 2026-11-05

### Changed

- `kimi-k3` is no longer served by Morph, whose price would have raised the model's declared cached input price by
  45% for every call: a model of the allowlist can now exclude providers of its zone (#194).

## [1.3.0] - 2026-11-05

### Added

- Models: Mistral Small 3.2 24B (N1 Public, EU zone through Mistral); and `qwen3.8-public`, an N1 Public OpenRouter
  version of Qwen3.8 27B whose reasoning can be turned off per request, alongside the N3 OVHcloud-hosted `qwen3.8`
  (#190).

## [1.2.0] - 2026-11-02

### Added

- Models: d3-ultra, the most capable Decision 3.0 decision model by vLLM Semantic Router, at the Experimental level
  and free of charge, through the free System One API of decision.vllm-sr.ai (#187).

## [1.1.1] - 2026-10-31

### Fixed

- A model served by several providers no longer fails when the provider OpenRouter picks first, the cheapest, is
  saturated: requests fall back to another provider of the model's execution zone, never outside it (#185).

## [1.1.0] - 2026-10-31

### Added

- **Versions.** The project is released in numbered versions, described in this changelog and published on
  GitHub; production runs published versions only, and the portal shows its version in the footer (#183).
- **Claude Code** set up from issued keys: one launcher per key, with a step-by-step guide for Ubuntu (#151).
  Claude Code also works with `qwen3.8`, hosted in France on OVHcloud (#170).
- **Budget in key requests and budget increases.** A key request states the budget it needs, prefilled with the
  default value and justified above it; the holder of an issued key can ask for a higher budget, approved like a
  key request, without changing the key (#161).
- **OpenCode** configuration built from issued keys (#121), checked against reference configurations (#138).
- **Model monitoring.** Catalog models are probed every 10 minutes through the same route as employees;
  administrators get an email on failure and on recovery, and employees see the state of each model (#143).
- **News bell.** Announcements of new models and features, in Markdown, in English and French (#137).
- Models: three OVHcloud embedding models at the N3 Confidential level, with a filter by API type (#136); Nox-4B,
  a structured decision API at N3, free of charge, running on a LINAGORA GPU (#139); MiMo-V2.6-Pro (#107, #108,
  #122); Nemotron 3.5 Content Safety (#145); Perplexity Sonar, with the cost of its web search counted on each
  request (#146); DeepSeek V4.1 Flash 1017 (#150).

### Changed

- DeepSeek V4.1 Flash, DeepSeek V4 Pro, GLM-5.3 Flash and Gemini 2.5 Flash run outside the EU, by providers that
  do not collect the data and at most at their previous price, after their European providers stopped serving
  them or served them poorly (#141, #144, #172).
- Models that search the web on every request are no longer probed by the monitoring, since each probe would be
  billed (#148).
- The portal embeds the Inter font, so that it renders the same on every workstation (#168).

### Removed

- GLM-5.2, from the model allowlist (#110).

### Fixed

- The header fits on one line at 1280 px again: the name, the language choice and signing out move into an
  account menu (#182).
- Budget increases: amounts are rounded to the cent and written in the portal's currency format everywhere; the
  approval page and the archive show the amount granted, and the team budget warning follows the amount the
  approver enters (#176).
- Streamed responses are charged at the model's declared euro price, instead of the provider's cost in dollars
  (#149).
- Tokens read from the cache are charged at their declared price; they cost nothing before (#120).
- A model without any available endpoint no longer stops the allowlist synchronization (#109).
- Claude Code launcher: no context size guessed for a default model that declares none, a `/model` example that
  names another model of the key, and no promise that only the gateway is called (#175).
- The Claude Code and OpenCode pages leave out, with the reason, the models that cannot call tools (Nemotron 3.5
  Content Safety, Perplexity Sonar), which failed every request of these assistants; the acceptance test flags an
  offered model that does not call tools (#181).

### Development

- Continuous integration on GitHub Actions: lint, types, unit and integration tests, end-to-end journeys (#152);
  code coverage with minimum thresholds (#169); journeys run against a production build of the portal, with
  their default values set beforehand (#167, #171). Actions are pinned to commit hashes and the runner to its
  version, and the journeys block a merge when they fail (#174).
- Test and documentation fixes (#140, #147).

## [1.0.0] - 2026-09-30

First release of the gateway and its portal.

### Added

- **Gateway.** LiteLLM Proxy, community edition, behind Caddy, with PostgreSQL, Apache Superset and Valkey;
  pinned images, secrets generated on the server, model prices declared in euros, and an installation runbook
  (#28).
- **Portal** (#29, #30, #32): single sign-on through LemonLDAP::NG, model catalog by confidentiality level, key
  and team access requests, approval, self-service keys, expiry reminders and email notifications, in English
  and French.
- Audio models and the transcription use case (#31); image models and their use cases (#34).
- **Teams.** Team management, team managers who approve their team's requests but never their own (#44), team
  budgets with alerts at 80% and 100% (#46), team keys and paginated archives (#48, #50), an employee page
  (#67), and management pages refreshed every 30 seconds (#103).
- **Individual subscriptions** to providers' offers, as the second path of the catalog after the gateway's
  models (#61, #62), approved in two steps, the team manager then an administrator (#99), with the list of
  reimbursements for accounting, excluding tax, and its exports (#69, #70).
- **Integration API** for other applications acting for one employee: requests and teams (#83), keys (#89),
  OpenAPI contract in Swagger UI (#84), and an integration guide in the portal (#85).
- JEV, a structured decision model, through OpenRouter's System One API (#105).
- Administrators' dashboard (#33), classification badges (#44) and level pages with Lucide icons (#47).
- Community README, license, security policy and contribution guide (#86, #87).

### Changed

- PostgreSQL 18.6 and Node.js 24 LTS (#63).
- `qwen3.8` routed through LiteLLM's OVHcloud provider (#64).
- The French portal says "collaborateur" rather than "salarié" (#68).
- GLM-5.2 capped at Inceptron's price (#92).
- `/v1/messages` documented without naming a client tool (#66).

### Fixed

- French typography: non-breaking spaces (#45), and the "per million tokens" unit kept on one line (#49).
- Portal menus, management badges and the active tab (#65); tabs when the address changes while loading (#101);
  catalog filter applied before the page is ready (#90).
- Simultaneous first requests of an employee through an integration (#88).
- The email asking for more information says who asks for it (#100).
- Development: translations left by the screenshots in the development catalog (#91); JEV no longer counted
  in the allowlist acceptance test (#106).

[Unreleased]: https://github.com/linagora/ai-gateway/compare/v1.10.1...HEAD
[1.10.1]: https://github.com/linagora/ai-gateway/compare/v1.10.0...v1.10.1
[1.10.0]: https://github.com/linagora/ai-gateway/compare/v1.9.3...v1.10.0
[1.9.3]: https://github.com/linagora/ai-gateway/compare/v1.9.2...v1.9.3
[1.9.2]: https://github.com/linagora/ai-gateway/compare/v1.9.1...v1.9.2
[1.9.1]: https://github.com/linagora/ai-gateway/compare/v1.9.0...v1.9.1
[1.9.0]: https://github.com/linagora/ai-gateway/compare/v1.8.1...v1.9.0
[1.8.1]: https://github.com/linagora/ai-gateway/compare/v1.8.0...v1.8.1
[1.8.0]: https://github.com/linagora/ai-gateway/compare/v1.7.0...v1.8.0
[1.7.0]: https://github.com/linagora/ai-gateway/compare/v1.6.1...v1.7.0
[1.6.1]: https://github.com/linagora/ai-gateway/compare/v1.6.0...v1.6.1
[1.6.0]: https://github.com/linagora/ai-gateway/compare/v1.5.0...v1.6.0
[1.5.0]: https://github.com/linagora/ai-gateway/compare/v1.4.2...v1.5.0
[1.4.2]: https://github.com/linagora/ai-gateway/compare/v1.4.1...v1.4.2
[1.4.1]: https://github.com/linagora/ai-gateway/compare/v1.4.0...v1.4.1
[1.4.0]: https://github.com/linagora/ai-gateway/compare/v1.3.3...v1.4.0
[1.3.3]: https://github.com/linagora/ai-gateway/compare/v1.3.2...v1.3.3
[1.3.2]: https://github.com/linagora/ai-gateway/compare/v1.3.1...v1.3.2
[1.3.1]: https://github.com/linagora/ai-gateway/compare/v1.3.0...v1.3.1
[1.3.0]: https://github.com/linagora/ai-gateway/compare/v1.2.0...v1.3.0
[1.2.0]: https://github.com/linagora/ai-gateway/compare/v1.1.1...v1.2.0
[1.1.1]: https://github.com/linagora/ai-gateway/compare/v1.1.0...v1.1.1
[1.1.0]: https://github.com/linagora/ai-gateway/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/linagora/ai-gateway/releases/tag/v1.0.0
