# Review protocol

## Set up the session

Use `review-consensus/` when the user has not given a session path. Before initialization, check for an existing matching ledger, including a `.review-consensus/` sibling. Join the existing session if its objective and roster match the user's request. The designated host initializes a new session once. Give every invited chat its label, the absolute workspace and session paths, the session ID, the host, and the agreed source snapshot and criteria. Each reviewer confirms those details before submitting. An intentional second review needs its own identity and path.

Agree on the starting artifact and record its revision or absence. If several reviewers have drafts and the user has designated no base, each reviewer proposes from their own draft as an input to synthesis. Record who may integrate changes, which decisions belong to the user, and how long the panel should wait if someone is unavailable. Agree on separate commitment and reveal cutoffs when setting deadlines.

Run the helper with Python 3.9+ on a host with POSIX file locking. The session directory holds a ledger, `reviews/<reviewer>.md`, and a generated `view.md`. Each reviewer edits its own discussion file. Use the CLI for ledger updates and regenerate the view after publishing discussion. Preserve older findings and proposals when adding versions or withdrawing them.

## Enroll the reviewers and host

Use enrolled authentication for a new multi-chat review. Each reviewer generates a fresh private key and provides its verifier through the chat the user confirmed for that label. The trusted host binds each verifier to its label. A reviewer supplies their own key for CLI submissions and sign-offs. Advice obtained from another model goes in the reviewer's own notes. Launching another instance of a model does not enroll it in a review already underway.

```bash
helper=/absolute/path/to/llm-review-consensus/scripts/consensus.py
python3 "$helper" keygen --out /path/with/private/access/reviewer.key
```

Send only the verifier that `keygen` prints. The host gathers each verifier before `init`. Existing v1 ledgers can still be inspected with the new helper. Their `status --json` reports `next_action: "read_only"`. To continue their work using v2, start a new session and reference the earlier ledger in the objective or discussion.

Use a private key file or pass the key through stdin. Keep keys and receipt plaintext outside the shared session, prompts and logs. File mode `0600` restricts access by other OS users. When several chats run as the same OS user, use storage the other chats cannot access. The helper checks possession of the enrolled key for CLI submissions. Direct filesystem writes are within the trust boundary. Choose explicit cooperative mode only when the user agrees to label-only submissions.

The recorded host opens and voids rounds, processes cutoffs, imports coordinator batches and records ownership. When the host changes, the current host runs `pass-host --reviewer HOST --to SUCCESSOR` with their key. The reviewers verify the new host with `status`. When the host becomes unavailable without a handoff, ask for the user's direction and establish a replacement session with fresh enrollment and a link to the previous audit trail.

Give each reviewer a join prompt with its own label and instructions for sending the verifier. For example, send this to the enrolled reviewer chat with placeholders filled in.

> You are the enrolled reviewer `LABEL` for `SESSION_ID`. Use the workspace `ABSOLUTE_WORKSPACE` and session `ABSOLUTE_SESSION`. Verify both and the host `HOST` with `status`. Use your own private key and submit as `--reviewer LABEL`. Send only your verifier to the host through the confirmed channel. Your write area for discussion is `reviews/LABEL.md`. Review `BASE_REVISION` against `CRITERIA`.

## Choose a voting mode

| Mode | Submission and disclosure |
| --- | --- |
| Sealed (default) | Each reviewer retains the ballot and a fresh random nonce privately. The shared ledger receives the commitment hash. Once the commitments are locked, each reviewer reveals and the helper verifies their receipt. Share the tally and vote-revealing reasons after reveal closes. |
| Coordinator | The user or another authorized collector receives ballots through channels peers cannot read, then imports them together at close. A voting coordinator locks their own ballot before reading others' choices. |
| Open | Reviewers post ballots openly and can see earlier submissions. Record that the round used open voting. |

Sealed findings and sealed votes address different forms of exposure. Collect original findings before peer critique is available. For each decision, hold back the current choices and reasons while votes can still change. Previous rounds and the evidence needed to decide can be public. Once commitments lock, the ledger can receive individual reveals before the tally is released. Use coordinator mode when every reviewer must first see all ballots at the same time.

Keep unrevealed findings, vote choices, reasons, and receipts away from shared prompts, command logs, views, and files. An external path is private only when the other reviewers cannot read it. When private storage is unavailable, use a coordinator with appropriate access, or use open voting with authorization. If secrecy is required and the host cannot provide it, keep the sealed round pending.

## Run a round

Use the helper from the loaded skill directory and the canonical absolute session path. Use absolute artifact paths across chats, or agree on one working directory for all commands that use relative paths. The host sets the verifier variables to the values collected from the corresponding enrolled chats. Use `--help` on a command for its exact arguments.

```bash
session=/absolute/workspace/path/review-consensus
gpt_key=/path/with/private/access/gpt.key
python3 "$helper" --dir "$session" init \
  --objective 'Review report.md against the submitted rubric' \
  --roster gpt,claude,gemini --host gpt --mode sealed \
  --artifact /absolute/workspace/path/report.md \
  --verifier "gpt=$gpt_verifier" --verifier "claude=$claude_verifier" \
  --verifier "gemini=$gemini_verifier"
```

For independent findings, freeze the source and rubric and have the reviewers write privately. Each finding should give an ID, location, observed problem, checkable evidence, and a proposed fix. Open a findings round and have each reviewer seal their own findings. The helper publishes their findings in their review file after a valid reveal. For an open findings round, write to your own file and run `submit-findings`. For coordinator-held findings, the coordinator releases the collected findings after the submission cutoff. Use `--mode` on `open-round` when the session needs a different mode for a specific round.

