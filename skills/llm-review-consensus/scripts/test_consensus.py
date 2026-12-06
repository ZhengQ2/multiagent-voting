#!/usr/bin/env python3
"""Independent black-box behavioral test suite for llm-review-consensus.

Exercises scripts/consensus.py solely through its CLI interface and verifies
documentation-to-CLI consistency against SKILL.md and references/protocol.md.
Standard library only (Python 3.9+); no network access.
"""
import concurrent.futures
import fcntl
import hashlib
import json
import os
import pathlib
import re
import stat
import subprocess
import sys
import tempfile
import unittest

SKILL_DIR = pathlib.Path(__file__).resolve().parent.parent
CLI_PATH = SKILL_DIR / "scripts" / "consensus.py"
SKILL_MD = SKILL_DIR / "SKILL.md"
PROTOCOL_MD = SKILL_DIR / "references" / "protocol.md"


def run_cli(*args, cwd=None):
    return subprocess.run(
        [sys.executable, str(CLI_PATH), *[str(a) for a in args]],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


def sha256_file(path):
    return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()


class ConsensusTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="consensus-test-")
        self.root = pathlib.Path(self._tmp.name)
        self.session = self.root / "session"
        self.private = self.root / "private"
        self.private.mkdir()
        self.artifact = self.root / "report.md"
        self.artifact.write_text("# Report\n\nBody text.\n\n## Sign-off\nPending\n", encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def cli(self, *args, use_dir=True):
        prefix = ["--dir", str(self.session)] if use_dir else []
        return run_cli(*prefix, *args)

    def assertOk(self, proc, msg=None):
        detail = f"rc={proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
        if msg:
            detail = f"{msg}\n{detail}"
        self.assertEqual(proc.returncode, 0, detail)
        return proc

    def assertRefused(self, proc, substring=None):
        detail = f"expected exit 2 (Refused), got rc={proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
        self.assertEqual(proc.returncode, 2, detail)
        self.assertNotIn("Traceback (most recent call last):", proc.stderr, detail)
        if substring:
            self.assertIn(substring.lower(), proc.stderr.lower(), detail)
        return proc

    def write_items(self, name, items):
        path = self.root / name
        path.write_text(json.dumps(items), encoding="utf-8")
        return path

    def init_session(self, mode="sealed", roster="gpt,claude,gemini", max_amend=2):
        return self.assertOk(
            self.cli(
                "init",
                "--objective",
                "Verify review workflow",
                "--roster",
                roster,
                "--mode",
                mode,
                "--max-amend",
                str(max_amend),
                "--artifact",
                str(self.artifact),
            )
        )

    def get_status(self, reviewer=None):
        args = ["status", "--json"]
        if reviewer is not None:
            args = ["status", "--reviewer", reviewer, "--json"]
        proc = self.assertOk(self.cli(*args))
        return json.loads(proc.stdout)

    def get_tally(self, round_num):
        proc = self.assertOk(self.cli("tally", "--round", str(round_num), "--json"))
        return json.loads(proc.stdout)


class TestSessionAndValidation(ConsensusTestBase):
    def test_init_creates_session_and_refuses_bad_inputs(self):
        self.init_session()
        self.assertTrue((self.session / "session.json").is_file())
        self.assertTrue((self.session / "ledger.jsonl").is_file())
        for name in ("gpt", "claude", "gemini"):
            self.assertTrue((self.session / "reviews" / f"{name}.md").is_file())

        # Duplicate init refused
        self.assertRefused(
            self.cli("init", "--objective", "Again", "--roster", "gpt,claude"),
            "already exists",
        )
        # Missing --dir refused
        self.assertRefused(
            self.cli("status", use_dir=False),
            "--dir",
        )
        # Invalid roster (single member, duplicate, bad chars)
        bad_dir = self.root / "bad1"
        self.assertRefused(run_cli("--dir", str(bad_dir), "init", "--objective", "x", "--roster", "onlyone"))
        bad_dir2 = self.root / "bad2"
        self.assertRefused(run_cli("--dir", str(bad_dir2), "init", "--objective", "x", "--roster", "a,a"))
        bad_dir3 = self.root / "bad3"
        self.assertRefused(run_cli("--dir", str(bad_dir3), "init", "--objective", "x", "--roster", "a,../b"))
        bad_dir4 = self.root / "bad4"
        self.assertRefused(
            run_cli("--dir", str(bad_dir4), "init", "--objective", "x", "--roster", "a,b", "--max-amend", "-1")
        )

    def test_open_round_sequence_and_item_validation(self):
        self.init_session()
        items = self.write_items("items.json", [{"id": "P01", "text": "Fix table denominator."}])

        # Wrong starting round number
        self.assertRefused(self.cli("open-round", "--round", "2", "--kind", "ballot", "--items", str(items)))
        # Findings round rejects --items
        self.assertRefused(self.cli("open-round", "--round", "1", "--kind", "findings", "--items", str(items)))
        # Ballot round requires --items
        self.assertRefused(self.cli("open-round", "--round", "1", "--kind", "ballot"))

        # Bad item schemas refused cleanly
        empty = self.write_items("empty.json", [])
        self.assertRefused(self.cli("open-round", "--round", "1", "--kind", "ballot", "--items", str(empty)))
        dup = self.write_items("dup.json", [{"id": "P01", "text": "a"}, {"id": "P01", "text": "b"}])
        self.assertRefused(self.cli("open-round", "--round", "1", "--kind", "ballot", "--items", str(dup)))
        extra = self.write_items("extra.json", [{"id": "P01", "text": "a", "extra": 1}])
        self.assertRefused(self.cli("open-round", "--round", "1", "--kind", "ballot", "--items", str(extra)))

        # Missing or malformed input JSON files should be cleanly refused (exit 2), not traceback
        missing_file = self.root / "does-not-exist.json"
        self.assertRefused(self.cli("open-round", "--round", "1", "--kind", "ballot", "--items", str(missing_file)))
        malformed = self.root / "bad.json"
        malformed.write_text("{not valid json", encoding="utf-8")
        self.assertRefused(self.cli("open-round", "--round", "1", "--kind", "ballot", "--items", str(malformed)))

        # Valid open-round stores option text hash and blocks opening round 2 while round 1 is incomplete
        self.assertOk(self.cli("open-round", "--round", "1", "--kind", "ballot", "--items", str(items)))
        self.assertRefused(self.cli("open-round", "--round", "2", "--kind", "ballot", "--items", str(items)))
        events = [json.loads(ln) for ln in (self.session / "ledger.jsonl").read_text(encoding="utf-8").splitlines()]
        open_ev = events[-1]
        self.assertEqual(open_ev["type"], "open_round")
        self.assertEqual(
            open_ev["items"][0]["sha"],
            hashlib.sha256("Fix table denominator.".encode("utf-8")).hexdigest(),
        )

    def test_status_refuses_unknown_reviewer(self):
        self.init_session()
        items = self.write_items("items.json", [{"id": "P01", "text": "Check claim."}])
        self.assertOk(self.cli("open-round", "--round", "1", "--kind", "ballot", "--items", str(items)))
        self.assertRefused(self.cli("status", "--reviewer", "stranger", "--json"))


class TestSealedFindingsAndBallots(ConsensusTestBase):
    def test_sealed_findings_round_hides_until_reveal_and_publishes_to_review_files(self):
        self.init_session(mode="sealed")
        self.assertOk(
            self.cli("open-round", "--round", "1", "--kind", "findings", "--prompt", "Audit report.md independently")
        )

        # Receipt inside session folder (direct and via symlink) must be refused
        f_gpt = self.private / "gpt_findings.md"
        f_gpt.write_text("- F01: Denominator unclear in Table 1.\n", encoding="utf-8")
        self.assertRefused(
            self.cli(
                "seal",
                "--round",
                "1",
                "--reviewer",
                "gpt",
                "--findings",
                str(f_gpt),
                "--receipt",
                str(self.session / "leak.receipt"),
            )
        )
        link_in = self.private / "sneaky_link"
        os.symlink(self.session, link_in)
        self.assertRefused(
            self.cli(
                "seal",
                "--round",
                "1",
                "--reviewer",
                "gpt",
                "--findings",
                str(f_gpt),
                "--receipt",
                str(link_in / "leak.receipt"),
            )
        )

        # Missing findings file should be cleanly refused (exit 2)
        self.assertRefused(
            self.cli(
                "seal",
                "--round",
                "1",
                "--reviewer",
                "gpt",
                "--findings",
                str(self.private / "missing.md"),
                "--receipt",
                str(self.private / "gpt.r1.receipt"),
            )
        )

        receipts = {}
        for who, text in [
            ("gpt", "- F01: Denominator unclear in Table 1.\n"),
            ("claude", "- F02: Appendix caption mismatches text.\n"),
            ("gemini", "- F03: Missing regression baseline note.\n"),
        ]:
            src = self.private / f"{who}_f.md"
            src.write_text(text, encoding="utf-8")
            rcpt = self.private / f"{who}.r1.receipt"
            receipts[who] = rcpt
            self.assertOk(
                self.cli("seal", "--round", "1", "--reviewer", who, "--findings", str(src), "--receipt", str(rcpt))
            )
            # Check strict 0600 permissions on private receipt
            mode_bits = stat.S_IMODE(rcpt.stat().st_mode)
            self.assertEqual(mode_bits, 0o600)
            if who == "gpt":
                # Premature reveal refused before all commitments land
                self.assertRefused(self.cli("reveal", "--round", "1", "--reviewer", "gpt", "--receipt", str(rcpt)))
                st_gpt = self.get_status("gpt")
                st_claude = self.get_status("claude")
                self.assertEqual(st_gpt["phase"], "committing")
                self.assertEqual(st_gpt["next_action"], "wait")
                self.assertEqual(st_claude["next_action"], "submit_findings")
                # Neither ledger nor rendered view leaks findings plaintext before reveal
                self.assertNotIn("Denominator unclear", (self.session / "ledger.jsonl").read_text(encoding="utf-8"))
                self.assertOk(self.cli("render"))
                self.assertNotIn("Denominator unclear", (self.session / "view.md").read_text(encoding="utf-8"))

        # All committed -> phase is revealing
        st = self.get_status("gpt")
        self.assertEqual(st["phase"], "revealing")
        self.assertEqual(st["next_action"], "reveal")

        # Tampered receipt refused
        tampered = self.private / "tampered.receipt"
        tampered.write_text(receipts["gpt"].read_text(encoding="utf-8") + "extra\n", encoding="utf-8")
        self.assertRefused(self.cli("reveal", "--round", "1", "--reviewer", "gpt", "--receipt", str(tampered)))

        # Reveal all three
        for who in ("gpt", "claude", "gemini"):
            self.assertOk(self.cli("reveal", "--round", "1", "--reviewer", who, "--receipt", str(receipts[who])))

        # Findings published into reviewer-owned files and rendered view
        self.assertIn("Denominator unclear", (self.session / "reviews" / "gpt.md").read_text(encoding="utf-8"))
        self.assertIn("Appendix caption", (self.session / "reviews" / "claude.md").read_text(encoding="utf-8"))
        self.assertIn("regression baseline", (self.session / "reviews" / "gemini.md").read_text(encoding="utf-8"))
        self.assertOk(self.cli("render"))
        view = (self.session / "view.md").read_text(encoding="utf-8")
        self.assertIn("Denominator unclear", view)
        self.assertIn("Appendix caption", view)
        self.assertIn("regression baseline", view)

        # Tally refused on findings round; status directs to amend/ballot
        self.assertRefused(self.cli("tally", "--round", "1"))
        st_done = self.get_status("gpt")
        self.assertEqual(st_done["phase"], "complete")
        self.assertEqual(st_done["next_action"], "amend")

    def test_sealed_ballot_security_unanimity_abstain_and_escalation(self):
        self.init_session(mode="sealed", max_amend=1)
        items = self.write_items(
            "ballot1.json",
            [
                {"id": "I1", "text": "Adopt change 1"},
                {"id": "I2", "text": "Drop change 2"},
                {"id": "I3", "text": "Third proposal"},
                {"id": "I4", "text": "Fourth proposal"},
            ],
        )
        self.assertOk(self.cli("open-round", "--round", "1", "--kind", "ballot", "--items", str(items)))

        # Open-mode command refused on sealed round
        self.assertRefused(
            self.cli("vote", "--round", "1", "--reviewer", "gpt", "--vote", "I1=Agree", "I2=Agree", "I3=Agree", "I4=Agree")
        )
        # Missing item or invalid vote value refused
        self.assertRefused(
            self.cli(
                "seal",
                "--round",
                "1",
                "--reviewer",
                "gpt",
                "--vote",
                "I1=Agree",
                "--receipt",
                str(self.private / "bad1.receipt"),
            )
        )
        self.assertRefused(
            self.cli(
                "seal",
                "--round",
                "1",
                "--reviewer",
                "gpt",
                "--vote",
                "I1=Yes",
                "I2=Agree",
                "I3=Agree",
                "I4=Agree",
                "--receipt",
                str(self.private / "bad2.receipt"),
            )
        )

        ballots = {
            "gpt": ["I1=Agree", "I2=Disagree", "I3=Agree", "I4=Agree"],
            "claude": ["I1=Agree", "I2=Disagree", "I3=Agree", "I4=Disagree"],
            "gemini": ["I1=Agree", "I2=Disagree", "I3=Abstain", "I4=Agree"],
        }
        receipts = {}
        for who, votes in ballots.items():
            rcpt = self.private / f"{who}.b1.receipt"
            receipts[who] = rcpt
            self.assertOk(self.cli("seal", "--round", "1", "--reviewer", who, "--vote", *votes, "--receipt", str(rcpt)))
            # Duplicate commit refused
            self.assertRefused(
                self.cli(
                    "seal",
                    "--round",
                    "1",
                    "--reviewer",
                    who,
                    "--vote",
                    *votes,
                    "--receipt",
                    str(self.private / f"{who}.dup.receipt"),
                )
            )
            if who != "gemini":
                # Premature reveal and tally refused
                self.assertRefused(self.cli("reveal", "--round", "1", "--reviewer", who, "--receipt", str(rcpt)))
                self.assertRefused(self.cli("tally", "--round", "1"))

        # Plaintext votes must not appear in ledger or view before reveal
        ledger_before = (self.session / "ledger.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("Abstain", ledger_before)
        self.assertNotIn("Disagree", ledger_before)
        self.assertOk(self.cli("render"))
        view_before = (self.session / "view.md").read_text(encoding="utf-8")
        self.assertIn("3/3 committed, 0/3 revealed", view_before)
        self.assertNotIn("Abstain", view_before)

        # Wrong nonce / altered receipt refused; wrong reviewer refused
        bad_nonce = self.private / "bad_nonce.receipt"
        bad_nonce.write_text(
            re.sub(r"nonce=[0-9a-f]{32}", "nonce=" + "0" * 32, receipts["gpt"].read_text(encoding="utf-8")),
            encoding="utf-8",
        )
        self.assertRefused(self.cli("reveal", "--round", "1", "--reviewer", "gpt", "--receipt", str(bad_nonce)))
        self.assertRefused(self.cli("reveal", "--round", "1", "--reviewer", "claude", "--receipt", str(receipts["gpt"])))

        # Partial reveal still refuses tally and hides votes in render
        self.assertOk(self.cli("reveal", "--round", "1", "--reviewer", "gpt", "--receipt", str(receipts["gpt"])))
        self.assertRefused(self.cli("tally", "--round", "1"))
        self.assertOk(self.cli("render"))
        self.assertIn("3/3 committed, 1/3 revealed", (self.session / "view.md").read_text(encoding="utf-8"))

        # Complete reveals
        self.assertOk(self.cli("reveal", "--round", "1", "--reviewer", "claude", "--receipt", str(receipts["claude"])))
        self.assertOk(self.cli("reveal", "--round", "1", "--reviewer", "gemini", "--receipt", str(receipts["gemini"])))
        # Duplicate reveal refused
        self.assertRefused(self.cli("reveal", "--round", "1", "--reviewer", "gemini", "--receipt", str(receipts["gemini"])))

        tally = {row["id"]: row for row in self.get_tally(1)}
        self.assertEqual(tally["I1"]["outcome"], "adopted")
        self.assertEqual(tally["I2"]["outcome"], "rejected")
        # 2 Agree + 1 Abstain must NOT be adopted under unanimity
        self.assertEqual(tally["I3"]["outcome"], "open")
        self.assertEqual(tally["I3"]["votes"]["gemini"], "Abstain")
        self.assertEqual(tally["I4"]["outcome"], "open")
        self.assertEqual(self.get_status("gpt")["next_action"], "amend")

        # Round 2 (amendment 1, hits max_amend=1) still split -> escalate
        items2 = self.write_items("ballot2.json", [{"id": "I4-v2", "text": "Revised proposal 4"}])
        self.assertOk(self.cli("open-round", "--round", "2", "--kind", "ballot", "--items", str(items2)))
        # Stale round 1 receipt refused on round 2
        r2_votes = {"gpt": "I4-v2=Agree", "claude": "I4-v2=Disagree", "gemini": "I4-v2=Agree"}
        r2_rcpts = {}
        for who, v in r2_votes.items():
            rcpt = self.private / f"{who}.b2.receipt"
            r2_rcpts[who] = rcpt
            self.assertOk(self.cli("seal", "--round", "2", "--reviewer", who, "--vote", v, "--receipt", str(rcpt)))
        self.assertRefused(self.cli("reveal", "--round", "2", "--reviewer", "gpt", "--receipt", str(receipts["gpt"])))
        for who in ("gpt", "claude", "gemini"):
            self.assertOk(self.cli("reveal", "--round", "2", "--reviewer", who, "--receipt", str(r2_rcpts[who])))

        tally2 = self.get_tally(2)
        self.assertEqual(tally2[0]["outcome"], "escalate")
        self.assertEqual(self.get_status("gpt")["next_action"], "escalate")


class TestCutoffsAndModes(ConsensusTestBase):
    def test_two_sealed_cutoffs_commit_then_reveal(self):
        self.init_session(mode="sealed")
        items = self.write_items("items.json", [{"id": "P01", "text": "Fix bug."}])
        self.assertOk(self.cli("open-round", "--round", "1", "--kind", "ballot", "--items", str(items)))

        r_gpt = self.private / "gpt.rcpt"
        r_claude = self.private / "claude.rcpt"
        self.assertOk(self.cli("seal", "--round", "1", "--reviewer", "gpt", "--vote", "P01=Agree", "--receipt", str(r_gpt)))
        self.assertOk(
            self.cli("seal", "--round", "1", "--reviewer", "claude", "--vote", "P01=Agree", "--receipt", str(r_claude))
        )

        # close-round without --cutoff refused while incomplete
        self.assertRefused(self.cli("close-round", "--round", "1"))

        # 1st cutoff closes commitments: marks gemini missing, blocks late commit, unlocks reveals for gpt & claude
        self.assertOk(self.cli("close-round", "--round", "1", "--cutoff"))
        self.assertRefused(
            self.cli(
                "seal",
                "--round",
                "1",
                "--reviewer",
                "gemini",
                "--vote",
                "P01=Agree",
                "--receipt",
                str(self.private / "late.rcpt"),
            )
        )
        st = self.get_status("gpt")
        self.assertEqual(st["phase"], "revealing")
        self.assertEqual(st["waiting_on"], ["gpt", "claude"])
        self.assertEqual(st["next_action"], "reveal")

        # Only gpt reveals; claude never reveals -> 2nd cutoff closes reveals
        self.assertOk(self.cli("reveal", "--round", "1", "--reviewer", "gpt", "--receipt", str(r_gpt)))
        self.assertRefused(self.cli("tally", "--round", "1"))
        self.assertOk(self.cli("close-round", "--round", "1", "--cutoff"))

        tally = self.get_tally(1)[0]
        self.assertEqual(tally["votes"], {"gpt": "Agree", "claude": "missing", "gemini": "missing"})
        self.assertEqual(tally["outcome"], "open")

    def test_reveal_cutoff_when_all_committed_closes_reveals_in_one_step(self):
        self.init_session(mode="sealed")
        items = self.write_items("items.json", [{"id": "P01", "text": "Fix bug."}])
        self.assertOk(self.cli("open-round", "--round", "1", "--kind", "ballot", "--items", str(items)))

        rcpts = {}
        for who in ("gpt", "claude", "gemini"):
            rcpts[who] = self.private / f"{who}.rcpt"
            self.assertOk(
                self.cli("seal", "--round", "1", "--reviewer", who, "--vote", "P01=Agree", "--receipt", str(rcpts[who]))
            )
        # All 3 committed -> already in revealing phase. Only gpt reveals.
        self.assertOk(self.cli("reveal", "--round", "1", "--reviewer", "gpt", "--receipt", str(rcpts["gpt"])))
        self.assertEqual(self.get_status("claude")["phase"], "revealing")

        # A single close-round --cutoff during the revealing phase should close reveals directly
        self.assertOk(self.cli("close-round", "--round", "1", "--cutoff"))
        tally = self.get_tally(1)[0]
        self.assertEqual(tally["votes"], {"gpt": "Agree", "claude": "missing", "gemini": "missing"})
        self.assertEqual(tally["outcome"], "open")

    def test_open_coordinator_and_mixed_mode_provenance(self):
        self.init_session(mode="sealed")

        # Round 1: open findings
        self.assertOk(self.cli("open-round", "--round", "1", "--kind", "findings", "--mode", "open"))
        src = self.private / "open_f.md"
        src.write_text("- Open finding from gpt\n", encoding="utf-8")
        self.assertOk(self.cli("submit-findings", "--round", "1", "--reviewer", "gpt", "--findings", str(src)))
        self.assertRefused(self.cli("submit-findings", "--round", "1", "--reviewer", "gpt"))
        self.assertOk(self.cli("submit-findings", "--round", "1", "--reviewer", "claude"))
        self.assertOk(self.cli("submit-findings", "--round", "1", "--reviewer", "gemini"))

        # Round 2: open ballot with mid-round pending tally and cutoff
        items = self.write_items("open_items.json", [{"id": "O1", "text": "Open proposal"}])
        self.assertOk(self.cli("open-round", "--round", "2", "--kind", "ballot", "--mode", "open", "--items", str(items)))
        self.assertRefused(
            self.cli(
                "seal", "--round", "2", "--reviewer", "gpt", "--vote", "O1=Agree", "--receipt", str(self.private / "x.r")
            )
        )
        self.assertOk(self.cli("vote", "--round", "2", "--reviewer", "gpt", "--vote", "O1=Agree"))
        self.assertOk(self.cli("vote", "--round", "2", "--reviewer", "claude", "--vote", "O1=Abstain"))
        mid = self.get_tally(2)[0]
        self.assertEqual(mid["votes"], {"gpt": "Agree", "claude": "Abstain", "gemini": "pending"})
        self.assertEqual(mid["outcome"], "pending")
        self.assertOk(self.cli("close-round", "--round", "2", "--cutoff"))
        after = self.get_tally(2)[0]
        self.assertEqual(after["votes"], {"gpt": "Agree", "claude": "Abstain", "gemini": "missing"})
        self.assertEqual(after["outcome"], "open")

        # Round 3: coordinator batch import (partial batch marks missing, closes round, blocks re-import)
        items3 = self.write_items("coord_items.json", [{"id": "C1", "text": "Coordinator proposal"}])
        self.assertOk(
            self.cli("open-round", "--round", "3", "--kind", "ballot", "--mode", "coordinator", "--items", str(items3))
        )
        self.assertRefused(self.cli("vote", "--round", "3", "--reviewer", "gpt", "--vote", "C1=Agree"))
        batch = self.root / "batch.json"
        batch.write_text(json.dumps({"gpt": {"C1": "Agree"}, "claude": {"C1": "Agree"}}), encoding="utf-8")
        self.assertOk(self.cli("import-batch", "--round", "3", "--file", str(batch)))
        self.assertRefused(self.cli("import-batch", "--round", "3", "--file", str(batch)))
        t3 = self.get_tally(3)[0]
        self.assertEqual(t3["votes"], {"gpt": "Agree", "claude": "Agree", "gemini": "missing"})
        self.assertEqual(t3["outcome"], "open")

        # Rendered view records exact per-round mode provenance
        self.assertOk(self.cli("render"))
        view = (self.session / "view.md").read_text(encoding="utf-8")
        self.assertIn("## Round 1 (findings, open)", view)
        self.assertIn("## Round 2 (ballot, open)", view)
        self.assertIn("## Round 3 (ballot, coordinator)", view)


class TestOwnershipFingerprintsAndSignoffs(ConsensusTestBase):
    def test_assign_fingerprint_and_package_manifest(self):
        self.init_session()
        self.assertOk(self.cli("assign", "--artifact", str(self.artifact), "--owner", "claude"))
        self.assertRefused(self.cli("assign", "--artifact", str(self.artifact), "--owner", "unknown"))
        self.assertEqual(self.get_status()["owners"][str(self.artifact)], "claude")

        # Full file fingerprint matches hashlib
        got_full = self.assertOk(self.cli("fingerprint", str(self.artifact), use_dir=False)).stdout.strip()
        self.assertEqual(got_full, sha256_file(self.artifact))

        # --before LINE hashes exact bytes before the heading
        got_before = self.assertOk(
            self.cli("fingerprint", str(self.artifact), "--before", "## Sign-off", use_dir=False)
        ).stdout.strip()
        raw = self.artifact.read_bytes()
        expected_before = hashlib.sha256(raw[: raw.index(b"## Sign-off")]).hexdigest()
        self.assertEqual(got_before, expected_before)
        # Missing heading refused
        self.assertRefused(self.cli("fingerprint", str(self.artifact), "--before", "## Nonexistent", use_dir=False))

        # --package fingerprint matches sorted `<sha256>  <relpath>\n`, skipping dotfiles and __pycache__
        pkg = self.root / "pkg"
        (pkg / "sub").mkdir(parents=True)
        (pkg / "__pycache__").mkdir()
        (pkg / "SKILL.md").write_text("skill\n", encoding="utf-8")
        (pkg / "sub" / "a.py").write_text("print(1)\n", encoding="utf-8")
        (pkg / ".hidden").write_text("ignore\n", encoding="utf-8")
        (pkg / "__pycache__" / "a.cpython-311.pyc").write_bytes(b"\x00\x01")

        proc_pkg = self.assertOk(self.cli("fingerprint", str(pkg), "--package", "--show", use_dir=False))
        lines = proc_pkg.stdout.splitlines()
        expected_manifest = (
            f"{sha256_file(pkg / 'SKILL.md')}  SKILL.md\n"
            f"{sha256_file(pkg / 'sub' / 'a.py')}  sub/a.py\n"
        )
        expected_digest = hashlib.sha256(expected_manifest.encode("utf-8")).hexdigest()
        self.assertEqual("\n".join(lines[:-1]) + "\n", expected_manifest)
        self.assertEqual(lines[-1], expected_digest)

    def test_signoff_staleness_clears_after_resignoff(self):
        self.init_session(mode="open")
        h1 = self.assertOk(self.cli("fingerprint", str(self.artifact), "--before", "## Sign-off", use_dir=False)).stdout.strip()

        # Wrong sha refused; --before + --package refused
        self.assertRefused(
            self.cli("signoff", "--reviewer", "gpt", "--artifact", str(self.artifact), "--sha", "0" * 64, "--vote", "Accept")
        )
        self.assertRefused(
            self.cli(
                "signoff",
                "--reviewer",
                "gpt",
                "--artifact",
                str(self.artifact),
                "--sha",
                h1,
                "--before",
                "## Sign-off",
                "--package",
                "--vote",
                "Accept",
            )
        )

        # All 3 sign off at h1
        for who in ("gpt", "claude", "gemini"):
            self.assertOk(
                self.cli(
                    "signoff",
                    "--reviewer",
                    who,
                    "--artifact",
                    str(self.artifact),
                    "--sha",
                    h1,
                    "--before",
                    "## Sign-off",
                    "--vote",
                    "Accept",
                )
            )
        self.assertEqual(self.get_status()["stale_signoffs"], [])

        # Editing lines AFTER "## Sign-off" must NOT invalidate the --before sign-off
        self.artifact.write_text("# Report\n\nBody text.\n\n## Sign-off\nAll signed\n", encoding="utf-8")
        self.assertEqual(self.get_status()["stale_signoffs"], [])

        # Editing lines BEFORE "## Sign-off" MUST invalidate sign-offs and force next_action=sign_off
        self.artifact.write_text("# Report\n\nUpdated body text.\n\n## Sign-off\nAll signed\n", encoding="utf-8")
        st_stale = self.get_status()
        self.assertEqual(len(st_stale["stale_signoffs"]), 3)
        self.assertEqual(st_stale["next_action"], "sign_off")

        # After all 3 re-sign off on the new hash h2, stale_signoffs MUST clear (latest receipt supersedes h1)
        h2 = self.assertOk(self.cli("fingerprint", str(self.artifact), "--before", "## Sign-off", use_dir=False)).stdout.strip()
        self.assertNotEqual(h1, h2)
        for who in ("gpt", "claude", "gemini"):
            self.assertOk(
                self.cli(
                    "signoff",
                    "--reviewer",
                    who,
                    "--artifact",
                    str(self.artifact),
                    "--sha",
                    h2,
                    "--before",
                    "## Sign-off",
                    "--vote",
                    "Accept",
                )
            )
        self.assertEqual(self.get_status()["stale_signoffs"], [])
        self.assertOk(self.cli("render"))
        view = (self.session / "view.md").read_text(encoding="utf-8")
        for line in view.splitlines():
            if h2[:12] in line:
                self.assertNotIn("stale", line.lower(), f"fresh signoff mislabeled stale: {line}")

        # 4-tuple stale check: full-file signoff goes stale when trailing section changes,
        # while --before "## Sign-off" signoff on the same artifact remains fresh in status and render.
        h_full = self.assertOk(self.cli("fingerprint", str(self.artifact), use_dir=False)).stdout.strip()
        self.assertOk(self.cli("signoff", "--reviewer", "gpt", "--artifact", str(self.artifact), "--sha", h_full, "--vote", "Accept"))
        self.artifact.write_text("# Report\n\nUpdated body text.\n\n## Sign-off\nTrailing note changed\n", encoding="utf-8")
        stale = self.get_status()["stale_signoffs"]
        self.assertEqual(len(stale), 1)
        self.assertEqual(stale[0]["reviewer"], "gpt")
        self.assertIsNone(stale[0]["before"])
        self.assertFalse(stale[0]["package"])
        self.assertOk(self.cli("render"))
        view2 = (self.session / "view.md").read_text(encoding="utf-8")
        for line in view2.splitlines():
            if h2[:12] in line and "gpt:" in line:
                self.assertNotIn("stale", line.lower(), f"fresh --before slice mislabeled stale: {line}")
            if h_full[:12] in line and "gpt:" in line:
                self.assertIn("stale", line.lower(), f"stale full-file signoff missing stale marker: {line}")

    def test_acceptance_lifecycle_target_binding_and_reopen_after_edit(self):
        self.init_session(mode="open")
        # Unanimous Disagree on completion round must NOT advance to sign_off
        comp = self.write_items("comp.json", [{"id": "C01", "text": "All assigned edits complete."}])
        self.assertOk(self.cli("open-round", "--round", "1", "--kind", "completion", "--items", str(comp)))
        for who in ("gpt", "claude", "gemini"):
            self.assertOk(self.cli("vote", "--round", "1", "--reviewer", who, "--vote", "C01=Disagree"))
        self.assertNotEqual(self.get_status("gpt")["next_action"], "sign_off")

        # Acceptance round requires --target; ballot round rejects --target
        acc = self.write_items("acc.json", [{"id": "A01", "text": "Accept pinned revision."}])
        self.assertRefused(self.cli("open-round", "--round", "2", "--kind", "acceptance", "--items", str(acc)))
        self.assertRefused(
            self.cli("open-round", "--round", "2", "--kind", "ballot", "--items", str(acc), "--target", str(self.artifact))
        )

        # Round 2: Unanimous Disagree on acceptance round -> rejected, next_action=amend (never done)
        self.assertOk(
            self.cli(
                "open-round",
                "--round",
                "2",
                "--kind",
                "acceptance",
                "--items",
                str(acc),
                "--target",
                str(self.artifact),
            )
        )
        for who in ("gpt", "claude", "gemini"):
            self.assertOk(self.cli("vote", "--round", "2", "--reviewer", who, "--vote", "A01=Disagree"))
        st_rej = self.get_status("gpt")
        self.assertEqual(st_rej["acceptance"], "rejected")
        self.assertEqual(st_rej["next_action"], "amend")

        # Round 3: Unanimous Agree on acceptance round -> awaiting_signoffs until all 3 sign off Accept on pinned digest
        self.assertOk(
            self.cli(
                "open-round",
                "--round",
                "3",
                "--kind",
                "acceptance",
                "--items",
                str(acc),
                "--target",
                str(self.artifact),
            )
        )
        for who in ("gpt", "claude", "gemini"):
            self.assertOk(self.cli("vote", "--round", "3", "--reviewer", who, "--vote", "A01=Agree"))
        st_wait = self.get_status("gpt")
        self.assertEqual(st_wait["acceptance"], "awaiting_signoffs")
        self.assertEqual(st_wait["next_action"], "sign_off")
        self.assertEqual(st_wait["waiting_on"], ["gpt", "claude", "gemini"])

        # A Reject signoff prevents reaching done
        h1 = self.assertOk(self.cli("fingerprint", str(self.artifact), use_dir=False)).stdout.strip()
        self.assertOk(self.cli("signoff", "--reviewer", "gpt", "--artifact", str(self.artifact), "--sha", h1, "--vote", "Accept"))
        self.assertOk(self.cli("signoff", "--reviewer", "claude", "--artifact", str(self.artifact), "--sha", h1, "--vote", "Reject"))
        self.assertOk(self.cli("signoff", "--reviewer", "gemini", "--artifact", str(self.artifact), "--sha", h1, "--vote", "Accept"))
        st_partial = self.get_status("claude")
        self.assertEqual(st_partial["acceptance"], "awaiting_signoffs")
        self.assertEqual(st_partial["waiting_on"], ["claude"])
        self.assertEqual(st_partial["next_action"], "sign_off")
        self.assertEqual(self.get_status("gpt")["next_action"], "wait")

        # Claude re-signs Accept at h1 -> accepted and done
        self.assertOk(self.cli("signoff", "--reviewer", "claude", "--artifact", str(self.artifact), "--sha", h1, "--vote", "Accept"))
        st_ok = self.get_status("gpt")
        self.assertEqual(st_ok["acceptance"], "accepted")
        self.assertEqual(st_ok["next_action"], "done")

        # Mutate artifact to h2 -> old acceptance round becomes stale; signing off on h2 alone CANNOT complete round 3
        self.artifact.write_text("# Report\n\nLate post-approval edit.\n", encoding="utf-8")
        h2 = self.assertOk(self.cli("fingerprint", str(self.artifact), use_dir=False)).stdout.strip()
        self.assertNotEqual(h1, h2)
        st_stale = self.get_status("gpt")
        self.assertEqual(st_stale["acceptance"], "stale")
        self.assertEqual(st_stale["next_action"], "amend")

        # Even if gpt preemptively signs off on h2, round 3 remains pinned to h1 (stale, NOT done)
        self.assertOk(self.cli("signoff", "--reviewer", "gpt", "--artifact", str(self.artifact), "--sha", h2, "--vote", "Accept"))
        self.assertEqual(self.get_status("gpt")["acceptance"], "stale")
        self.assertEqual(self.get_status("gpt")["next_action"], "amend")

        # Open fresh sealed acceptance round 4 on h2 while claude/gemini h1 sign-offs are still stale:
        # status during committing/revealing must tell reviewers to submit_ballot/reveal, NOT sign_off!
        self.assertOk(
            self.cli(
                "open-round",
                "--round",
                "4",
                "--kind",
                "acceptance",
                "--mode",
                "sealed",
                "--items",
                str(acc),
                "--target",
                str(self.artifact),
            )
        )
        st_r4 = self.get_status("gpt")
        self.assertEqual(st_r4["phase"], "committing")
        self.assertEqual(st_r4["next_action"], "submit_ballot")
        self.assertEqual(st_r4["target"]["artifact"], str(self.artifact))
        self.assertEqual(st_r4["target"]["sha"], h2)
        self.assertOk(self.cli("render"))
        view_r4 = (self.session / "view.md").read_text(encoding="utf-8")
        self.assertIn(h2, view_r4)

        r4_rcpts = {}
        for who in ("gpt", "claude", "gemini"):
            r4_rcpts[who] = self.private / f"{who}.r4.rcpt"
            self.assertOk(
                self.cli("seal", "--round", "4", "--reviewer", who, "--vote", "A01=Agree", "--receipt", str(r4_rcpts[who]))
            )
        self.assertEqual(self.get_status("gpt")["next_action"], "reveal")
        for who in ("gpt", "claude", "gemini"):
            self.assertOk(self.cli("reveal", "--round", "4", "--reviewer", who, "--receipt", str(r4_rcpts[who])))

        # Pre-round signoff by gpt on h2 must NOT satisfy round 4; all three must sign off freshly after round 4 opened
        st_await = self.get_status("gpt")
        self.assertEqual(st_await["acceptance"], "awaiting_signoffs")
        self.assertEqual(st_await["waiting_on"], ["gpt", "claude", "gemini"])
        self.assertEqual(st_await["next_action"], "sign_off")
        for who in ("gpt", "claude", "gemini"):
            self.assertOk(self.cli("signoff", "--reviewer", who, "--artifact", str(self.artifact), "--sha", h2, "--vote", "Accept"))
        st_final = self.get_status("gpt")
        self.assertEqual(st_final["stale_signoffs"], [])
        self.assertEqual(st_final["acceptance"], "accepted")
        self.assertEqual(st_final["next_action"], "done")

    def test_status_is_non_blocking_under_exclusive_lock_contention(self):
        self.init_session(mode="sealed")
        lock_path = self.session / ".lock"
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            proc = self.assertOk(self.cli("status", "--reviewer", "gpt", "--json"))
            data = json.loads(proc.stdout)
            self.assertTrue(data.get("busy"))
            self.assertEqual(data.get("next_action"), "wait")
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)


class TestConcurrencyAndDocs(ConsensusTestBase):
    def test_concurrent_writers_preserve_ledger_and_reject_duplicates(self):
        self.init_session(mode="sealed")
        items = self.write_items("c.json", [{"id": "X1", "text": "Concurrent vote"}])
        self.assertOk(self.cli("open-round", "--round", "1", "--kind", "ballot", "--items", str(items)))

        # Launch 2 competing seal processes per reviewer (6 concurrent writers) + 2 concurrent renders
        tasks = []
        for idx in range(2):
            for who in ("gpt", "claude", "gemini"):
                rcpt = self.private / f"{who}.{idx}.rcpt"
                tasks.append(("seal", who, rcpt))

        def worker(item):
            kind, who, rcpt = item
            return who, self.cli("seal", "--round", "1", "--reviewer", who, "--vote", "X1=Agree", "--receipt", str(rcpt))

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
            futs = [ex.submit(worker, t) for t in tasks]
            render_futs = [ex.submit(self.cli, "render") for _ in range(2)]
            results = [f.result() for f in futs]
            render_results = [f.result() for f in render_futs]

        for r in render_results:
            self.assertOk(r)

        by_reviewer = {"gpt": [], "claude": [], "gemini": []}
        for who, proc in results:
            by_reviewer[who].append(proc.returncode)

        for who, codes in by_reviewer.items():
            self.assertEqual(sorted(codes), [0, 2], f"{who} expected one success and one duplicate refusal, got {codes}")

        # Every line of ledger.jsonl must be valid JSON and exactly 3 commit events exist
        raw_lines = (self.session / "ledger.jsonl").read_text(encoding="utf-8").splitlines()
        events = [json.loads(ln) for ln in raw_lines]
        commits = [ev for ev in events if ev["type"] == "commit"]
        self.assertEqual(len(commits), 3)
        self.assertEqual({ev["reviewer"] for ev in commits}, {"gpt", "claude", "gemini"})

    def test_docs_frontmatter_trust_boundary_and_cli_commands_exist(self):
        skill_text = SKILL_MD.read_text(encoding="utf-8")
        proto_text = PROTOCOL_MD.read_text(encoding="utf-8")

        # Valid SKILL.md frontmatter
        fm = re.match(r"^---\n(.*?)\n---\n", skill_text, re.DOTALL)
        self.assertIsNotNone(fm, "SKILL.md must begin with YAML frontmatter")
        self.assertIn("name: llm-review-consensus", fm.group(1))
        self.assertIn("description:", fm.group(1))

        # Trust boundaries explicitly disclosed in SKILL.md
        lower_skill = skill_text.lower()
        self.assertIn("cooperative", lower_skill)
        self.assertTrue("self-reported" in lower_skill or "not authenticated" in lower_skill)

        # Parse real subcommands from consensus.py --help
        help_out = self.assertOk(run_cli("--help")).stdout
        m = re.search(r"\{([^}]+)\}", help_out)
        self.assertIsNotNone(m, f"could not parse subcommands from --help:\n{help_out}")
        real_cmds = {c.strip() for c in m.group(1).split(",")}

        # Every command invoked in protocol.md bash blocks must exist in consensus.py
        invoked = set(re.findall(r'python3 "\$helper"(?: --dir "\$session")? ([a-z][a-z-]+)', proto_text))
        self.assertTrue(invoked, "expected bash command examples in references/protocol.md")
        self.assertTrue(
            invoked.issubset(real_cmds),
            f"protocol.md documents unknown commands: {sorted(invoked - real_cmds)} (real: {sorted(real_cmds)})",
        )


if __name__ == "__main__":
    unittest.main()
