#!/usr/bin/env python3
"""Independent black-box behavioral test suite for llm-review-consensus (format 2).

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
import time
import unittest

SKILL_DIR = pathlib.Path(__file__).resolve().parent.parent
CLI_PATH = SKILL_DIR / "scripts" / "consensus.py"
SKILL_MD = SKILL_DIR / "SKILL.md"
PROTOCOL_MD = SKILL_DIR / "references" / "protocol.md"


def run_cli(*args, cwd=None, stdin_text=None):
    return subprocess.run(
        [sys.executable, "-B", str(CLI_PATH), *[str(a) for a in args]],
        cwd=cwd,
        input=stdin_text,
        capture_output=True,
        text=True,
        check=False,
    )


def sha256_file(path):
    return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()


class ConsensusTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="consensus-v2-test-")
        self.root = pathlib.Path(self._tmp.name)
        self.session = self.root / "review-consensus"
        self.private = self.root / "private"
        self.private.mkdir()
        self.artifact = self.root / "report.md"
        self.artifact.write_text("# Report\n\nBody text.\n\n## Sign-off\nPending\n", encoding="utf-8")
        self.keys = {}
        self.verifiers = {}

    def tearDown(self):
        self._tmp.cleanup()

    def cli(self, *args, session=None, use_dir=True, stdin_text=None):
        target_dir = self.session if session is None else session
        prefix = ["--dir", str(target_dir)] if use_dir else []
        return run_cli(*prefix, *args, stdin_text=stdin_text)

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

    def make_keys(self, roster=("gpt", "claude", "gemini"), prefix=""):
        keys = {}
        verifiers = {}
        for who in roster:
            kpath = self.private / f"{prefix}{who}.key"
            proc = self.assertOk(run_cli("keygen", "--out", str(kpath)))
            m = re.search(r"verifier:\s*([0-9a-f]{64})", proc.stdout)
            self.assertIsNotNone(m, f"missing verifier in keygen output:\n{proc.stdout}")
            keys[who] = kpath
            verifiers[who] = m.group(1)
        return keys, verifiers

    def init_enrolled(
        self,
        mode="sealed",
        roster=("gpt", "claude", "gemini"),
        host="gpt",
        max_amend=2,
        artifacts=None,
        session=None,
        extra_args=(),
    ):
        self.keys, self.verifiers = self.make_keys(roster)
        args = [
            "init",
            "--objective",
            "Verify consensus workflow",
            "--roster",
            ",".join(roster),
            "--host",
            host,
            "--auth",
            "enrolled",
            "--mode",
            mode,
            "--max-amend",
            str(max_amend),
        ]
        for art in [self.artifact] if artifacts is None else artifacts:
            args += ["--artifact", str(art)]
        for who in roster:
            args += ["--verifier", f"{who}={self.verifiers[who]}"]
        args += list(extra_args)
        return self.assertOk(self.cli(*args, session=session))

    def init_cooperative(
        self,
        mode="sealed",
        roster=("gpt", "claude", "gemini"),
        host="gpt",
        max_amend=2,
        artifacts=None,
        session=None,
        extra_args=(),
    ):
        args = [
            "init",
            "--objective",
            "Verify cooperative workflow",
            "--roster",
            ",".join(roster),
            "--host",
            host,
            "--auth",
            "cooperative",
            "--mode",
            mode,
            "--max-amend",
            str(max_amend),
        ]
        for art in [self.artifact] if artifacts is None else artifacts:
            args += ["--artifact", str(art)]
        args += list(extra_args)
        return self.assertOk(self.cli(*args, session=session))

    def auth_args(self, who, enrolled=True):
        if enrolled:
            return ["--reviewer", who, "--key-file", str(self.keys[who])]
        return ["--reviewer", who]

    def get_status(self, reviewer=None, session=None):
        args = ["status", "--json"]
        if reviewer is not None:
            args = ["status", "--reviewer", reviewer, "--json"]
        proc = self.assertOk(self.cli(*args, session=session))
        return json.loads(proc.stdout)

    def get_tally(self, round_num, session=None):
        proc = self.assertOk(self.cli("tally", "--round", str(round_num), "--json", session=session))
        return json.loads(proc.stdout)


class TestEnrollmentHostAndCompatibility(ConsensusTestBase):
    def test_keygen_enrollment_key_guards_and_zero_ledger_mutation_on_refusal(self):
        # keygen writes 0600 64-hex key, prints only verifier, refuses overwrite
        k_gpt = self.private / "single_gpt.key"
        proc = self.assertOk(run_cli("keygen", "--out", str(k_gpt)))
        raw_cap = k_gpt.read_text(encoding="utf-8").strip()
        self.assertRegex(raw_cap, r"^[0-9a-f]{64}$")
        self.assertEqual(stat.S_IMODE(k_gpt.stat().st_mode), 0o600)
        self.assertNotIn(raw_cap, proc.stdout)
        expected_v = hashlib.sha256(raw_cap.encode("utf-8")).hexdigest()
        self.assertIn(expected_v, proc.stdout)
        self.assertRefused(run_cli("keygen", "--out", str(k_gpt)), "already exists")

        # init defaults to enrolled and validates roster, host, verifiers
        self.assertRefused(
            self.cli("init", "--objective", "x", "--roster", "gpt,claude", "--host", "gpt"),
            "verifier",
        )
        self.assertRefused(
            self.cli(
                "init",
                "--objective",
                "x",
                "--roster",
                "gpt,claude",
                "--host",
                "gpt",
                "--verifier",
                f"gpt={expected_v}",
                "--verifier",
                f"claude={expected_v}",
            ),
            "same verifier",
        )
        self.assertRefused(
            self.cli(
                "init",
                "--objective",
                "x",
                "--roster",
                "gpt,claude",
                "--host",
                "gemini",
                "--auth",
                "cooperative",
            ),
            "roster",
        )
        self.assertRefused(
            self.cli(
                "init",
                "--objective",
                "x",
                "--roster",
                "gpt,claude",
                "--host",
                "gpt",
                "--auth",
                "cooperative",
                "--verifier",
                f"gpt={expected_v}",
            ),
            "enrolled",
        )

        # Initialize enrolled session
        self.init_enrolled(mode="sealed", host="gpt")
        self.assertOk(self.cli("render"))
        items = self.write_items("r1.json", [{"id": "P01-v1", "text": "Fix table caption."}])
        self.assertOk(self.cli("open-round", *self.auth_args("gpt"), "--round", "1", "--kind", "ballot", "--items", str(items)))
        self.assertOk(self.cli("render"))

        ledger_before = (self.session / "ledger.jsonl").read_bytes()
        view_before = (self.session / "view.md").read_bytes()

        # Missing key refused
        self.assertRefused(
            self.cli(
                "seal",
                "--reviewer",
                "gemini",
                "--round",
                "1",
                "--vote",
                "P01-v1=Agree",
                "--receipt",
                str(self.private / "g_nokey.rcpt"),
            )
        )
        # Cross-label spoofing: gpt's key presented for --reviewer gemini MUST fail
        self.assertRefused(
            self.cli(
                "seal",
                "--reviewer",
                "gemini",
                "--key-file",
                str(self.keys["gpt"]),
                "--round",
                "1",
                "--vote",
                "P01-v1=Agree",
                "--receipt",
                str(self.private / "g_spoof.rcpt"),
            ),
            "enrolled key",
        )
        # Key file inside session folder (direct and symlink) refused
        inside_key = self.session / "leaked.key"
        inside_key.write_text(self.keys["gemini"].read_text(encoding="utf-8"), encoding="utf-8")
        os.chmod(inside_key, 0o600)
        self.assertRefused(
            self.cli(
                "seal",
                "--reviewer",
                "gemini",
                "--key-file",
                str(inside_key),
                "--round",
                "1",
                "--vote",
                "P01-v1=Agree",
                "--receipt",
                str(self.private / "g_in.rcpt"),
            ),
            "outside the session",
        )
        inside_key.unlink()
        link_sess = self.private / "sess_link"
        os.symlink(self.session, link_sess)
        self.assertRefused(
            self.cli(
                "seal",
                "--reviewer",
                "gemini",
                "--key-file",
                str(link_sess / "leaked.key"),
                "--round",
                "1",
                "--vote",
                "P01-v1=Agree",
                "--receipt",
                str(self.private / "g_sym.rcpt"),
            )
        )
        # Over-permissive key file (0644) refused
        loose_key = self.private / "loose.key"
        loose_key.write_text(self.keys["gemini"].read_text(encoding="utf-8"), encoding="utf-8")
        os.chmod(loose_key, 0o644)
        self.assertRefused(
            self.cli(
                "seal",
                "--reviewer",
                "gemini",
                "--key-file",
                str(loose_key),
                "--round",
                "1",
                "--vote",
                "P01-v1=Agree",
                "--receipt",
                str(self.private / "g_loose.rcpt"),
            ),
            "chmod 600",
        )

        # C05: All refused commands must leave ledger.jsonl and view.md byte-identical
        self.assertEqual((self.session / "ledger.jsonl").read_bytes(), ledger_before)
        self.assertEqual((self.session / "view.md").read_bytes(), view_before)

        # --key-stdin works cleanly for enrolled submission
        gemini_cap = self.keys["gemini"].read_text(encoding="utf-8").strip()
        self.assertOk(
            self.cli(
                "seal",
                "--reviewer",
                "gemini",
                "--key-stdin",
                "--round",
                "1",
                "--vote",
                "P01-v1=Agree",
                "--receipt",
                str(self.private / "g_ok.rcpt"),
                stdin_text=gemini_cap + "\n",
            )
        )
        self.assertOk(self.cli("render"))

        # Raw capabilities must never appear in ledger, session.json, or view.md
        for path in (self.session / "ledger.jsonl", self.session / "session.json", self.session / "view.md"):
            content = path.read_text(encoding="utf-8")
            for who, kpath in self.keys.items():
                cap = kpath.read_text(encoding="utf-8").strip()
                self.assertNotIn(cap, content, f"capability for {who} leaked into {path.name}")

    def test_host_authentication_and_explicit_pass_host(self):
        self.init_enrolled(mode="open", host="gpt")
        st = self.get_status("gpt")
        self.assertEqual(st["format"], 2)
        self.assertFalse(st["legacy"])
        self.assertEqual(st["auth"], "enrolled")
        self.assertEqual(st["host"], "gpt")
        self.assertEqual(st["path"], os.path.realpath(self.session))
        self.assertRegex(st["session_id"], r"^[0-9a-f]{16}$")

        items = self.write_items("items.json", [{"id": "H1-v1", "text": "Host check"}])
        # Non-host (claude) refused on all host-only commands even with valid enrolled key
        self.assertRefused(
            self.cli("open-round", *self.auth_args("claude"), "--round", "1", "--kind", "ballot", "--items", str(items)),
            "only the host",
        )
        self.assertRefused(
            self.cli("assign", *self.auth_args("claude"), "--artifact", str(self.artifact), "--owner", "claude"),
            "only the host",
        )
        self.assertRefused(
            self.cli("user-decision", *self.auth_args("claude"), "--text", "Proceed"),
            "only the host",
        )
        self.assertRefused(
            self.cli("incident", *self.auth_args("claude"), "--text", "Observed clash"),
            "only the host",
        )
        self.assertRefused(
            self.cli("pass-host", *self.auth_args("claude"), "--to", "gemini"),
            "only the host",
        )

        # Host opens round 1; non-host refused on close-round and void-round
        self.assertOk(
            self.cli("open-round", *self.auth_args("gpt"), "--round", "1", "--kind", "ballot", "--items", str(items))
        )
        self.assertRefused(
            self.cli("close-round", *self.auth_args("claude"), "--round", "1", "--cutoff"),
            "only the host",
        )
        self.assertRefused(
            self.cli("void-round", *self.auth_args("claude"), "--round", "1", "--reason", "bad"),
            "only the host",
        )

        # Host cannot pass to self or non-roster
        self.assertRefused(self.cli("pass-host", *self.auth_args("gpt"), "--to", "gpt"))
        self.assertRefused(self.cli("pass-host", *self.auth_args("gpt"), "--to", "stranger"))

        # Explicit handoff from gpt -> claude: old host loses privilege, new host gains it
        self.assertOk(self.cli("pass-host", *self.auth_args("gpt"), "--to", "claude"))
        self.assertEqual(self.get_status("gpt")["host"], "claude")
        self.assertRefused(
            self.cli("void-round", *self.auth_args("gpt"), "--round", "1", "--reason", "too late"),
            "only the host",
        )
        self.assertOk(self.cli("void-round", *self.auth_args("claude"), "--round", "1", "--reason", "new host void"))
        self.assertOk(self.cli("render"))
        view = (self.session / "view.md").read_text(encoding="utf-8")
        self.assertIn(st["session_id"], view)
        self.assertIn("**Host:** claude", view)

    def test_sibling_dotfile_init_guard_and_concurrent_init_race(self):
        self.init_cooperative(session=self.root / "review-consensus")
        dot_twin = self.root / ".review-consensus"
        # Sibling dotfile refused by default
        self.assertRefused(
            self.cli(
                "init",
                "--objective",
                "Duplicate",
                "--roster",
                "gpt,claude",
                "--host",
                "gpt",
                "--auth",
                "cooperative",
                session=dot_twin,
            ),
            "already holds a session",
        )
        # Explicit --allow-sibling permits an intentionally separate session
        self.assertOk(
            self.cli(
                "init",
                "--objective",
                "Separate",
                "--roster",
                "gpt,claude",
                "--host",
                "gpt",
                "--auth",
                "cooperative",
                "--allow-sibling",
                session=dot_twin,
            )
        )

        # Concurrent split-brain race on fresh twin pair: exactly one succeeds, the other is refused
        race_dir = self.root / "race"
        race_dir.mkdir()
        a = race_dir / "review-consensus"
        b = race_dir / ".review-consensus"

        def do_init(target):
            return run_cli(
                "--dir",
                str(target),
                "init",
                "--objective",
                "Race test",
                "--roster",
                "gpt,claude",
                "--host",
                "gpt",
                "--auth",
                "cooperative",
            )

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
            r_a, r_b = [f.result() for f in [ex.submit(do_init, a), ex.submit(do_init, b)]]
        self.assertEqual(sorted([r_a.returncode, r_b.returncode]), [0, 2])

        # Symlinked parent resolves to one canonical realpath and enforces sibling lock across spellings
        real_parent = self.root / "real_parent"
        real_parent.mkdir()
        sym_parent = self.root / "sym_parent"
        os.symlink(real_parent, sym_parent)
        self.init_cooperative(session=sym_parent / "review-consensus")
        st_sym = self.get_status("gpt", session=sym_parent / "review-consensus")
        self.assertEqual(st_sym["path"], os.path.realpath(real_parent / "review-consensus"))
        self.assertRefused(
            self.cli(
                "init",
                "--objective",
                "Alias sibling",
                "--roster",
                "gpt,claude",
                "--host",
                "gpt",
                "--auth",
                "cooperative",
                session=real_parent / ".review-consensus",
            ),
            "already holds a session",
        )

        # Concurrent race across symlinked parent vs real parent twin
        real_race = self.root / "real_race"
        real_race.mkdir()
        sym_race = self.root / "sym_race"
        os.symlink(real_race, sym_race)
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
            f1 = ex.submit(do_init, sym_race / "review-consensus")
            f2 = ex.submit(do_init, real_race / ".review-consensus")
            codes = sorted([f1.result().returncode, f2.result().returncode])
        self.assertEqual(codes, [0, 2])

    def test_cooperative_mode_refuses_keys_and_key_stdin_does_not_hold_lock(self):
        # 1) Cooperative mode still enforces host checks and refuses --key-file / --key-stdin
        coop = self.root / "coop-session"
        self.init_cooperative(mode="open", host="gpt", session=coop)
        extra_keys, _ = self.make_keys(("gpt", "claude"), prefix="coop_")
        items = self.write_items("coop_items.json", [{"id": "CO1-v1", "text": "Cooperative item"}])

        # Non-host refused even in cooperative mode
        self.assertRefused(
            self.cli("open-round", "--reviewer", "claude", "--round", "1", "--kind", "ballot", "--items", str(items), session=coop),
            "only the host",
        )
        # Key file refused in cooperative mode; ledger stays untouched
        ledger_before = (coop / "ledger.jsonl").read_bytes()
        self.assertRefused(
            self.cli(
                "open-round",
                "--reviewer",
                "gpt",
                "--key-file",
                str(extra_keys["gpt"]),
                "--round",
                "1",
                "--kind",
                "ballot",
                "--items",
                str(items),
                session=coop,
            ),
            "cooperative",
        )
        self.assertEqual((coop / "ledger.jsonl").read_bytes(), ledger_before)

        # Clean open-round succeeds, then --key-stdin on vote is refused
        self.assertOk(
            self.cli("open-round", "--reviewer", "gpt", "--round", "1", "--kind", "ballot", "--items", str(items), session=coop)
        )
        ledger_r1 = (coop / "ledger.jsonl").read_bytes()
        cap_gpt = extra_keys["gpt"].read_text(encoding="utf-8").strip()
        self.assertRefused(
            self.cli(
                "vote",
                "--reviewer",
                "gpt",
                "--key-stdin",
                "--round",
                "1",
                "--vote",
                "CO1-v1=Agree",
                session=coop,
                stdin_text=cap_gpt + "\n",
            ),
            "cooperative",
        )
        self.assertEqual((coop / "ledger.jsonl").read_bytes(), ledger_r1)
        for who in ("gpt", "claude", "gemini"):
            self.assertOk(self.cli("vote", "--reviewer", who, "--round", "1", "--vote", "CO1-v1=Agree", session=coop))
        self.assertEqual(self.get_tally(1, session=coop)["items"][0]["outcome"], "adopted")

        # 2) In enrolled mode, --key-stdin reads stdin BEFORE acquiring .lock (never stalls peers)
        self.init_enrolled(mode="open", host="gpt")
        self.assertOk(self.cli("open-round", *self.auth_args("gpt"), "--round", "1", "--kind", "ballot", "--items", str(items)))
        claude_cap = self.keys["claude"].read_text(encoding="utf-8").strip()
        stdin_proc = subprocess.Popen(
            [
                sys.executable,
                "-B",
                str(CLI_PATH),
                "--dir",
                str(self.session),
                "vote",
                "--reviewer",
                "claude",
                "--key-stdin",
                "--round",
                "1",
                "--vote",
                "CO1-v1=Agree",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            time.sleep(0.3)
            self.assertIsNone(stdin_proc.poll(), "expected --key-stdin process to still be waiting on stdin")
            # status must NOT report busy and gpt's vote must succeed without blocking
            st = self.get_status("gpt")
            self.assertFalse(st.get("busy", False))
            gpt_vote = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(CLI_PATH),
                    "--dir",
                    str(self.session),
                    "vote",
                    *self.auth_args("gpt"),
                    "--round",
                    "1",
                    "--vote",
                    "CO1-v1=Agree",
                ],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            self.assertOk(gpt_vote, "peer write blocked while another process waited on --key-stdin")
            out_s, err_s = stdin_proc.communicate(input=claude_cap + "\n", timeout=5)
            self.assertEqual(stdin_proc.returncode, 0, err_s)
            self.assertIn("recorded claude's open vote", out_s)
        finally:
            if stdin_proc.poll() is None:
                stdin_proc.kill()
                stdin_proc.wait()
        self.assertOk(self.cli("vote", *self.auth_args("gemini"), "--round", "1", "--vote", "CO1-v1=Agree"))
        self.assertEqual(self.get_tally(1)["items"][0]["outcome"], "adopted")

    def test_legacy_v1_ledger_is_readonly_and_future_format_refused(self):
        legacy = self.root / "legacy-v1"
        (legacy / "reviews").mkdir(parents=True)
        for who in ("gpt", "claude"):
            (legacy / "reviews" / f"{who}.md").write_text(f"# {who}\n", encoding="utf-8")
        v1_events = [
            {"type": "init", "objective": "Old v1 review", "roster": ["gpt", "claude"], "mode": "open", "max_amend": 2, "artifacts": [], "t": "2026-12-05T00:00:00+00:00"},
            {"type": "open_round", "round": 1, "kind": "ballot", "mode": "open", "items": [{"id": "O1", "text": "Old item", "sha": "0" * 64}], "t": "2026-12-05T00:01:00+00:00"},
            {"type": "vote", "round": 1, "reviewer": "gpt", "votes": {"O1": "Agree"}, "t": "2026-12-05T00:02:00+00:00"},
        ]
        ledger_path = legacy / "ledger.jsonl"
        ledger_path.write_text("\n".join(json.dumps(e) for e in v1_events) + "\n", encoding="utf-8")
        before_bytes = ledger_path.read_bytes()

        # Read commands work and identify legacy format 1 (next_action=read_only, empty waiting_on)
        st = self.get_status("claude", session=legacy)
        self.assertEqual(st["format"], 1)
        self.assertTrue(st["legacy"])
        self.assertEqual(st["auth"], "legacy")
        self.assertEqual(st["next_action"], "read_only")
        self.assertEqual(st["waiting_on"], [])
        self.assertIn("legacy", st["message"].lower())
        tally = self.get_tally(1, session=legacy)
        self.assertEqual(tally["items"][0]["votes"]["gpt"], "Agree")
        self.assertOk(self.cli("render", session=legacy))
        self.assertIn("Legacy format-1 session", (legacy / "view.md").read_text(encoding="utf-8"))

        # Legacy wait returns immediately because next_action is read_only (never stalls)
        t0 = time.monotonic()
        w_leg = self.assertOk(self.cli("wait", "--reviewer", "claude", "--timeout", "5", "--json", session=legacy))
        self.assertLess(time.monotonic() - t0, 2.5)
        w_leg_data = json.loads(w_leg.stdout)
        self.assertFalse(w_leg_data.get("timed_out", False))
        self.assertEqual(w_leg_data["next_action"], "read_only")

        # Every write command on v1 is refused and leaves ledger untouched
        self.assertRefused(self.cli("vote", "--reviewer", "claude", "--round", "1", "--vote", "O1=Agree", session=legacy), "legacy")
        self.assertRefused(self.cli("close-round", "--reviewer", "gpt", "--round", "1", "--cutoff", session=legacy), "legacy")
        self.assertRefused(self.cli("assign", "--reviewer", "gpt", "--artifact", str(self.artifact), "--owner", "gpt", session=legacy), "legacy")
        self.assertEqual(ledger_path.read_bytes(), before_bytes)

        # Completed v1 round ALSO preserves legacy read-only notice and next_action=read_only
        v1_events.append(
            {"type": "vote", "round": 1, "reviewer": "claude", "votes": {"O1": "Agree"}, "t": "2026-12-05T00:03:00+00:00"}
        )
        ledger_path.write_text("\n".join(json.dumps(e) for e in v1_events) + "\n", encoding="utf-8")
        st_done = self.get_status("claude", session=legacy)
        self.assertEqual(st_done["phase"], "complete")
        self.assertEqual(st_done["next_action"], "read_only")
        self.assertEqual(st_done["waiting_on"], [])
        self.assertIn("legacy", st_done["message"].lower())

        # Future format > 2 refused cleanly
        future = self.root / "future-v99"
        future.mkdir()
        (future / "ledger.jsonl").write_text(
            json.dumps({"type": "init", "format": 99, "objective": "x", "roster": ["a", "b"], "mode": "open", "max_amend": 1}) + "\n",
            encoding="utf-8",
        )
        self.assertRefused(self.cli("status", "--json", session=future), "format 99")


class TestFindingsItemsVoidAndAmendments(ConsensusTestBase):
    def test_sealed_findings_and_second_findings_round_with_new_prompt(self):
        self.init_enrolled(mode="sealed", host="gpt")
        self.assertOk(
            self.cli("open-round", *self.auth_args("gpt"), "--round", "1", "--kind", "findings", "--prompt", "Audit v1")
        )
        # Receipt inside session folder refused
        f_gpt = self.private / "f_gpt.md"
        f_gpt.write_text("- F01: Missing bound check.\n", encoding="utf-8")
        self.assertRefused(
            self.cli(
                "seal",
                *self.auth_args("gpt"),
                "--round",
                "1",
                "--findings",
                str(f_gpt),
                "--receipt",
                str(self.session / "bad.rcpt"),
            )
        )
        # Missing findings file cleanly refused (exit 2, no traceback)
        self.assertRefused(
            self.cli(
                "seal",
                *self.auth_args("gpt"),
                "--round",
                "1",
                "--findings",
                str(self.private / "absent.md"),
                "--receipt",
                str(self.private / "g1.rcpt"),
            )
        )

        receipts = {}
        for who, text in [
            ("gpt", "- F01: Missing bound check.\n"),
            ("claude", "- F02: Caption typo.\n"),
            ("gemini", "- F03: Unstated assumption.\n"),
        ]:
            src = self.private / f"{who}_f1.md"
            src.write_text(text, encoding="utf-8")
            rcpt = self.private / f"{who}_f1.rcpt"
            receipts[who] = rcpt
            self.assertOk(
                self.cli("seal", *self.auth_args(who), "--round", "1", "--findings", str(src), "--receipt", str(rcpt))
            )
            self.assertEqual(stat.S_IMODE(rcpt.stat().st_mode), 0o600)
            if who == "gpt":
                self.assertRefused(self.cli("reveal", *self.auth_args("gpt"), "--round", "1", "--receipt", str(rcpt)))
                self.assertNotIn("Missing bound check", (self.session / "ledger.jsonl").read_text(encoding="utf-8"))
                self.assertOk(self.cli("render"))
                self.assertNotIn("Missing bound check", (self.session / "view.md").read_text(encoding="utf-8"))

        # Tampered receipt refused
        tampered = self.private / "tampered_f1.rcpt"
        tampered.write_text(receipts["gpt"].read_text(encoding="utf-8") + "tamper\n", encoding="utf-8")
        self.assertRefused(self.cli("reveal", *self.auth_args("gpt"), "--round", "1", "--receipt", str(tampered)))

        for who in ("gpt", "claude", "gemini"):
            self.assertOk(self.cli("reveal", *self.auth_args(who), "--round", "1", "--receipt", str(receipts[who])))
        self.assertIn("Missing bound check", (self.session / "reviews" / "gpt.md").read_text(encoding="utf-8"))
        self.assertRefused(self.cli("tally", "--round", "1"))

        # Second findings round later with a DIFFERENT prompt must succeed
        self.assertOk(
            self.cli("open-round", *self.auth_args("gpt"), "--round", "2", "--kind", "findings", "--prompt", "Audit v2 appendix")
        )

    def test_item_lineage_evidence_digest_and_id_reuse_rules(self):
        self.init_enrolled(mode="open", host="gpt")
        items1 = self.write_items(
            "items1.json",
            [
                {"id": "F01-v1", "text": "Fix table 1", "evidence": "report.md:10"},
                {"id": "ALT-A", "item": "F02", "text": "Option A", "evidence": "report.md:20"},
            ],
        )
        self.assertOk(self.cli("open-round", *self.auth_args("gpt"), "--round", "1", "--kind", "ballot", "--items", str(items1)))
        for who in ("gpt", "claude", "gemini"):
            v = ["F01-v1=Agree", "ALT-A=Agree"] if who != "claude" else ["F01-v1=Disagree", "ALT-A=Disagree"]
            self.assertOk(self.cli("vote", *self.auth_args(who), "--round", "1", "--vote", *v))

        self.assertOk(self.cli("render"))
        view = (self.session / "view.md").read_text(encoding="utf-8")
        self.assertIn("Evidence: report.md:10", view)
        self.assertIn("lineage F02", view)

        # Reusing F01-v1 with changed text, changed evidence, or changed lineage is REFUSED (C03)
        bad_text = self.write_items("bad_text.json", [{"id": "F01-v1", "text": "Changed text", "evidence": "report.md:10"}])
        self.assertRefused(
            self.cli("open-round", *self.auth_args("gpt"), "--round", "2", "--kind", "ballot", "--items", str(bad_text)),
            "different content",
        )
        bad_ev = self.write_items("bad_ev.json", [{"id": "F01-v1", "text": "Fix table 1", "evidence": "report.md:99"}])
        self.assertRefused(
            self.cli("open-round", *self.auth_args("gpt"), "--round", "2", "--kind", "ballot", "--items", str(bad_ev)),
            "different content",
        )
        bad_lin = self.write_items(
            "bad_lin.json", [{"id": "ALT-A", "item": "F99", "text": "Option A", "evidence": "report.md:20"}]
        )
        self.assertRefused(
            self.cli("open-round", *self.auth_args("gpt"), "--round", "2", "--kind", "ballot", "--items", str(bad_lin)),
            "different content",
        )

        # Reusing F01-v1 with IDENTICAL text + evidence + lineage IS allowed (C03 revote)
        same = self.write_items(
            "same.json",
            [
                {"id": "F01-v1", "text": "Fix table 1", "evidence": "report.md:10"},
                {"id": "ALT-B", "item": "F02", "text": "Option B", "evidence": "report.md:20"},
            ],
        )
        self.assertOk(self.cli("open-round", *self.auth_args("gpt"), "--round", "2", "--kind", "ballot", "--items", str(same)))

    def test_per_lineage_amendments_escalation_and_user_decision(self):
        self.init_enrolled(mode="open", host="gpt", max_amend=1)
        # Round 1: F01-v1 split (ballots=1, amendments=0 -> open)
        r1 = self.write_items("r1.json", [{"id": "F01-v1", "text": "Proposal 1 v1"}])
        self.assertOk(self.cli("open-round", *self.auth_args("gpt"), "--round", "1", "--kind", "ballot", "--items", str(r1)))
        for who, v in [("gpt", "Agree"), ("claude", "Disagree"), ("gemini", "Agree")]:
            self.assertOk(self.cli("vote", *self.auth_args(who), "--round", "1", "--vote", f"F01-v1={v}"))
        t1 = self.get_tally(1)["items"][0]
        self.assertEqual(t1["ballots"], 1)
        self.assertEqual(t1["amendments"], 0)
        self.assertEqual(t1["outcome"], "open")

        # Round 2: F01-v2 (same lineage F01 -> ballots=2, amendments=1 -> escalate!)
        # AND brand-new F07-v1 (ballots=1, amendments=0 -> open, NOT escalate!)
        r2 = self.write_items(
            "r2.json",
            [
                {"id": "F01-v2", "text": "Proposal 1 v2"},
                {"id": "F07-v1", "text": "Brand new item in round 2"},
            ],
        )
        self.assertOk(self.cli("open-round", *self.auth_args("gpt"), "--round", "2", "--kind", "ballot", "--items", str(r2)))
        for who, v in [("gpt", "Agree"), ("claude", "Disagree"), ("gemini", "Agree")]:
            self.assertOk(self.cli("vote", *self.auth_args(who), "--round", "2", "--vote", f"F01-v2={v}", f"F07-v1={v}"))

        t2 = {row["id"]: row for row in self.get_tally(2)["items"]}
        self.assertEqual(t2["F01-v2"]["item"], "F01")
        self.assertEqual(t2["F01-v2"]["ballots"], 2)
        self.assertEqual(t2["F01-v2"]["amendments"], 1)
        self.assertEqual(t2["F01-v2"]["outcome"], "escalate")
        self.assertEqual(t2["F07-v1"]["item"], "F07")
        self.assertEqual(t2["F07-v1"]["ballots"], 1)
        self.assertEqual(t2["F07-v1"]["amendments"], 0)
        self.assertEqual(t2["F07-v1"]["outcome"], "open")

        tally_text = self.assertOk(self.cli("tally", "--round", "2")).stdout
        self.assertIn("| Ballots |", tally_text)

        st2 = self.get_status("gpt")
        self.assertEqual(st2["opened_by"], "gpt")
        self.assertEqual(st2["next_action"], "escalate")
        by_id = {x["id"]: x for x in st2["items"]}
        self.assertEqual(by_id["F01-v2"]["ballots"], 2)
        self.assertEqual(by_id["F01-v2"]["amendments"], 1)
        self.assertEqual(by_id["F07-v1"]["ballots"], 1)
        self.assertEqual(by_id["F07-v1"]["amendments"], 0)

        # Re-proposing escalated lineage F01 without a later user-decision is REFUSED (C02)
        r3 = self.write_items("r3.json", [{"id": "F01-v3", "text": "Proposal 1 v3"}, {"id": "F07-v2", "text": "Amended F07"}])
        self.assertRefused(
            self.cli("open-round", *self.auth_args("gpt"), "--round", "3", "--kind", "ballot", "--items", str(r3)),
            "user-decision",
        )
        # A user-decision naming a DIFFERENT round (--round 1) must NOT unlock escalated round 2
        self.assertOk(
            self.cli("user-decision", *self.auth_args("gpt"), "--round", "1", "--text", "Unrelated note for round 1.")
        )
        self.assertRefused(
            self.cli("open-round", *self.auth_args("gpt"), "--round", "3", "--kind", "ballot", "--items", str(r3)),
            "user-decision",
        )

        # A user-decision targeting escalated round 2 unlocks round 3
        self.assertOk(
            self.cli(
                "user-decision",
                *self.auth_args("gpt"),
                "--round",
                "2",
                "--text",
                "User approved one extra round on F01.",
            )
        )
        self.assertOk(
            self.cli("incident", *self.auth_args("gpt"), "--round", "2", "--text", "Confirmed scope clarification.")
        )
        # Round 2 tally unchanged by user-decision
        self.assertEqual(self.get_tally(2)["items"][0]["outcome"], "escalate")
        st_after_dec = self.get_status("gpt")
        self.assertEqual(st_after_dec["user_decisions"], 2)
        self.assertEqual(st_after_dec["incidents"], 1)

        # Calling close-round on already-complete round 2 must NOT invalidate the recorded user-decision
        self.assertOk(self.cli("close-round", *self.auth_args("gpt"), "--round", "2"))

        # Now Round 3 with F01-v3 opens cleanly; split again -> escalates again in round 3
        self.assertOk(self.cli("open-round", *self.auth_args("gpt"), "--round", "3", "--kind", "ballot", "--items", str(r3)))
        for who, v in [("gpt", "Agree"), ("claude", "Disagree"), ("gemini", "Agree")]:
            self.assertOk(self.cli("vote", *self.auth_args(who), "--round", "3", "--vote", f"F01-v3={v}", "F07-v2=Agree"))
        t3 = {row["id"]: row for row in self.get_tally(3)["items"]}
        self.assertEqual(t3["F01-v3"]["ballots"], 3)
        self.assertEqual(t3["F01-v3"]["amendments"], 2)
        self.assertEqual(t3["F01-v3"]["outcome"], "escalate")

        # Prior round-2 decision cannot unlock round-3 escalation; an unpinned user-decision (no --round) DOES unlock it
        r4 = self.write_items("r4.json", [{"id": "F01-v4", "text": "Proposal 1 v4"}])
        self.assertRefused(
            self.cli("open-round", *self.auth_args("gpt"), "--round", "4", "--kind", "ballot", "--items", str(r4)),
            "user-decision",
        )
        self.assertOk(
            self.cli("user-decision", *self.auth_args("gpt"), "--text", "User authorized one final check on F01.")
        )
        self.assertOk(self.cli("open-round", *self.auth_args("gpt"), "--round", "4", "--kind", "ballot", "--items", str(r4)))

        self.assertOk(self.cli("render"))
        view = (self.session / "view.md").read_text(encoding="utf-8")
        self.assertIn("User approved one extra round on F01.", view)
        self.assertIn("Confirmed scope clarification.", view)
        self.assertIn("| Ballots |", view)

    def test_void_active_completed_and_acceptance_rounds(self):
        self.init_enrolled(mode="sealed", host="gpt", max_amend=1)
        items1 = self.write_items("v1.json", [{"id": "V1-v1", "text": "Draft wording"}])
        self.assertOk(self.cli("open-round", *self.auth_args("gpt"), "--round", "1", "--kind", "ballot", "--items", str(items1)))

        # 1) Void an ACTIVE sealed round (before all commitments/reveals): votes stay hidden, no missing, 0 amendments used
        r_gpt = self.private / "v_gpt.rcpt"
        self.assertOk(
            self.cli("seal", *self.auth_args("gpt"), "--round", "1", "--vote", "V1-v1=Agree", "--receipt", str(r_gpt))
        )
        self.assertOk(
            self.cli("void-round", *self.auth_args("gpt"), "--round", "1", "--reason", "compromised ballot")
        )
        # Voiding again refused; sealing into voided round refused
        self.assertRefused(
            self.cli("void-round", *self.auth_args("gpt"), "--round", "1", "--reason", "again"),
            "already void",
        )
        self.assertRefused(
            self.cli(
                "seal",
                *self.auth_args("claude"),
                "--round",
                "1",
                "--vote",
                "V1-v1=Agree",
                "--receipt",
                str(self.private / "v_c.rcpt"),
            ),
            "voided",
        )
        t1 = self.get_tally(1)
        self.assertIsNotNone(t1["void"])
        self.assertEqual(t1["items"][0]["outcome"], "void")
        self.assertEqual(t1["items"][0]["ballots"], 0)
        self.assertEqual(t1["items"][0]["amendments"], 0)
        self.assertEqual(set(t1["items"][0]["votes"].values()), {"hidden"})
        self.assertEqual(t1["missing_reasons"], {})
        st1 = self.get_status("gpt")
        self.assertEqual(st1["phase"], "void")
        self.assertEqual(st1["next_action"], "amend")
        self.assertOk(self.cli("render"))
        view1 = (self.session / "view.md").read_text(encoding="utf-8")
        self.assertIn("VOID", view1)
        self.assertIn("votes stay hidden", view1)

        # Round 2 may reuse V1-v1 even with CHANGED text because Round 1 was voided (C03), and starts at ballots=1, amendments=0
        items2 = self.write_items("v2.json", [{"id": "V1-v1", "text": "Replacement wording after void"}])
        self.assertOk(
            self.cli("open-round", *self.auth_args("gpt"), "--round", "2", "--kind", "ballot", "--mode", "open", "--items", str(items2))
        )
        for who in ("gpt", "claude", "gemini"):
            self.assertOk(self.cli("vote", *self.auth_args(who), "--round", "2", "--vote", "V1-v1=Agree"))
        t2_before = self.get_tally(2)["items"][0]
        self.assertEqual(t2_before["ballots"], 1)
        self.assertEqual(t2_before["amendments"], 0)

        # 2) Void a COMPLETED ballot round: votes remain visible for audit, outcome is void, 0 ballots/amendments burned
        self.assertOk(self.cli("void-round", *self.auth_args("gpt"), "--round", "2", "--reason", "wrong evidence"))
        t2 = self.get_tally(2)
        self.assertEqual(t2["items"][0]["outcome"], "void")
        self.assertEqual(t2["items"][0]["ballots"], 0)
        self.assertEqual(t2["items"][0]["amendments"], 0)
        self.assertEqual(t2["items"][0]["votes"], {"gpt": "Agree", "claude": "Agree", "gemini": "Agree"})
        self.assertEqual(self.get_status("gpt")["next_action"], "amend")

        # 3) Void a COMPLETED & SIGNED-OFF acceptance round: revokes acceptance and marks sign-offs historical in view.md
        acc = self.write_items("acc.json", [{"id": "ACC-v1", "text": "Accept report.md"}])
        self.assertOk(
            self.cli(
                "open-round",
                *self.auth_args("gpt"),
                "--round",
                "3",
                "--kind",
                "acceptance",
                "--mode",
                "open",
                "--items",
                str(acc),
                "--target",
                str(self.artifact),
            )
        )
        h = self.assertOk(run_cli("fingerprint", str(self.artifact))).stdout.strip()
        for who in ("gpt", "claude", "gemini"):
            self.assertOk(self.cli("vote", *self.auth_args(who), "--round", "3", "--vote", "ACC-v1=Agree"))
            self.assertOk(
                self.cli("signoff", *self.auth_args(who), "--artifact", str(self.artifact), "--sha", h, "--vote", "Accept")
            )
        self.assertEqual(self.get_status("gpt")["next_action"], "done")
        self.assertOk(self.cli("void-round", *self.auth_args("gpt"), "--round", "3", "--reason", "missed rubric item"))
        st3 = self.get_status("gpt")
        self.assertEqual(st3["phase"], "void")
        self.assertEqual(st3["next_action"], "amend")
        self.assertOk(self.cli("render"))
        view3 = (self.session / "view.md").read_text(encoding="utf-8")
        for who in ("gpt", "claude", "gemini"):
            self.assertIn(f"- {who}: Accept on `{self.artifact}` at `{h}` (historical: acceptance round 3 was voided)", view3)

        # Opening a replacement acceptance round on the same revision still requires fresh sign-offs and clears historical once re-signed
        self.assertOk(
            self.cli(
                "open-round",
                *self.auth_args("gpt"),
                "--round",
                "4",
                "--kind",
                "acceptance",
                "--mode",
                "open",
                "--items",
                str(acc),
                "--target",
                str(self.artifact),
            )
        )
        for who in ("gpt", "claude", "gemini"):
            self.assertOk(self.cli("vote", *self.auth_args(who), "--round", "4", "--vote", "ACC-v1=Agree"))
        self.assertEqual(self.get_status("gpt")["acceptance"], "awaiting_signoffs")
        self.assertEqual(self.get_status("gpt")["waiting_on"], ["gpt", "claude", "gemini"])
        for who in ("gpt", "claude", "gemini"):
            self.assertOk(
                self.cli("signoff", *self.auth_args(who), "--artifact", str(self.artifact), "--sha", h, "--vote", "Accept")
            )
        self.assertEqual(self.get_status("gpt")["next_action"], "done")
        self.assertOk(self.cli("render"))
        view4 = (self.session / "view.md").read_text(encoding="utf-8")
        self.assertNotIn("(historical: acceptance round 3 was voided)", view4)

        # 4) Voiding an earlier non-latest ballot round works and reclaims its ballot count on later rounds
        early = self.root / "void-earlier"
        self.init_cooperative(mode="open", host="gpt", max_amend=1, session=early)
        e1 = self.write_items("e1.json", [{"id": "E1-v1", "text": "Early ballot 1"}])
        e2 = self.write_items("e2.json", [{"id": "E1-v2", "text": "Early ballot 2"}])
        self.assertOk(self.cli("open-round", "--reviewer", "gpt", "--round", "1", "--kind", "ballot", "--items", str(e1), session=early))
        for who, v in [("gpt", "Agree"), ("claude", "Disagree"), ("gemini", "Agree")]:
            self.assertOk(self.cli("vote", "--reviewer", who, "--round", "1", "--vote", f"E1-v1={v}", session=early))
        self.assertOk(self.cli("open-round", "--reviewer", "gpt", "--round", "2", "--kind", "ballot", "--items", str(e2), session=early))
        for who, v in [("gpt", "Agree"), ("claude", "Disagree"), ("gemini", "Agree")]:
            self.assertOk(self.cli("vote", "--reviewer", who, "--round", "2", "--vote", f"E1-v2={v}", session=early))
        self.assertEqual(self.get_tally(2, session=early)["items"][0]["outcome"], "escalate")
        self.assertOk(self.cli("void-round", "--reviewer", "gpt", "--round", "1", "--reason", "earlier defect", session=early))
        t2_reclaimed = self.get_tally(2, session=early)["items"][0]
        self.assertEqual(t2_reclaimed["ballots"], 1)
        self.assertEqual(t2_reclaimed["amendments"], 0)
        self.assertEqual(t2_reclaimed["outcome"], "open")

    def test_cutoffs_missing_reasons_and_mixed_modes(self):
        self.init_enrolled(mode="sealed", host="gpt")
        items1 = self.write_items("c1.json", [{"id": "C1-v1", "text": "Two-stage cutoff check"}])
        self.assertOk(self.cli("open-round", *self.auth_args("gpt"), "--round", "1", "--kind", "ballot", "--items", str(items1)))

        r_gpt = self.private / "c1_gpt.rcpt"
        r_claude = self.private / "c1_claude.rcpt"
        self.assertOk(self.cli("seal", *self.auth_args("gpt"), "--round", "1", "--vote", "C1-v1=Agree", "--receipt", str(r_gpt)))
        self.assertOk(
            self.cli("seal", *self.auth_args("claude"), "--round", "1", "--vote", "C1-v1=Abstain", "--receipt", str(r_claude))
        )
        # Close without --cutoff refused
        self.assertRefused(self.cli("close-round", *self.auth_args("gpt"), "--round", "1"))
        # 1st cutoff closes commitments (gemini = not_committed)
        self.assertOk(self.cli("close-round", *self.auth_args("gpt"), "--round", "1", "--cutoff"))
        # Only gpt reveals; claude stalls -> 2nd cutoff closes reveals (claude = not_revealed)
        self.assertOk(self.cli("reveal", *self.auth_args("gpt"), "--round", "1", "--receipt", str(r_gpt)))
        self.assertOk(self.cli("close-round", *self.auth_args("gpt"), "--round", "1", "--cutoff"))

        t1 = self.get_tally(1)
        self.assertEqual(t1["items"][0]["votes"], {"gpt": "Agree", "claude": "missing", "gemini": "missing"})
        self.assertEqual(t1["items"][0]["outcome"], "open")
        self.assertEqual(t1["missing_reasons"], {"claude": "not_revealed", "gemini": "not_committed"})
        st1 = self.get_status("gpt")
        self.assertEqual(st1["missing_reasons"], {"claude": "not_revealed", "gemini": "not_committed"})

        # Round 2: all 3 commit, only gpt reveals -> single cutoff closes reveals directly
        items2 = self.write_items("c2.json", [{"id": "C2-v1", "text": "Reveal-only cutoff"}])
        self.assertOk(self.cli("open-round", *self.auth_args("gpt"), "--round", "2", "--kind", "ballot", "--items", str(items2)))
        rcpts = {}
        for who in ("gpt", "claude", "gemini"):
            rcpts[who] = self.private / f"c2_{who}.rcpt"
            self.assertOk(
                self.cli("seal", *self.auth_args(who), "--round", "2", "--vote", "C2-v1=Agree", "--receipt", str(rcpts[who]))
            )
        self.assertOk(self.cli("reveal", *self.auth_args("gpt"), "--round", "2", "--receipt", str(rcpts["gpt"])))
        self.assertOk(self.cli("close-round", *self.auth_args("gpt"), "--round", "2", "--cutoff"))
        t2 = self.get_tally(2)
        self.assertEqual(t2["missing_reasons"], {"claude": "not_revealed", "gemini": "not_revealed"})

        # Round 3: coordinator batch (host-only, partial batch marks absent as not_voted)
        items3 = self.write_items("c3.json", [{"id": "C3-v1", "text": "Coordinator batch"}])
        self.assertOk(
            self.cli("open-round", *self.auth_args("gpt"), "--round", "3", "--kind", "ballot", "--mode", "coordinator", "--items", str(items3))
        )
        batch = self.root / "batch.json"
        batch.write_text(json.dumps({"gpt": {"C3-v1": "Agree"}, "claude": {"C3-v1": "Abstain"}}), encoding="utf-8")
        self.assertRefused(self.cli("import-batch", *self.auth_args("claude"), "--round", "3", "--file", str(batch)))
        self.assertOk(self.cli("import-batch", *self.auth_args("gpt"), "--round", "3", "--file", str(batch)))
        t3 = self.get_tally(3)
        self.assertEqual(t3["items"][0]["votes"], {"gpt": "Agree", "claude": "Abstain", "gemini": "missing"})
        self.assertEqual(t3["missing_reasons"], {"gemini": "not_voted"})


class TestWaitArtifactsAndSignoffLifecycle(ConsensusTestBase):
    def test_bounded_wait_timeout_and_concurrent_transitions(self):
        self.init_enrolled(mode="sealed", host="gpt")
        items = self.write_items("w1.json", [{"id": "W1-v1", "text": "Wait test"}])
        self.assertOk(self.cli("open-round", *self.auth_args("gpt"), "--round", "1", "--kind", "ballot", "--items", str(items)))

        # Invalid timeout / unknown reviewer refused
        self.assertRefused(self.cli("wait", "--reviewer", "gpt", "--timeout", "0", "--json"))
        self.assertRefused(self.cli("wait", "--reviewer", "gpt", "--timeout", "4000", "--json"))
        self.assertRefused(self.cli("wait", "--reviewer", "stranger", "--timeout", "1", "--json"))

        # gpt commits; waiting 1s times out cleanly with counts only and no leaked votes
        r_gpt = self.private / "w_gpt.rcpt"
        self.assertOk(self.cli("seal", *self.auth_args("gpt"), "--round", "1", "--vote", "W1-v1=Agree", "--receipt", str(r_gpt)))
        t0 = time.monotonic()
        proc_to = self.assertOk(self.cli("wait", "--reviewer", "gpt", "--timeout", "1", "--json"))
        elapsed = time.monotonic() - t0
        self.assertGreaterEqual(elapsed, 0.8)
        self.assertLess(elapsed, 5.0)
        data_to = json.loads(proc_to.stdout)
        self.assertTrue(data_to["timed_out"])
        self.assertEqual(data_to["phase"], "committing")
        self.assertEqual(data_to["committed"], "1/3")
        self.assertNotIn("Agree", proc_to.stdout)

        # Commit-to-reveal wakeup while lock-free: start wait in background, then claude & gemini seal concurrently
        wait_proc = subprocess.Popen(
            [sys.executable, "-B", str(CLI_PATH), "--dir", str(self.session), "wait", "--reviewer", "gpt", "--timeout", "10", "--json"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        time.sleep(0.3)
        r_claude = self.private / "w_claude.rcpt"
        r_gemini = self.private / "w_gemini.rcpt"
        self.assertOk(
            self.cli("seal", *self.auth_args("claude"), "--round", "1", "--vote", "W1-v1=Agree", "--receipt", str(r_claude))
        )
        self.assertOk(
            self.cli("seal", *self.auth_args("gemini"), "--round", "1", "--vote", "W1-v1=Agree", "--receipt", str(r_gemini))
        )
        out_w, err_w = wait_proc.communicate(timeout=10)
        self.assertEqual(wait_proc.returncode, 0, err_w)
        waked = json.loads(out_w)
        self.assertFalse(waked.get("timed_out", False))
        self.assertEqual(waked["phase"], "revealing")
        self.assertEqual(waked["next_action"], "reveal")

        # Complete round 1, open acceptance round 2, verify acceptance-to-signoff wakeup
        for who, rcpt in [("gpt", r_gpt), ("claude", r_claude), ("gemini", r_gemini)]:
            self.assertOk(self.cli("reveal", *self.auth_args(who), "--round", "1", "--receipt", str(rcpt)))
        acc = self.write_items("w_acc.json", [{"id": "WA-v1", "text": "Accept artifact"}])
        self.assertOk(
            self.cli(
                "open-round",
                *self.auth_args("gpt"),
                "--round",
                "2",
                "--kind",
                "acceptance",
                "--mode",
                "open",
                "--items",
                str(acc),
                "--target",
                str(self.artifact),
            )
        )
        for who in ("gpt", "claude", "gemini"):
            self.assertOk(self.cli("vote", *self.auth_args(who), "--round", "2", "--vote", "WA-v1=Agree"))
        h = self.assertOk(run_cli("fingerprint", str(self.artifact))).stdout.strip()
        self.assertOk(self.cli("signoff", *self.auth_args("gpt"), "--artifact", str(self.artifact), "--sha", h, "--vote", "Accept"))

        wait_acc = subprocess.Popen(
            [sys.executable, "-B", str(CLI_PATH), "--dir", str(self.session), "wait", "--reviewer", "gpt", "--timeout", "10", "--json"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        time.sleep(0.3)
        for who in ("claude", "gemini"):
            self.assertOk(
                self.cli("signoff", *self.auth_args(who), "--artifact", str(self.artifact), "--sha", h, "--vote", "Accept")
            )
        out_a, err_a = wait_acc.communicate(timeout=10)
        self.assertEqual(wait_acc.returncode, 0, err_a)
        waked_a = json.loads(out_a)
        self.assertFalse(waked_a.get("timed_out", False))
        self.assertEqual(waked_a["acceptance"], "accepted")
        self.assertEqual(waked_a["next_action"], "done")

    def test_pre_assignment_artifact_warnings_and_completion_target(self):
        not_yet = self.root / "new_file.md"
        self.init_enrolled(mode="open", host="gpt", artifacts=[self.artifact, not_yet])
        self.assertEqual(self.get_status("gpt")["artifact_warnings"], [])

        # Modify report.md and create not_yet.md BEFORE assign -> warnings appear in status and view.md
        self.artifact.write_text("# Report\n\nUnauthorized early edit.\n\n## Sign-off\nPending\n", encoding="utf-8")
        not_yet.write_text("Created early.\n", encoding="utf-8")
        st_warn = self.get_status("gpt")
        warned = {w["artifact"] for w in st_warn["artifact_warnings"]}
        self.assertEqual(warned, {str(self.artifact), str(not_yet)})
        self.assertOk(self.cli("render"))
        self.assertIn("changed before any owner was assigned", (self.session / "view.md").read_text(encoding="utf-8"))

        # Host assigns report.md -> its warning clears while not_yet.md warning remains
        self.assertOk(self.cli("assign", *self.auth_args("gpt"), "--artifact", str(self.artifact), "--owner", "claude"))
        warned_after = {w["artifact"] for w in self.get_status("gpt")["artifact_warnings"]}
        self.assertEqual(warned_after, {str(not_yet)})

        # Completion round supports optional --target (C04) and does not jump to done
        comp = self.write_items("comp.json", [{"id": "CP-v1", "text": "Edits applied and checked"}])
        self.assertOk(
            self.cli(
                "open-round",
                *self.auth_args("gpt"),
                "--round",
                "1",
                "--kind",
                "completion",
                "--items",
                str(comp),
                "--target",
                str(self.artifact),
            )
        )
        h_comp = self.assertOk(run_cli("fingerprint", str(self.artifact))).stdout.strip()
        self.assertEqual(self.get_status("gpt")["target"]["sha"], h_comp)
        for who in ("gpt", "claude", "gemini"):
            self.assertOk(self.cli("vote", *self.auth_args(who), "--round", "1", "--vote", "CP-v1=Agree"))
        self.assertEqual(self.get_status("gpt")["next_action"], "sign_off")

    def test_fingerprints_staleness_and_acceptance_reopen_lifecycle(self):
        # Package fingerprint check (skips hidden files and __pycache__)
        pkg = self.root / "pkg"
        (pkg / "sub").mkdir(parents=True)
        (pkg / "__pycache__").mkdir()
        (pkg / "SKILL.md").write_text("skill\n", encoding="utf-8")
        (pkg / "sub" / "a.py").write_text("print(1)\n", encoding="utf-8")
        (pkg / ".DS_Store").write_bytes(b"junk")
        (pkg / "__pycache__" / "a.pyc").write_bytes(b"\x00")
        proc_pkg = self.assertOk(run_cli("fingerprint", str(pkg), "--package", "--show"))
        lines = proc_pkg.stdout.splitlines()
        expected_manifest = f"{sha256_file(pkg / 'SKILL.md')}  SKILL.md\n{sha256_file(pkg / 'sub' / 'a.py')}  sub/a.py\n"
        self.assertEqual("\n".join(lines[:-1]) + "\n", expected_manifest)
        self.assertEqual(lines[-1], hashlib.sha256(expected_manifest.encode("utf-8")).hexdigest())

        # Full acceptance + stale recovery + 4-tuple slice staleness + active-round precedence
        self.init_enrolled(mode="open", host="gpt")
        acc = self.write_items("acc.json", [{"id": "A1-v1", "text": "Accept body before Sign-off"}])
        self.assertRefused(
            self.cli("open-round", *self.auth_args("gpt"), "--round", "1", "--kind", "acceptance", "--items", str(acc))
        )
        self.assertOk(
            self.cli(
                "open-round",
                *self.auth_args("gpt"),
                "--round",
                "1",
                "--kind",
                "acceptance",
                "--items",
                str(acc),
                "--target",
                str(self.artifact),
                "--before",
                "## Sign-off",
            )
        )
        h1 = self.assertOk(run_cli("fingerprint", str(self.artifact), "--before", "## Sign-off")).stdout.strip()
        for who in ("gpt", "claude", "gemini"):
            self.assertOk(self.cli("vote", *self.auth_args(who), "--round", "1", "--vote", "A1-v1=Agree"))
        self.assertEqual(self.get_status("gpt")["acceptance"], "awaiting_signoffs")

        # Reject signoff blocks done; re-signing Accept completes
        self.assertOk(
            self.cli("signoff", *self.auth_args("gpt"), "--artifact", str(self.artifact), "--before", "## Sign-off", "--sha", h1, "--vote", "Accept")
        )
        self.assertOk(
            self.cli("signoff", *self.auth_args("claude"), "--artifact", str(self.artifact), "--before", "## Sign-off", "--sha", h1, "--vote", "Reject")
        )
        self.assertOk(
            self.cli("signoff", *self.auth_args("gemini"), "--artifact", str(self.artifact), "--before", "## Sign-off", "--sha", h1, "--vote", "Accept")
        )
        self.assertEqual(self.get_status("claude")["waiting_on"], ["claude"])
        self.assertOk(
            self.cli("signoff", *self.auth_args("claude"), "--artifact", str(self.artifact), "--before", "## Sign-off", "--sha", h1, "--vote", "Accept")
        )
        self.assertEqual(self.get_status("gpt")["next_action"], "done")

        # Also sign off full file for gpt, then mutate only AFTER ## Sign-off -> full-file stale, --before slice fresh!
        h_full = self.assertOk(run_cli("fingerprint", str(self.artifact))).stdout.strip()
        self.assertOk(self.cli("signoff", *self.auth_args("gpt"), "--artifact", str(self.artifact), "--sha", h_full, "--vote", "Accept"))
        self.artifact.write_text("# Report\n\nBody text.\n\n## Sign-off\nSigned 3-0\n", encoding="utf-8")
        stale = self.get_status("gpt")["stale_signoffs"]
        self.assertEqual(len(stale), 1)
        self.assertIsNone(stale[0]["before"])
        self.assertOk(self.cli("render"))
        view = (self.session / "view.md").read_text(encoding="utf-8")
        for ln in view.splitlines():
            if h1 in ln and "gpt:" in ln:
                self.assertNotIn("stale", ln.lower())
            if h_full in ln and "gpt:" in ln:
                self.assertIn("stale", ln.lower())

        # Mutate body BEFORE ## Sign-off -> round 1 becomes stale; open sealed round 2 -> active round takes precedence over stale signoffs
        self.artifact.write_text("# Report\n\nRevised body.\n\n## Sign-off\nSigned 3-0\n", encoding="utf-8")
        h2 = self.assertOk(run_cli("fingerprint", str(self.artifact), "--before", "## Sign-off")).stdout.strip()
        self.assertEqual(self.get_status("gpt")["acceptance"], "stale")
        self.assertEqual(self.get_status("gpt")["next_action"], "amend")

        # Pre-round signoff on h2 must NOT satisfy round 2
        self.assertOk(
            self.cli("signoff", *self.auth_args("gpt"), "--artifact", str(self.artifact), "--before", "## Sign-off", "--sha", h2, "--vote", "Accept")
        )
        acc2 = self.write_items("acc2.json", [{"id": "A1-v2", "text": "Accept revised body"}])
        self.assertOk(
            self.cli(
                "open-round",
                *self.auth_args("gpt"),
                "--round",
                "2",
                "--kind",
                "acceptance",
                "--mode",
                "sealed",
                "--items",
                str(acc2),
                "--target",
                str(self.artifact),
                "--before",
                "## Sign-off",
            )
        )
        st_r2 = self.get_status("gpt")
        self.assertEqual(st_r2["phase"], "committing")
        self.assertEqual(st_r2["next_action"], "submit_ballot")
        self.assertEqual(st_r2["target"]["sha"], h2)

        r2_rcpts = {}
        for who in ("gpt", "claude", "gemini"):
            r2_rcpts[who] = self.private / f"a2_{who}.rcpt"
            self.assertOk(
                self.cli("seal", *self.auth_args(who), "--round", "2", "--vote", "A1-v2=Agree", "--receipt", str(r2_rcpts[who]))
            )
        for who in ("gpt", "claude", "gemini"):
            self.assertOk(self.cli("reveal", *self.auth_args(who), "--round", "2", "--receipt", str(r2_rcpts[who])))
        # Pre-round gpt signoff must not count; waiting_on includes all three
        self.assertEqual(self.get_status("gpt")["waiting_on"], ["gpt", "claude", "gemini"])
        for who in ("gpt", "claude", "gemini"):
            self.assertOk(
                self.cli("signoff", *self.auth_args(who), "--artifact", str(self.artifact), "--before", "## Sign-off", "--sha", h2, "--vote", "Accept")
            )
        self.assertEqual(self.get_status("gpt")["acceptance"], "accepted")
        self.assertEqual(self.get_status("gpt")["next_action"], "done")


class TestConcurrencyLockingAndDocs(ConsensusTestBase):
    def test_concurrent_enrolled_writers_and_non_blocking_status(self):
        self.init_enrolled(mode="sealed", host="gpt")
        items = self.write_items("conc.json", [{"id": "X1-v1", "text": "Concurrent vote"}])
        self.assertOk(self.cli("open-round", *self.auth_args("gpt"), "--round", "1", "--kind", "ballot", "--items", str(items)))

        # Non-blocking status under LOCK_EX contention returns busy=True immediately
        lock_path = self.session / ".lock"
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            proc_busy = self.assertOk(self.cli("status", "--reviewer", "gpt", "--json"))
            busy_data = json.loads(proc_busy.stdout)
            self.assertTrue(busy_data.get("busy"))
            self.assertEqual(busy_data.get("next_action"), "wait")
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

        # 6 simultaneous seal writers (2 per reviewer) + 2 concurrent renders
        tasks = [(who, self.private / f"conc_{who}_{idx}.rcpt") for idx in range(2) for who in ("gpt", "claude", "gemini")]

        def seal_worker(pair):
            who, rcpt = pair
            return who, self.cli("seal", *self.auth_args(who), "--round", "1", "--vote", "X1-v1=Agree", "--receipt", str(rcpt))

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
            futs = [ex.submit(seal_worker, t) for t in tasks]
            renders = [ex.submit(self.cli, "render") for _ in range(2)]
            results = [f.result() for f in futs]
            for rf in renders:
                self.assertOk(rf.result())

        by_who = {"gpt": [], "claude": [], "gemini": []}
        for who, proc in results:
            by_who[who].append(proc.returncode)
        for who, codes in by_who.items():
            self.assertEqual(sorted(codes), [0, 2], f"{who} got {codes}")

        events = [json.loads(ln) for ln in (self.session / "ledger.jsonl").read_text(encoding="utf-8").splitlines()]
        commits = [e for e in events if e["type"] == "commit"]
        self.assertEqual(len(commits), 3)
        self.assertEqual({e["reviewer"] for e in commits}, {"gpt", "claude", "gemini"})

    def test_docs_frontmatter_v2_rules_and_cli_commands_exist(self):
        skill_text = SKILL_MD.read_text(encoding="utf-8")
        proto_text = PROTOCOL_MD.read_text(encoding="utf-8")

        # Valid YAML frontmatter
        fm = re.match(r"^---\n(.*?)\n---\n", skill_text, re.DOTALL)
        self.assertIsNotNone(fm, "SKILL.md must begin with YAML frontmatter")
        self.assertIn("name: llm-review-consensus", fm.group(1))
        self.assertIn("description:", fm.group(1))

        # Key v2 requirements present in SKILL.md and references/protocol.md
        lower_skill = skill_text.lower()
        lower_proto = proto_text.lower()
        self.assertIn("credential", lower_skill)
        self.assertIn("void", lower_skill)
        self.assertIn("non-integrating reviewer", lower_skill)
        self.assertIn("review-consensus/", proto_text)
        self.assertIn("equal", lower_proto) if "equal" in lower_proto else self.assertIn("own draft as an input to synthesis", lower_proto)
        self.assertIn("you are the enrolled reviewer", lower_proto)
        self.assertIn("pass-host", proto_text)
        self.assertIn("void-round", proto_text)
        self.assertIn("user-decision", proto_text)
        self.assertIn("incident", proto_text)
        self.assertIn("wait --reviewer", proto_text)
        self.assertIn("keygen", proto_text)
        self.assertIn("read_only", proto_text)
        self.assertIn("ballots", lower_proto)
        self.assertIn("amendments", lower_proto)
        self.assertIn("historical", lower_proto)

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