```bash
python3 "$helper" --dir "$session" open-round --round 1 --kind findings \
  --reviewer gpt --key-file "$gpt_key" \
  --prompt 'Find issues in the pinned report against the rubric.'
python3 "$helper" --dir "$session" seal --round 1 --reviewer gpt \
  --key-file "$gpt_key" \
  --findings /path/with/private/access/findings.md \
  --receipt /path/with/private/access/round-1.receipt
```

Once findings are revealed, reconcile overlapping proposals and post draft options for factual and wording checks. Cite the exact source for factual claims. Keep voting intentions private during this review. Publish alternatives as distinct options and freeze the final wording when the host opens the ballot. A finding can be valid while its proposed fix still needs work.

For an ordinary ballot, supply a JSON array of frozen options. Include any prerequisite or exact replacement in the option text so every reviewer decides on the same proposal.

```json
[{"id": "F01-fix-v1", "item": "F01-fix", "text": "Define the reported denominator in the caption.", "evidence": "report.md:18"}]
```

```bash
python3 "$helper" --dir "$session" open-round \
  --reviewer gpt --key-file "$gpt_key" \
  --round 2 --kind ballot --items /path/to/options.json
python3 "$helper" --dir "$session" seal --round 2 --reviewer gpt \
  --key-file "$gpt_key" \
  --vote F01-fix-v1=Agree --receipt /path/with/private/access/round-2.receipt
python3 "$helper" --dir "$session" status --reviewer gpt --json
```

Each reviewer waits using the host's wait mechanism, then checks `status` again. If the JSON response has `busy: true`, wait and retry. Once the commitment phase closes, run `reveal` with your key and the same reviewer, round, and receipt. The host can run `close-round`, and any reviewer can inspect `tally`. A host-issued `close-round --cutoff` ends the active phase. During commitment collection it freezes submissions and lets committed reviewers reveal. During reveal it closes the ballot. Missing or abstaining votes leave an item unresolved under unanimity. Share vote-revealing reasons after the reveal phase closes.

Use `vote` with your key and the same `--round`, `--reviewer`, and `--vote` arguments for an open ballot. After coordinator collection closes, the host runs `import-batch --round 2 --file /path/to/ballots.json` using the host credential. The JSON maps reviewer names to complete item-to-choice objects. The helper marks roster members absent from the batch as missing.

```json
{
  "gpt": {"F01-fix-v1": "Agree"},
  "claude": {"F01-fix-v1": "Disagree"},
  "gemini": {"F01-fix-v1": "Abstain"}
}
```

Give changed options a new version ID and keep their stable `item` lineage. IDs such as `F01-v1` and `F01-v2` share a lineage when no `item` is supplied. A revote may reuse an identical option ID. Every round needs fresh votes. The amendment allowance is counted per item, so unrelated items can enter later with their full allowance. An option is adopted when everyone agrees and rejected when everyone disagrees. At the amendment limit, report the unresolved item. If the user directs another ballot, the host records that direction using `user-decision --round N --text TEXT` before reopening the item.

## Wait or repair a round

Refresh `view.md` after publishing discussion or a round transition. Timer-capable hosts can poll `status --reviewer LABEL --json` with their own scheduler. Hosts with a blocking shell can also use `wait --reviewer LABEL --timeout SECONDS --json` with a timeout from 1 to 3600 seconds. Read `next_action` or `timed_out` and recheck before submitting. When a chat pauses between turns, report the completed step and the labels still needed so the user can resume it in the right phase.

If a ballot is disavowed or a round is invalid, the host records `void-round --round N --reason TEXT` and reopens the affected options in a fresh round. The original events remain in the ledger and its tally is marked void. Base edits and sign-offs on the replacement ballot. A voided round is excluded from the amendment allowance. For ordinary sealed cutoffs, `missing_reasons` distinguishes `not_committed` from `not_revealed`. The host can use `incident --text TEXT` to record a confirmed report with the minimum necessary facts and no private ballot contents or credentials.

The v2 `tally --json` response includes `round`, `void`, `missing_reasons`, and the `items` array of decisions. Each item records its lineage, votes, outcome, and separate `ballots` and `amendments` counts. The first ballot has zero amendments. An incomplete sealed round that is voided keeps partial reveals out of the tally. The generated view identifies sign-offs from a voided acceptance as historical.

## Implement and sign off

After adoption or explicit user direction, the host assigns each artifact to its editor with `assign`. Use one integrator where fixes collide. Resolve a pre-assignment change reported in `artifact_warnings` with the host before using that version as the base. Check the current fingerprint before editing a shared file. Report the applied proposal IDs, checks, and any outstanding owner work. If a completion round is useful, use `--target` to pin the version checked. Ask a reviewer who did not integrate to verify the merged artifact independently before acceptance.

Use `fingerprint` on the completed artifact. For a section delimited by a unique heading, fingerprint the exact bytes before that heading with `--before`. For a package directory use `fingerprint PATH --package --show`. It prints the sorted manifest of relative paths and SHA-256 values, followed by the digest of the manifest. The helper omits hidden entries and `__pycache__`. Check that the manifest covers the intended deliverables before collecting approval.

Write the fingerprint and criteria into the frozen acceptance option. Open the next round with `--kind acceptance --items PATH --target ARTIFACT`. Use the same `--before` or `--package` flag as for `fingerprint`. Before voting, compare the digest you verified with the pinned target shown by `status --json` or in the view generated by `render`.

After unanimous acceptance in the tally, each reviewer uses their own key to record `signoff --reviewer LABEL --artifact ARTIFACT --sha DIGEST --vote Accept`. Use the exact target and flags from the acceptance round. `status` reports `awaiting_signoffs` while receipts are outstanding and `accepted` once the round has unanimous current approvals. If the artifact changes, recompute the fingerprint, open a new acceptance round, and collect fresh votes and receipts.
