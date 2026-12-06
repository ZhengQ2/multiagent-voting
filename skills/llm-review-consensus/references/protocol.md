# Review protocol

## Set up the session

Share the workspace path, the session directory, and each reviewer's assigned label with the invited reviewers. Use the same source snapshot, criteria, and evidence for everyone. Record who can integrate edits, which decisions belong to the user, and how long the panel should wait if someone is missing. Leave the round pending when the user requests continued waiting. If the user sets a cutoff, identify when commitments close and when reveals close.

Run the helper with Python 3.9+ on a host with POSIX file locking. The session directory holds a ledger, `reviews/<reviewer>.md`, and a generated `view.md`. Each reviewer edits its own discussion file. Use the CLI for ledger updates and regenerate the view after publishing discussion. Preserve older findings and proposals when adding versions or withdrawing them.

## Choose a voting mode

| Mode | Submission and disclosure |
| --- | --- |
| Sealed (default) | Each reviewer retains the ballot and a fresh random nonce privately. The shared ledger receives the commitment hash. Once the commitments are locked, each reviewer reveals and the helper verifies their receipt. Share the tally and vote-revealing reasons after reveal closes. |
| Coordinator | The user or another authorized collector receives ballots through channels peers cannot read, then imports them together at close. A voting coordinator locks their own ballot before reading others' choices. |
| Open | Reviewers post ballots openly and can see earlier submissions. Record that the round used open voting. |

Sealed findings and sealed votes address different forms of exposure. Collect original findings before peer critique is available. For each decision, hold back the current choices and reasons while votes can still change. Previous rounds and the evidence needed to decide can be public. Once commitments lock, the ledger can receive individual reveals before the tally is released. Use coordinator mode when every reviewer must first see all ballots at the same time.

Keep unrevealed findings, vote choices, reasons, and receipts away from shared prompts, command logs, views, and files. An external path is private only when the other reviewers cannot read it. When private storage is unavailable, use a coordinator with appropriate access, or use open voting with authorization. If secrecy is required and the host cannot provide it, keep the sealed round pending.

## Run a round

From the repository root, set the helper and session paths. Use `--help` on a command for its exact arguments.

```bash
helper=pilot/skills/llm-review-consensus/scripts/consensus.py
session=pilot/review-example
python3 "$helper" --dir "$session" init \
  --objective 'Review report.md against the submitted rubric' \
  --roster gpt,claude,gemini --mode sealed --artifact report.md
```

For independent findings, freeze the source and rubric and have the reviewers write privately. Each finding should give an ID, location, observed problem, checkable evidence, and a proposed fix. Open a findings round and have each reviewer seal their own findings. The helper publishes their findings in their review file after a valid reveal. For an open findings round, write to your own file and run `submit-findings`. For coordinator-held findings, the coordinator releases the collected findings after the submission cutoff. Use `--mode` on `open-round` when the session needs a different mode for a specific round.

```bash
python3 "$helper" --dir "$session" open-round --round 1 --kind findings \
  --prompt 'Find issues in the pinned report against the rubric.'
python3 "$helper" --dir "$session" seal --round 1 --reviewer gpt \
  --findings /path/with/private/access/findings.md \
  --receipt /path/with/private/access/round-1.receipt
```

Once findings are revealed, publish any alternatives as distinct options. Keep user-only decisions recorded as such. A finding can be valid while its proposed fix still needs work.

For an ordinary ballot, supply a JSON array of frozen options. Include any prerequisite or exact replacement in the option text so every reviewer decides on the same proposal.

```json
[{"id": "F01-fix-v1", "text": "Define the reported denominator in the caption."}]
```

```bash
python3 "$helper" --dir "$session" open-round \
  --round 2 --kind ballot --items /path/to/options.json
python3 "$helper" --dir "$session" seal --round 2 --reviewer gpt \
  --vote F01-fix-v1=Agree --receipt /path/with/private/access/round-2.receipt
python3 "$helper" --dir "$session" status --reviewer gpt --json
```

Each reviewer waits using the host's wait mechanism, then checks `status` again. If the JSON response has `busy: true`, the ledger is being written. Wait and retry `status`. Once the commitment phase closes, run `reveal` with the same reviewer, round, and receipt. Use `close-round --round 2` and `tally --round 2` after reveals arrive. `close-round --round 2 --cutoff` closes the active phase. If reviewers are still committing, it freezes commitments and gives those who committed a chance to reveal. If the round is revealing, it closes the ballot. Missing or abstaining votes leave an item unresolved under unanimity. Keep reasons out of the discussion files until the reveal phase closes.

Use `vote` with the same `--round`, `--reviewer`, and `--vote` arguments for an open ballot. In coordinator mode, only the coordinator runs `import-batch --round 2 --file /path/to/ballots.json` after collection closes. The JSON maps reviewer names to complete item-to-choice objects. The helper marks roster members absent from the batch as missing.

```json
{
  "gpt": {"F01-fix-v1": "Agree"},
  "claude": {"F01-fix-v1": "Disagree"},
  "gemini": {"F01-fix-v1": "Abstain"}
}
```

Label changes to option wording with a new version and collect fresh votes on the changed option. Preserve previous ballots and reasons. An option is adopted when everyone agrees and rejected when everyone disagrees. Withdrawing a proposal removes it from future ballots while preserving its history. If dissent remains, record the check or proposed revision that could resolve it. At the agreed amendment limit, report deferred items and any decision the user needs to make.

## Implement and sign off

After authorization and adoption, assign each artifact to its editor with `assign`. Use a single integrator where fixes collide. Before editing a shared file, compare its current fingerprint with the one the editor read. If it changed, reload it and reconcile the edits before writing. Report the applied proposal IDs, checks, and any outstanding owner work in the completion round.

Use `fingerprint` on the completed artifact. For a section delimited by a unique heading, fingerprint the exact bytes before that heading with `--before`. For a package directory use `fingerprint PATH --package --show`. It prints the sorted manifest of relative paths and SHA-256 values, followed by the digest of the manifest. The helper omits hidden entries and `__pycache__`. Check that the manifest covers the intended deliverables before collecting approval.

Write the fingerprint and criteria into the frozen acceptance option. Open the next round with `--kind acceptance --items PATH --target ARTIFACT`. Use the same `--before` or `--package` flag as for `fingerprint`. Before voting, compare the digest you verified with the pinned target shown by `status --json` or in the view generated by `render`.

After unanimous acceptance in the tally, record each approval with `signoff --reviewer LABEL --artifact ARTIFACT --sha DIGEST --vote Accept`. Use the exact target and flags from the acceptance round. `status` reports `awaiting_signoffs` while receipts are outstanding and `accepted` once the round has unanimous current approvals. If the artifact changes, recompute the fingerprint, open a new acceptance round, and collect fresh votes and receipts.
