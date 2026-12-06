---
name: llm-review-consensus
description: Coordinate an invited panel of LLM reviewers on a shared artifact using independent findings, versioned ballots, assigned fixes, and unanimous sign-off on a specific revision. Use when the user asks multiple reviewers to critique, deliberate, vote, or agree before accepting work.
---

# LLM review consensus

Use the reviewers the user invited. Read [the protocol reference](references/protocol.md) for the shared session, voting modes, and commands. All reviewers use the same session and keep discussion in their own files. Use [the local CLI](scripts/consensus.py) for the ledger and generated view.

1. **Set up the review.** Record the objective, source revision, rubric or acceptance checks, roster, voting mode, edit scope, and stopping condition. Default to sealed commit-and-reveal when reviewers can keep receipts private. Use a trusted coordinator with private channels when votes need batch disclosure. Use open voting when authorized and record the actual mode.
2. **Gather independent findings.** Review the same source in separate contexts. Keep initial findings private until submissions lock. Give each finding a stable ID, evidence, and a concrete fix. Publish findings at the reveal barrier, then reconcile duplicates and turn findings and fixes into separate ballot rows.
3. **Vote and amend.** Freeze the exact wording for each round. Commit each ballot before opening the reveal phase and hold vote-revealing reasons until reveal closes. Record each reviewer's actual vote. Resolve dissent with evidence or a new version and a fresh ballot. Unanimity requires every roster member's vote. Keep unresolved items visible if a cutoff or amendment limit is reached.
4. **Apply approved fixes within scope.** Record edit owners before writing. Give disjoint files to their owners and overlapping work to one integrator. Each owner reports completion and checks. Verify the merged artifact against the agreed rubric.
5. **Accept one revision.** Pin the final fingerprint and have each reviewer verify the same revision. Use a sealed acceptance ballot when required, then record sign-offs against that fingerprint. Reopen affected approvals if the artifact changes. Report the actual outcome and any unresolved votes.

The helper coordinates cooperative reviewers. A receipt is private only if peers cannot read its storage or see it in shared output. Reviewer names are self-reported and edit ownership is an agreement enforced by the reviewers. User-reserved decisions, including publication and submission, remain with the user.
