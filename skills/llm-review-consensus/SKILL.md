---
name: llm-review-consensus
description: Coordinate an invited panel of LLM reviewers on a shared artifact using independent findings, versioned ballots, assigned fixes, and unanimous sign-off on a specific revision. Use when the user asks multiple reviewers to critique, deliberate, vote, or agree before accepting work.
---

# LLM review consensus

Use the chats the user enrolled. Read [the protocol reference](references/protocol.md) for setup, credentials, and commands. Use [the local CLI](scripts/consensus.py) for the ledger and generated view.

1. **Set up one session.** Confirm the canonical path, session ID, host, roster, base artifact, criteria, and stopping rule before anyone writes. The host enrolls one credential per reviewer through the confirmed chats and opens rounds. Each reviewer acts under their own credential and writes their own notes. Default to sealed commit-and-reveal when receipts can be kept private.
2. **Gather independent findings.** Review the agreed source in separate contexts. Keep findings private until submissions lock. Give each finding an ID, source evidence, and a concrete fix. After reveal, reconcile overlaps and check factual wording before the host freezes separate finding and fix options. Advice from another model belongs in your own notes. Only the enrolled reviewer can cast their ballot.
3. **Vote and amend.** Pin exact wording and use the same item lineage for amendments. Hold vote-revealing reasons until reveal closes. Unanimity requires every roster member's vote. Void an invalid round with a recorded reason and open a replacement. Voids preserve the audit trail and leave the per-item amendment allowance available.
4. **Apply approved fixes within scope.** Record edit owners before writing. Give disjoint files to their owners and overlapping work to one integrator. Each owner reports completion and checks. Verify the merged artifact against the agreed rubric.
5. **Accept one revision.** Pin the final fingerprint and have each reviewer verify the same revision. Use a sealed acceptance ballot when required, then record sign-offs against that fingerprint. Reopen affected approvals if the artifact changes. Report the actual outcome and any unresolved votes.

Refresh the generated view after publishing notes and moving between rounds. Use `status` with your host's timer or the optional bounded `wait`. If the host changes, use the recorded handoff. Credential checks verify possession of the key enrolled for a chat. Private storage and trusted control of the shared ledger are separate requirements. User-reserved decisions, including publication and submission, remain with the user.

For a small review, use one findings round, one ballot, one integrator, and one acceptance round. Amend only disputed items. Have a non-integrating reviewer record their check of the merged artifact against the criteria before acceptance.
