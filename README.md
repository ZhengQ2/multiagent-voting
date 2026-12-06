# multiagent-voting

An Agent Skill (`llm-review-consensus`) and zero-dependency local Python CLI for coordinating an invited panel of LLM reviewers (e.g., Codex, Claude Code, and Antigravity) on a shared artifact using independent findings, sealed commit-and-reveal ballots, assigned edits, and unanimous fingerprinted sign-off.

## Package layout

```text
skills/llm-review-consensus/
├── SKILL.md                  # Agent Skill manifest and 5-step workflow
├── references/
│   └── protocol.md           # Session setup, voting modes, cutoffs, and CLI guide
└── scripts/
    ├── consensus.py          # Python 3.9+ standard-library ledger & ballot CLI
    └── test_consensus.py     # Independent black-box unittest suite (14 tests)
```

- **Verified 4-file package SHA-256:** `1fa988938279c1e7f271d1363fff844824de31b2e21840adadc750227f9b6c77`
- **Requirements:** Python 3.9+ on a POSIX host with local file locking (`fcntl.flock` — macOS, Linux, or WSL). Standard library only; no network calls.

## Why this workflow

Editing one shared Markdown review file across multiple concurrent LLM agents causes write collisions, lost updates, and anchoring bias when later voters see earlier columns before deciding. `llm-review-consensus` avoids both:

- **Reviewer-owned discussion files (`reviews/<reviewer>.md`):** each reviewer edits only its own Markdown file, while `consensus.py render` generates a combined read-only `view.md`.
- **Transactional append-only ledger (`ledger.jsonl`):** writes serialize under an exclusive POSIX `flock` on `<session>/.lock`, and `status` uses a non-blocking shared lock so agents wait with their host-native wait mechanism.
- **Three voting modes on one ledger with mode provenance:**
  - **`sealed` (default):** salted SHA-256 commit-and-reveal for both Round-1 independent findings and voting rounds. Plaintext stays in each reviewer's private `0600` receipt outside the session directory until all commitments lock (or a commit cutoff runs).
  - **`coordinator`:** a trusted coordinator collects ballots out-of-band and imports the batch together once collection closes.
  - **`open`:** visible voting when explicitly selected.
- **Strict unanimity and target-bound acceptance:** missing voters and explicit `Abstain` votes are tracked separately and never satisfy unanimity. Acceptance rounds pin the target file, `--before` section, or `--package` manifest SHA-256; any subsequent artifact change marks sign-offs stale and reopens acceptance.

## Trust boundary

`consensus.py` coordinates cooperative reviewers sharing a local workspace. It does not authenticate reviewer names, cannot prevent an external process from modifying an artifact, and cannot stop a reviewer from deliberately reading a receipt path it has OS permission to read. See [`skills/llm-review-consensus/SKILL.md`](skills/llm-review-consensus/SKILL.md) and [`skills/llm-review-consensus/references/protocol.md`](skills/llm-review-consensus/references/protocol.md) for details.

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
session=./review-session

# 1. Initialize a sealed session
python3 "$helper" --dir "$session" init \
  --objective "Review report.md against the rubric" \
  --roster gpt,claude,gemini --mode sealed --artifact report.md

# 2. Check non-blocking status or regenerate readable view.md at any time
python3 "$helper" --dir "$session" status --json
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

Designed, implemented under disjoint file ownership (`SKILL.md` + `references/protocol.md`, `scripts/consensus.py`, and `scripts/test_consensus.py`), tested on Python 3.9.6 and 3.15.2, and accepted unanimously (3–0) via sealed commit-and-reveal ballots by GPT, Claude, and Gemini.
