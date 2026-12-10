## Product decisions

Read [the canonical product and core design](docs/PRODUCT.md) before planning, discussing, or implementing changes. Record every new product trade-off in that document in place. Do not create separate product design documents.

## Git attribution

Omit automatic AI co-author trailers, attribution footers, and session links from commit messages and pull request titles or descriptions. Preserve existing authorship and human co-author credits.

## Project scope & architecture

Stock Insight is a single-user, 24/7-ready personal investment monitoring and research service built as a modular Python monolith (FastAPI + SQLite) with two surfaces over one shared core:

- **MCP Engine**: continuous monitoring, deduplication, event/alert delivery (e.g. `alert.qualified`, `research.requested`), and scoped tools for external personal agents (such as ChatGPT Dot and future assistants).
- **Web Analysis Workbench**: personal UI for deeper analysis across four core areas — **Monitor**, **Research**, **Watchlist (Following)**, and **Portfolio** — plus **Status**.

### Cross-platform & server-first boundary

- Keep the core engine, storage, secrets/config handling, and HTTP/MCP server OS-agnostic and ready for 24/7 Linux server operation (`systemd` or container).
- Keep Windows desktop convenience wrappers (launcher/tray) thin and isolated at the outer edge; do not let Windows-only APIs (such as DPAPI or AppContainer) leak into core domain or MCP modules.

### Core invariants

- **Provenance & time discipline**: keep event/publication time, local receipt time, and cutoff distinct; attach original sources/passages to cited facts; never leak post-hoc data into historical evaluations.
- **Privacy & authorization boundaries**: watchlists are read-only snapshots; real portfolio snapshots require explicit separate input/authorization and must not be exposed through ordinary research tools; trade execution is out of scope.
- **Deterministic math**: perform numerical and financial comparisons deterministically in code rather than relying on free-form LLM arithmetic.

## Engineering discipline (lean, anti-bloat)

- **Relaxed, proportional verification**: do **not** generate `docs/acceptance/*`, `*-repro.py`, `*-test-inputs.json`, `*-test-results.json`, multi-round implementation review ledgers, or verbose per-task verification reports. Verify changes with focused automated tests (`python -m unittest ...`) and a quick smoke check when appropriate, then summarize what changed and what ran in a few lines.
- **No parallel legacy stacks**: prefer consolidating into existing abstractions and deleting superseded code, routes, templates, and migrations. Rely on Git history as the archive instead of keeping outdated versions in the working tree.
- **Minimal living documentation**: keep only a small set of current docs (such as `README.md` and concise architecture/operations docs). Do not accumulate historical design snapshots or per-feature plan logs.
- **No whack-a-mole regex patching**: do not hardcode one-off news keywords, single-case URLs, or bespoke regex rules just to match an individual historical headline. Deterministic rules should cover structured, high-signal feeds (deduplication, entity matching, SEC filings, earnings, halts, macro schedules); open-ended semantic filtering belongs in a pluggable model/agent triage boundary.
