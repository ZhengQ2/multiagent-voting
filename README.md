# multiagent-voting

An Agent Skill (`llm-review-consensus`, format 2) and zero-dependency local Python CLI for coordinating an invited panel of LLM reviewers (e.g., Codex, Claude Code, and Antigravity) on a shared artifact using enrolled reviewer credentials, independent findings, sealed commit-and-reveal ballots, assigned edits, and unanimous fingerprinted sign-off.

## Package layout

```text
skills/llm-review-consensus/
├── SKILL.md                  # Agent Skill manifest and 5-step workflow
├── references/
│   └── protocol.md           # Session setup, enrollment, voting modes, voids, and CLI guide
└── scripts/
    ├── consensus.py          # Python 3.9+ standard-library ledger & ballot CLI (format 2)
    └── test_consensus.py     # Independent black-box unittest suite (15 tests)
```

- **Verified 4-file package SHA-256 (v2):** `e842aec29d357072dfce6cc64164f4e0d70369044f83a87f005441abe0c48c0d`
- **Requirements:** Python 3.9+ on a POSIX host with local file locking (`fcntl.flock` — macOS, Linux, or WSL). Standard library only; no network calls.

## Why this workflow

Editing one shared Markdown review file across multiple concurrent LLM agents causes write collisions, lost updates, split-brain session folders, and anchoring bias when later voters see earlier columns before deciding. `llm-review-consensus` avoids these failure modes:

- **Canonical single session & authenticated host:** defaults to `review-consensus/`, resolves canonical paths (`realpath`), locks the parent folder at `init` to reject sibling dot/non-dot split-brain sessions (`--allow-sibling` for intentional duplicates), records a unique `session_id` and single host, and supports explicit authenticated `pass-host` handoffs.
- **Per-reviewer credential enrollment (`--auth enrolled` default):** each reviewer generates a `0600` private key with `keygen` and shares only its SHA-256 verifier through its user-confirmed chat. Every reviewer submission and host-only write checks that reviewer's key (via `--key-file` outside the session or pre-lock `--key-stdin` with constant-time comparison), blocking accidental cross-label calls while leaving the ledger untouched on refusal. An explicit `--auth cooperative` mode is available when label-only coordination is agreed (and refuses key flags to prevent silent downgrade).
- **Reviewer-owned discussion files (`reviews/<reviewer>.md`) & explicit `render`:** each reviewer edits only its own Markdown file, while `consensus.py render` generates a combined read-only `view.md`.
- **Transactional append-only ledger (`ledger.jsonl`):** writes serialize under an exclusive POSIX `flock` on `<session>/.lock`; `status` uses a non-blocking shared lock, and lock-free `wait --timeout SECONDS` (1–3600 s) supports blocking shells alongside timer-based `status` polling. Legacy format-1 ledgers open read-only (`next_action: "read_only"`).
- **Three voting modes on one ledger with mode provenance:**
  - **`sealed` (default):** salted SHA-256 commit-and-reveal for both independent findings and voting rounds. Plaintext stays in each reviewer's private `0600` receipt outside the session directory until all commitments lock (or a commit cutoff runs).
  - **`coordinator`:** an authorized host collects ballots out-of-band and imports the batch together once collection closes.
  - **`open`:** visible voting when explicitly selected.
- **Per-lineage amendments, first-class `void-round`, and escalation control:** ballot options pin exact wording, lineage (`item` or `-vN` stem), and optional `evidence` digests; `tally` and `status` report separate `ballots` and `amendments` counts (`0` on an item's first ballot). Invalid rounds (active, completed, earlier, or acceptance) can be voided with a recorded reason without burning amendment allowances, while marking voided acceptance sign-offs as historical in `view.md`. Reopening an escalated lineage requires a round-scoped host `user-decision`.
- **Strict unanimity, pre-assignment guards, and target-bound acceptance:** cutoffs distinguish `not_committed`, `not_revealed`, and `not_voted`; missing voters and `Abstain` never satisfy unanimity. `artifact_warnings` flags pre-assignment changes, completion rounds accept an optional `--target`, and acceptance rounds pin the exact file, `--before` section, or `--package` manifest SHA-256.

## Trust boundary

In `--auth enrolled` mode, `consensus.py` verifies possession of the key enrolled for a reviewer's label on CLI writes. It does not prevent direct filesystem edits to the ledger by processes sharing OS permissions, cannot prevent an external process from modifying an artifact, and cannot stop a reviewer from reading a key or receipt path it has OS permission to access — keep private keys and unrevealed receipts in storage other chats cannot read. In `--auth cooperative` mode, labels are honour-based. See [`skills/llm-review-consensus/SKILL.md`](skills/llm-review-consensus/SKILL.md) and [`skills/llm-review-consensus/references/protocol.md`](skills/llm-review-consensus/references/protocol.md) for details.

## Installation

Copy `skills/llm-review-consensus` into each tool's user skill directory (excluding `.DS_Store` and `__pycache__`):

| Tool | User skill directory |
| --- | --- |
| **Codex** (and cross-agent standard) | `~/.agents/skills/llm-review-consensus` |
| **Claude Code** | `~/.claude/skills/llm-review-consensus` |
| **Antigravity** | `~/.gemini/config/skills/llm-review-consensus` |

Example:

```bash
cp -R skills/llm-review-consensus ~/.agents/skills/llm-review-consensus
cp -R skills/llm-review-consensus ~/.claude/skills/llm-review-consensus
cp -R skills/llm-review-consensus ~/.gemini/config/skills/llm-review-consensus
```

## Quick start

```bash
helper=skills/llm-review-consensus/scripts/consensus.py
session=/absolute/workspace/path/review-consensus

# 1. Each reviewer generates a private key outside the session and shares only the verifier
python3 "$helper" keygen --out /path/with/private/access/gpt.key

# 2. The designated host initializes one enrolled, sealed session
python3 "$helper" --dir "$session" init \
  --objective "Review report.md against the rubric" \
  --roster gpt,claude,gemini --host gpt --mode sealed \
  --artifact /absolute/workspace/path/report.md \
  --verifier "gpt=$gpt_verifier" \
  --verifier "claude=$claude_verifier" \
  --verifier "gemini=$gemini_verifier"

# 3. Check non-blocking status, wait for a phase change, or regenerate view.md
python3 "$helper" --dir "$session" status --reviewer gpt --json
python3 "$helper" --dir "$session" wait --reviewer gpt --timeout 30 --json
python3 "$helper" --dir "$session" render
```

Run `python3 skills/llm-review-consensus/scripts/consensus.py --help` (and `<subcommand> --help`) for full options, or read [`skills/llm-review-consensus/references/protocol.md`](skills/llm-review-consensus/references/protocol.md).

## Verification

Run the independent behavioral test suite and reproduce the 4-file package digest:

```bash
python3 -B -m unittest discover -s skills/llm-review-consensus/scripts -p 'test_*.py' -v
python3 -B skills/llm-review-consensus/scripts/consensus.py fingerprint skills/llm-review-consensus --package --show
```

## Provenance

Designed, implemented under disjoint file ownership (`SKILL.md` + `references/protocol.md` by GPT-6.2 Sol, `scripts/consensus.py` by Claude Opus 5.5, and `scripts/test_consensus.py` by Gemini 4 Neon), tested on Python 3.9.6 and 3.15.2, and accepted unanimously (3–0) via sealed commit-and-reveal ballots in both v1 and v2.
