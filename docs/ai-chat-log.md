# AI collaboration log

This repository was developed with an AI coding agent under explicit human stage approvals. The log below records the consequential prompts, challenges, and decisions without including secrets or local session data.

The [full chronological transcript](ai-chat-transcript.md) contains 80 completed turns from the two available Codex chats used for this project through 2026-11-29 08:28 UTC: 82 user messages, 269 assistant messages, and the loader reference image. This page is a short decision summary.

## Specification and plan

- Human: build the Netr founding engineer take-home and use a specification-first Genesis workflow.
- Agent: extracted the assignment requirements, proposed a Python and SQLite architecture, and stopped for explicit specification and plan approval.
- Human: approved the specification and staged implementation plan.

## Part 1: Zepto

- Human: proceed with the real Zepto direct-endpoint deliverable.
- Agent: inspected the production web request flow, implemented a direct HTTP collector, refused to bypass AWS WAF, and requested a local browser-session handoff.
- Human: supplied a valid local browser session outside chat.
- Agent: completed all 30 locality-keyword scopes, sanitized raw samples, and documented the observed one-page rate-limit boundary.
- Human: reviewed and approved Stage 1.

## QuickShelf foundation and reliable crawl

- Human: required local verification and explicit approval before every commit or push.
- Agent: implemented the SQLite job ledger, atomic response storage, idempotent discovery, and minimal CLI.
- Human: approved Stage 2.
- Agent: added bounded retries, request spacing, raw-response evidence, transactional pagination, and kill/restart checks.
- Human: asked for a straight explanation and manual test instructions, then approved Stage 3.

## Trust metrics

- Agent: classified complete, valid-empty, incomplete, failed, and suspicious scopes and implemented weighted Peakfuel visibility, stock, trends, competitors, and coverage.
- Human: asked which product functionalities those changes represented, then approved Stage 4.
- Agent review correction: changed trend date selection so a completely untrusted newest day remains visible with no value instead of silently using an older day.

## Dashboard

- Agent: built a server-rendered, responsive morning page with light and dark modes and no frontend dependency.
- Human: challenged the source of Peakfuel and the displayed totals.
- Agent: clarified that the initially opened dashboard used a temporary design-validation database, explained every formula and coverage count, and distinguished demo values from a full QuickShelf run.
- Human: approved Stage 5 and requested real crawl integration in the next stage.

## Ask-box and delivery

- Agent: constrained the optional model to an allowlisted structured query plan. Deterministic Python functions remain the source of every answer and evidence value.
- Agent: added a no-key rule planner, a one-process crawl command, final setup and scaling documentation, and end-to-end validation.
- Human: selected Google Gemini, requested a floating conversation UI with operation-specific progress, and challenged an incorrect competitor answer.
- Agent: added the chat UI, evidence panels, competitor ranking behaviour, and Gemini-backed planning; Human approved Stage 6.

## Final recovery and submission wording

- Human: asked why 274 QuickShelf scopes failed and approved recovery work.
- Agent: retried incomplete responses and failed jobs; 55 repeatable mock API 502 scopes remained unavailable while trusted coverage rose to 97.27%. Human approved Stage 7.
- Human: asked to remove Zepto's first-page collection from the list of pending assignment limitations. Agent updated the wording while preserving the recorded page scope; Human approved Stage 8.

## Explicit disagreements with generated approaches

- No arbitrary model-generated SQL or model-calculated business metrics.
- No frontend framework for one local server-rendered page.
- No conversion of missing or suspicious data into zero.
- No Zepto security bypass or aggressive retrying after the observed live rate limit.
- No claim that the raw HTML template is a standalone dashboard.
