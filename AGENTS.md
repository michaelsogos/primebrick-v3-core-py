# AI AGENT INSTRUCTIONS - primebrick-v3-core-py

## Documentation is the contract — code is the proof

- Docs (`AGENTS.md`, `.devin/rules/`, `docs/ai/`) are the source of truth for
  HOW work happens here. Source code is never documentation.
- Need to know how to do something? Find it in the doc FIRST. Read code only
  as the prova del 9 — to verify behavior matches the doc.
- Doc and code disagree? Report the discrepancy — do NOT fix docs silently
  and do NOT create new files in `.devin/rules/` or `docs/` on your own
  initiative: propose the text, write only after approval.
- Before claiming "a doc is missing", check the index: `docs/ai/README.md`.

## ⚠️ COMMIT CADENCE — every change turn commits

A turn that modifies files ENDS with a commit, immediately pushed — the user
has authorized this cadence as a standing rule.

- Before every commit: run the test suite AND the governance spec
  (`python specs/check_governance.py`); when a conformance surface exists,
  re-running it against the harness is the runtime verification of this repo.
- **A green type check or import alone is NEVER "verified"** — run the thing
  and look at the output before claiming verification.
- See `docs/ai/commit-verification.md` and `docs/gitflow.md`.

## Repository overview

`primebrick-v3-core-py` is the **Python implementation of the Primebrick core
contracts** — the sibling of `@primebrick/core` (TypeScript), part of the
polyglot program governed by `primebrick-workspace/ai-plans/arch-polyglot-root.md`
and `arch-polyglot-python-microservices.md`.

**The contract lives elsewhere**: `primebrick-v3-fabric-spec` is the
language-neutral source of truth. This package is *measured* against its
golden vectors and canonical test registry — never against the TypeScript
source, and never against intuition.

**Hard invariants:**

- **Contract-first implementation** — behavior is derived from the fabric-spec
  vectors and prose chapters (`registry/divergence/` documents every known
  per-language divergence: read the relevant chapters BEFORE writing any
  codec/crypto/serialization code). Never copy logic by transliterating the
  TypeScript fixtures.
- **Wire fidelity is the product** — byte-exact conformance to the ext-json
  canonical encoding (key order, integer encoding, escape behavior) is not a
  quality goal, it is the deliverable.
- **Zero heavy dependencies** — this is the root library every Python service
  will depend on; stdlib-first, new dependencies need explicit justification
  and fixed pins.
- **LF byte enforcement** — `.gitattributes` forces `eol=lf`; wire-format
  contracts cannot tolerate newline drift.
- **`requires-python >= "3.13"`** — the ratified interpreter floor (W21
  dev-container doctrine, arch-polyglot-python-microservices.md §13.53):
  products pin exact as a physical fact of the container image; libraries
  carry the floor so external bricks on newer interpreters are never
  blocked. Never use post-3.13-only syntax without a documented decision.

**Documentation language:** all `*.md` files use **English** (governance docs;
analysis ledgers in workspace plans may be Italian).

## Commands

| action | command |
|---|---|
| governance spec | `python specs/check_governance.py` |
| install dev env | `python -m venv .venv && .venv\Scripts\pip install -e .` (once pyproject exists) |
| test | `python -m pytest` (once the suite exists) |
| gitflow audit | `bun ../primebrick-v3-sdk/tools/gitflow.ts audit` |

## Conventions

- **snake_case everywhere** — Python-native here: module names, functions,
  fields, JSON keys. No DTO transformation layer, ever. See
  `.devin/rules/data-model-conventions.md`.
- **stdlib-first** — `json`, `decimal`, `hmac`, `hashlib`, `contextvars`
  cover the core contract surface; a third-party dependency is a decision,
  not a reflex.
- **Negative vectors are contract** — rejection behavior (duplicate keys,
  tampered ciphertext, out-of-range integers) is as contractual as
  acceptance; implement rejection paths with the same care as happy paths.
- **Windows is a first-class dev platform** — the console is cp1252 by
  default; scripts that print must reconfigure stdout to utf-8. Never assume
  POSIX paths or semantics without checking.

## GitFlow

This repository follows GitFlow. AI agents MUST follow `docs/gitflow.md`.
Bases are merge-only; work lands on `feature/*` branches; closing is only via
the governed tool.

## Package versioning — FIXED versions only (MANDATORY)

All dependency versions in `pyproject.toml` MUST be exact pins (`pkg==1.2.3`).
NO ranges (`>=`, `~=`, unpinned). The sole exception is the interpreter floor
`requires-python = ">=3.13"` itself.

See `docs/ai/package-versioning.md` for the full rule and upgrade procedure.

## Further documentation

- `docs/ai/README.md` — AI docs index
- `.devin/rules/` — always-on rule pointers
- `../primebrick-v3-fabric-spec/registry/divergence/` — the divergence
  chapters: mandatory reading before implementing any contract surface
