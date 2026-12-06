#!/usr/bin/env python3
"""Ledger and ballot helper for the llm-review-consensus skill.

Coordinates review rounds among LLM reviewers who share a folder: frozen
options, sealed (commit, then reveal), open or coordinator-held ballots,
unanimity tallies, edit ownership and fingerprinted sign-offs.

Standard library only; no network access. Every write happens under an
exclusive flock on <session>/.lock. ledger.jsonl is append-only and is the
only source of truth; view.md is generated.

Trust boundary: reviewer names are not authenticated, and the helper cannot
stop another process from reading receipts or writing artifacts. Sealed mode
keeps vote plaintext out of the session folder until reveal and proves that a
revealed ballot matches its earlier commitment. It does not stop a reviewer
from deliberately reading another reviewer's private receipt.

Exit status: 0 on success, 2 when an operation is refused (the reason is
printed on stderr). `status` never blocks: if another reviewer holds the
write lock for longer than about a quarter of a second, it reports
{"busy": true, "next_action": "wait"} and exits 0.
"""
import argparse
import contextlib
import datetime
import fcntl
import hashlib
import json
import os
import re
import secrets
import sys
import tempfile
import time

VOTES = ("Agree", "Disagree", "Abstain")
KINDS = ("findings", "ballot", "completion", "acceptance")
MODES = ("sealed", "open", "coordinator")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
MODE_NOTE = {
    "sealed": "sealed (commit, then reveal). Cooperative: plaintext stays in each reviewer's private receipt until "
              "reveal; the folder is not access-controlled.",
    "open": "open. Votes are visible as they are cast.",
    "coordinator": "coordinator-held. Ballots are collected outside this folder and imported together.",
}


class Refused(Exception):
    pass


# ---------- storage ----------

def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def sha256_bytes(b):
    return hashlib.sha256(b).hexdigest()


class Busy(Exception):
    pass


@contextlib.contextmanager
def locked(d, exclusive=True, blocking=True):
    fd = os.open(os.path.join(d, ".lock"), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        try:
            fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | (0 if blocking else fcntl.LOCK_NB))
        except BlockingIOError:
            raise Busy()
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def read_events(d):
    path = os.path.join(d, "ledger.jsonl")
    if not os.path.exists(path):
        raise Refused(f"no session at {d}; run init first")
    out = []
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            if line.strip():
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError as e:
                    raise Refused(f"ledger line {n} is not valid JSON: {e}")
    return out


def append_event(d, ev):
    ev = dict(ev, t=now())
    with open(os.path.join(d, "ledger.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(ev, ensure_ascii=False, sort_keys=True) + "\n")
        f.flush()
        os.fsync(f.fileno())


def atomic_write(path, text):
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), prefix=".tmp-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


# ---------- fingerprints ----------

def package_files(root):
    out = []
    for base, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if not x.startswith(".") and x != "__pycache__")
        for name in files:
            if not name.startswith("."):
                out.append(os.path.relpath(os.path.join(base, name), root).replace(os.sep, "/"))
    return sorted(out)


def manifest_text(root):
    lines = []
    for rel in package_files(root):
        with open(os.path.join(root, rel), "rb") as f:
            lines.append(f"{sha256_bytes(f.read())}  {rel}\n")
    return "".join(lines)


def current_sha(path, before=None, package=False):
    """SHA-256 of a file, of its bytes before the first line equal to `before`, or of a package manifest."""
    if package:
        if not os.path.isdir(path):
            return None
        return sha256_bytes(manifest_text(path).encode("utf-8"))
    try:
        with open(path, "rb") as f:
            data = f.read()
    except (FileNotFoundError, IsADirectoryError):
        return None
    if before is not None:
        marker = (before + "\n").encode("utf-8")
        if data.startswith(marker):
            data = b""
        else:
            i = data.find(b"\n" + marker)
            if i == -1:
                return None
            data = data[: i + 1]
    return sha256_bytes(data)


# ---------- state ----------

class State:
    def __init__(self, events):
        self.session = None
        self.rounds = {}
        self.owners = {}
        self.signoffs = []
        for seq, ev in enumerate(events):
            self.seq = seq
            getattr(self, "_" + ev["type"])(ev)
        if self.session is None:
            raise Refused("ledger has no init event")

    def _init(self, ev):
        self.session = ev

    def _open_round(self, ev):
        self.rounds[ev["round"]] = {
            "kind": ev["kind"], "mode": ev.get("mode", self.session["mode"]), "items": ev["items"],
            "target": ev.get("target"), "opened_seq": self.seq,
            "commits": {}, "revealed": {}, "commit_closed": False, "closed": False, "missing": [],
        }

    def _commit(self, ev):
        self.rounds[ev["round"]]["commits"][ev["reviewer"]] = ev["hash"]

    def _reveal(self, ev):
        self.rounds[ev["round"]]["revealed"][ev["reviewer"]] = ev.get("votes", {})

    _vote = _reveal
    _findings = _reveal

    def _import(self, ev):
        self.rounds[ev["round"]]["revealed"].update(ev["ballots"])

    def _close(self, ev):
        r = self.rounds[ev["round"]]
        r["missing"] = sorted(set(r["missing"]) | set(ev.get("missing", [])))
        r["commit_closed"] = r["commit_closed"] or bool(ev.get("commit_closed"))
        r["closed"] = r["closed"] or bool(ev.get("closed"))

    def _assign(self, ev):
        self.owners[ev["artifact"]] = ev["owner"]

    def _signoff(self, ev):
        self.signoffs.append(dict(ev, seq=self.seq))

    @property
    def roster(self):
        return self.session["roster"]

    def current(self):
        return max(self.rounds) if self.rounds else None

    def complete(self, n):
        """Complete when every roster member has a counted ballot or is marked missing, or after the final cutoff."""
        r = self.rounds[n]
        if r["closed"]:
            return True
        done = set(r["revealed"]) | set(r["missing"])
        return all(x in done for x in self.roster)

    def ballot_index(self, n):
        return sorted(k for k, r in self.rounds.items() if r["kind"] == "ballot").index(n) + 1

    def tally(self, n):
        r = self.rounds[n]
        rows = []
        for item in r["items"]:
            votes = {}
            for x in self.roster:
                if x in r["revealed"]:
                    votes[x] = r["revealed"][x].get(item["id"], "missing")
                else:
                    votes[x] = "missing" if x in r["missing"] or self.complete(n) else "pending"
            vals = set(votes.values())
            if vals == {"Agree"}:
                outcome = "adopted"
            elif vals == {"Disagree"}:
                outcome = "rejected"
            elif "pending" in vals:
                outcome = "pending"
            else:
                outcome = "open"
                if r["kind"] == "ballot" and self.ballot_index(n) >= 1 + self.session["max_amend"]:
                    outcome = "escalate"
            rows.append({"id": item["id"], "votes": votes, "outcome": outcome})
        return rows

    def latest_signoffs(self):
        """The most recent sign-off for each reviewer and target; earlier ones stay in the ledger only."""
        latest = {}
        for s in self.signoffs:
            latest[(s["reviewer"], s["artifact"], s.get("before"), bool(s.get("package")))] = s
        return list(latest.values())

    def stale_signoffs(self):
        out = []
        for s in self.latest_signoffs():
            cur = current_sha(s["artifact"], s.get("before"), s.get("package", False))
            if cur != s["sha"]:
                out.append({"reviewer": s["reviewer"], "artifact": s["artifact"], "before": s.get("before"),
                            "package": bool(s.get("package")), "signed": s["sha"], "now": cur})
        return out

    def acceptance_state(self, n):
        """For a complete acceptance round: rejected, open, stale (target changed), awaiting sign-offs, or accepted."""
        r = self.rounds[n]
        outcomes = {x["outcome"] for x in self.tally(n)}
        if outcomes & {"open", "escalate", "pending"}:
            return "open", []
        if "rejected" in outcomes:
            return "rejected", []
        t = r["target"]
        if current_sha(t["artifact"], t.get("before"), t.get("package", False)) != t["sha"]:
            return "stale", []
        # Only sign-offs recorded after this round opened count, so each acceptance round gets fresh ones.
        have = {s["reviewer"] for s in self.latest_signoffs()
                if s["seq"] > r["opened_seq"]
                and s["artifact"] == t["artifact"] and s.get("before") == t.get("before")
                and bool(s.get("package")) == bool(t.get("package")) and s["sha"] == t["sha"]
                and s["vote"] == "Accept"}
        lacking = [x for x in self.roster if x not in have]
        return ("awaiting_signoffs", lacking) if lacking else ("accepted", [])


def load(d):
    return State(read_events(d))


# ---------- helpers ----------

def need_round(st, n, open_only=True):
    if n not in st.rounds:
        raise Refused(f"round {n} has not been opened")
    if open_only and st.complete(n):
        raise Refused(f"round {n} is already complete")
    return st.rounds[n]


def need_reviewer(st, name):
    if name not in st.roster:
        raise Refused(f"{name!r} is not on the roster {st.roster}")


def need_mode(r, n, *modes):
    if r["mode"] not in modes:
        raise Refused(f"round {n} uses {r['mode']} mode; this command needs {' or '.join(modes)} mode")


def parse_votes(pairs, items):
    ids = [i["id"] for i in items]
    votes = {}
    for p in pairs:
        if "=" not in p:
            raise Refused(f"vote {p!r} must look like ID=Agree")
        k, v = p.split("=", 1)
        if k not in ids:
            raise Refused(f"{k!r} is not an item of this round ({', '.join(ids)})")
        if v not in VOTES:
            raise Refused(f"vote for {k} must be one of {', '.join(VOTES)}, not {v!r}")
        if k in votes:
            raise Refused(f"two votes for {k}")
        votes[k] = v
    missing = [i for i in ids if i not in votes]
    if missing:
        raise Refused(f"no vote for {', '.join(missing)}; vote on every item (use Abstain if needed)")
    return votes


def inside(path, folder):
    path, folder = os.path.realpath(path), os.path.realpath(folder)
    return os.path.commonpath([path, folder]) == folder


def append_findings(d, reviewer, n, body, how):
    path = os.path.join(d, "reviews", f"{reviewer}.md")
    with open(path, encoding="utf-8") as f:
        old = f.read()
    atomic_write(path, old.rstrip("\n") + f"\n\n## Round {n} findings ({how}, {now()})\n\n" + body.strip("\n") + "\n")


# ---------- commands ----------

def cmd_init(a):
    os.makedirs(a.dir, exist_ok=True)
    with locked(a.dir):
        if os.path.exists(os.path.join(a.dir, "ledger.jsonl")):
            raise Refused(f"a session already exists at {a.dir}")
        roster = [x.strip() for x in a.roster.split(",") if x.strip()]
        if len(roster) < 2 or len(set(roster)) != len(roster) or not all(NAME_RE.match(x) for x in roster):
            raise Refused("--roster needs two or more distinct names (letters, digits, . _ -)")
        if a.max_amend < 0:
            raise Refused("--max-amend cannot be negative")
        session = {"type": "init", "objective": a.objective, "roster": roster, "mode": a.mode,
                   "max_amend": a.max_amend, "artifacts": a.artifact or []}
        os.makedirs(os.path.join(a.dir, "reviews"), exist_ok=True)
        for x in roster:
            p = os.path.join(a.dir, "reviews", f"{x}.md")
            if not os.path.exists(p):
                atomic_write(p, f"# {x}\n\nOnly {x} edits this file.\n")
        atomic_write(os.path.join(a.dir, "session.json"),
                     json.dumps({k: v for k, v in session.items() if k != "type"}, indent=2) + "\n")
        append_event(a.dir, session)
    print(f"session created at {a.dir}: roster {', '.join(roster)}, default mode {a.mode}")


def cmd_open_round(a):
    if a.kind == "findings":
        if a.items:
            raise Refused("a findings round takes --prompt, not --items")
        items = [{"id": "findings", "text": a.prompt or "Independent findings on the artifact"}]
    else:
        if not a.items:
            raise Refused(f"a {a.kind} round needs --items, a JSON list of {{\"id\", \"text\"}}")
        with open(a.items, encoding="utf-8") as f:
            items = json.load(f)
        if not isinstance(items, list) or not items:
            raise Refused("--items must be a non-empty JSON list of {\"id\", \"text\"}")
        seen = set()
        for it in items:
            if not isinstance(it, dict) or set(it) != {"id", "text"} or not isinstance(it["text"], str):
                raise Refused("each item needs exactly a string \"id\" and a string \"text\"")
            if not isinstance(it["id"], str) or not NAME_RE.match(it["id"]) or it["id"] in seen:
                raise Refused(f"item id {it['id']!r} is invalid or repeated")
            seen.add(it["id"])
    for it in items:
        it["sha"] = sha256_bytes(it["text"].encode("utf-8"))
    target = None
    if a.kind == "acceptance":
        if not a.target:
            raise Refused("an acceptance round needs --target (and --before or --package if used for sign-off)")
        if a.package and a.before:
            raise Refused("--before applies to a file, not to --package")
        sha = current_sha(a.target, a.before, a.package)
        if sha is None:
            raise Refused(f"cannot fingerprint {a.target}")
        target = {"artifact": a.target, "before": a.before, "package": a.package, "sha": sha}
    elif a.target or a.before or a.package:
        raise Refused("--target, --before and --package apply only to acceptance rounds")
    with locked(a.dir):
        st = load(a.dir)
        cur = st.current()
        expected = 1 if cur is None else cur + 1
        if a.round != expected:
            raise Refused(f"the next round is {expected}, not {a.round}")
        if cur is not None and not st.complete(cur):
            raise Refused(f"round {cur} is not complete; finish or close it first")
        mode = a.mode or st.session["mode"]
        ev = {"type": "open_round", "round": a.round, "kind": a.kind, "mode": mode, "items": items}
        if target:
            ev["target"] = target
        append_event(a.dir, ev)
    print(f"round {a.round} ({a.kind}, {mode}) opened with {len(items)} item(s)"
          + (f"; target {target['artifact']} at {target['sha']}" if target else ""))


def cmd_seal(a):
    with locked(a.dir):
        st = load(a.dir)
        need_reviewer(st, a.reviewer)
        r = need_round(st, a.round)
        need_mode(r, a.round, "sealed")
        if r["commit_closed"]:
            raise Refused(f"commitments for round {a.round} closed at the cutoff")
        if a.reviewer in r["commits"]:
            raise Refused(f"{a.reviewer} already committed in round {a.round}")
        if inside(a.receipt, a.dir):
            raise Refused("keep the receipt outside the session folder, where other reviewers do not look")
        if os.path.exists(a.receipt):
            raise Refused(f"receipt {a.receipt} already exists; choose a new path")
        nonce = secrets.token_hex(16)
        if r["kind"] == "findings":
            if not a.findings or a.vote:
                raise Refused("a findings round takes --findings FILE (your private findings) and no --vote")
            with open(a.findings, encoding="utf-8") as f:
                body = f.read()
            preimage = f"{a.reviewer} round{a.round} nonce={nonce} findings\n{body}"
        else:
            if not a.vote or a.findings:
                raise Refused("a ballot takes --vote ID=Agree|Disagree|Abstain for every item and no --findings")
            votes = parse_votes(a.vote, r["items"])
            preimage = (f"{a.reviewer} round{a.round} nonce={nonce} "
                        + " ".join(f"{i['id']}={votes[i['id']]}" for i in r["items"]))
        data = preimage.encode("utf-8")
        fd = os.open(a.receipt, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(a.receipt, 0o600)
        h = sha256_bytes(data)
        append_event(a.dir, {"type": "commit", "round": a.round, "reviewer": a.reviewer, "hash": h})
    print(f"committed {h}\nreceipt (keep it private until reveal): {a.receipt}")


def cmd_reveal(a):
    with locked(a.dir):
        st = load(a.dir)
        need_reviewer(st, a.reviewer)
        r = need_round(st, a.round)
        need_mode(r, a.round, "sealed")
        if a.reviewer not in r["commits"]:
            raise Refused(f"{a.reviewer} has no commitment in round {a.round}")
        if a.reviewer in r["revealed"]:
            raise Refused(f"{a.reviewer} already revealed in round {a.round}")
        waiting = [x for x in st.roster if x not in r["commits"] and x not in r["missing"]]
        if waiting and not r["commit_closed"]:
            raise Refused(f"too early: still waiting for commitments from {', '.join(waiting)}")
        with open(a.receipt, "rb") as f:
            raw = f.read()
        if sha256_bytes(raw) != r["commits"][a.reviewer]:
            raise Refused("receipt does not match the commitment (wrong file, or it was changed)")
        text = raw.decode("utf-8")
        head, _, body = text.partition("\n")
        m = re.match(rf"^{re.escape(a.reviewer)} round{a.round} nonce=[0-9a-f]{{32}} (.*)$", head)
        if not m:
            raise Refused("receipt header does not name this reviewer and round")
        ev = {"type": "reveal", "round": a.round, "reviewer": a.reviewer, "preimage": text}
        if r["kind"] == "findings":
            if m.group(1) != "findings":
                raise Refused("this is not a findings receipt")
            append_findings(a.dir, a.reviewer, a.round, body, "sealed, revealed")
            ev["votes"] = {}
        else:
            ev["votes"] = parse_votes(m.group(1).split(), r["items"])
        append_event(a.dir, ev)
        done = load(a.dir).complete(a.round)
    print(f"revealed {a.reviewer}'s round {a.round} {r['kind']}" + ("; round complete" if done else ""))


def cmd_submit_findings(a):
    with locked(a.dir):
        st = load(a.dir)
        need_reviewer(st, a.reviewer)
        r = need_round(st, a.round)
        need_mode(r, a.round, "open", "coordinator")
        if r["kind"] != "findings":
            raise Refused(f"round {a.round} is a {r['kind']} round, not a findings round")
        if a.reviewer in r["revealed"]:
            raise Refused(f"{a.reviewer} already submitted findings in round {a.round}")
        if a.findings:
            with open(a.findings, encoding="utf-8") as f:
                append_findings(a.dir, a.reviewer, a.round, f.read(), r["mode"])
        append_event(a.dir, {"type": "findings", "round": a.round, "reviewer": a.reviewer, "votes": {}})
    print(f"recorded {a.reviewer}'s round {a.round} findings"
          + ("" if a.findings else " (written directly in their review file)"))


def cmd_vote(a):
    with locked(a.dir):
        st = load(a.dir)
        need_reviewer(st, a.reviewer)
        r = need_round(st, a.round)
        need_mode(r, a.round, "open")
        if r["kind"] == "findings":
            raise Refused("a findings round takes submit-findings, not vote")
        if a.reviewer in r["revealed"]:
            raise Refused(f"{a.reviewer} already voted in round {a.round}")
        votes = parse_votes(a.vote, r["items"])
        append_event(a.dir, {"type": "vote", "round": a.round, "reviewer": a.reviewer, "votes": votes})
    print(f"recorded {a.reviewer}'s open vote in round {a.round}")


def cmd_import_batch(a):
    with open(a.file, encoding="utf-8") as f:
        ballots = json.load(f)
    with locked(a.dir):
        st = load(a.dir)
        r = need_round(st, a.round)
        need_mode(r, a.round, "coordinator")
        if r["kind"] == "findings":
            raise Refused("a findings round takes submit-findings, not import-batch")
        if r["revealed"]:
            raise Refused(f"round {a.round} already has imported ballots")
        if not isinstance(ballots, dict) or not ballots:
            raise Refused("--file must map each reviewer to {item: vote}")
        clean = {}
        for who, v in ballots.items():
            need_reviewer(st, who)
            if not isinstance(v, dict):
                raise Refused(f"{who}'s ballot must be an object of item: vote")
            clean[who] = parse_votes([f"{k}={x}" for k, x in v.items()], r["items"])
        absent = [x for x in st.roster if x not in clean]
        append_event(a.dir, {"type": "import", "round": a.round, "ballots": clean})
        if absent:
            append_event(a.dir, {"type": "close", "round": a.round, "missing": absent, "commit_closed": True,
                                 "closed": True})
    print(f"imported {len(clean)} ballot(s) for round {a.round}"
          + (f"; missing: {', '.join(absent)}" if absent else ""))


def cmd_close_round(a):
    with locked(a.dir):
        st = load(a.dir)
        r = need_round(st, a.round, open_only=False)
        if st.complete(a.round):
            if not r["closed"]:
                append_event(a.dir, {"type": "close", "round": a.round, "closed": True})
            print(f"round {a.round} is complete")
            return
        if not a.cutoff:
            raise Refused(f"round {a.round} is incomplete; use --cutoff to close it without the missing reviewers")
        if r["mode"] == "sealed" and not r["commit_closed"] and any(x not in r["commits"] for x in st.roster):
            missing = [x for x in st.roster if x not in r["commits"]]
            append_event(a.dir, {"type": "close", "round": a.round, "missing": missing, "commit_closed": True})
            if load(a.dir).complete(a.round):
                append_event(a.dir, {"type": "close", "round": a.round, "closed": True})
                print(f"round {a.round} closed; missing: {', '.join(missing) or 'none'}")
            else:
                print(f"commitments closed; missing: {', '.join(missing) or 'none'}. Reviewers who committed can "
                      f"now reveal. Run close-round --cutoff again to close reveals.")
            return
        missing = [x for x in st.roster if x not in r["revealed"]]
        append_event(a.dir, {"type": "close", "round": a.round, "missing": missing, "commit_closed": True,
                             "closed": True})
    print(f"round {a.round} closed; missing: {', '.join(missing) or 'none'}")


def status_dict(st, reviewer=None):
    n = st.current()
    out = {"objective": st.session["objective"], "roster": st.roster, "round": n, "kind": None, "mode": None,
           "phase": "no_round", "waiting_on": [], "next_action": "wait", "message": "",
           "owners": st.owners, "stale_signoffs": st.stale_signoffs()}
    if n is None:
        out["message"] = "No round is open yet; a reviewer opens round 1 with open-round."
    else:
        r = st.rounds[n]
        out["kind"], out["mode"] = r["kind"], r["mode"]
        if r.get("target"):
            out["target"] = dict(r["target"])
        submit = "submit_findings" if r["kind"] == "findings" else "submit_ballot"
        if not st.complete(n):
            if r["mode"] == "sealed":
                uncommitted = [x for x in st.roster if x not in r["commits"] and x not in r["missing"]]
                unrevealed = [x for x in st.roster if x in r["commits"] and x not in r["revealed"]]
                out["committed"] = f"{len(r['commits'])}/{len(st.roster)}"
                out["revealed"] = f"{len(r['revealed'])}/{len(st.roster)}"
                if uncommitted and not r["commit_closed"]:
                    out["phase"], out["waiting_on"] = "committing", uncommitted
                    out["next_action"] = submit if reviewer in uncommitted else "wait"
                else:
                    out["phase"], out["waiting_on"] = "revealing", unrevealed
                    out["next_action"] = "reveal" if reviewer in unrevealed else "wait"
            else:
                pending = [x for x in st.roster if x not in r["revealed"] and x not in r["missing"]]
                out["phase"], out["waiting_on"] = "voting", pending
                if r["mode"] == "coordinator" and r["kind"] != "findings":
                    out["message"] = "Send your ballot to the coordinator; it is imported when collection closes."
                elif reviewer in pending:
                    out["next_action"] = submit
        else:
            out["phase"] = "complete"
            if r["kind"] == "findings":
                out["next_action"] = "amend"
                out["message"] = "Findings are in. Discuss in your own review file, then open a ballot round."
            else:
                outcomes = {x["outcome"] for x in st.tally(n)}
                if "escalate" in outcomes:
                    out["next_action"] = "escalate"
                    out["message"] = "The amendment-round limit is reached without unanimity; the user decides."
                elif "open" in outcomes:
                    out["next_action"] = "amend"
                    out["message"] = "Some items are not unanimous: withdraw, replace or re-vote them in a new round."
                elif r["kind"] == "acceptance":
                    state, lacking = st.acceptance_state(n)
                    out["acceptance"] = state
                    t = r["target"]
                    if state == "rejected":
                        out["next_action"] = "amend"
                        out["message"] = "The revision was rejected; revise it and open a new acceptance round."
                    elif state == "stale":
                        out["next_action"] = "amend"
                        out["message"] = (f"{t['artifact']} changed after this acceptance round opened; "
                                          f"open a new acceptance round on the current revision.")
                    elif state == "awaiting_signoffs":
                        out["waiting_on"] = lacking
                        out["next_action"] = "sign_off" if reviewer in lacking or reviewer is None else "wait"
                        out["message"] = (f"Accepted by ballot. Sign off with --sha {t['sha']} on {t['artifact']}"
                                          + (" --package" if t.get("package") else "")
                                          + (f" --before {t['before']!r}" if t.get("before") else "") + ".")
                    else:
                        out["next_action"] = "done"
                        out["message"] = f"Accepted and signed off by every reviewer at {t['sha']}."
                elif "adopted" not in outcomes:
                    out["next_action"] = "amend"
                    out["message"] = "Every item was rejected; propose alternatives in a new round if any are needed."
                elif r["kind"] == "ballot":
                    out["next_action"] = "implement"
                else:
                    out["next_action"] = "sign_off"
                    out["message"] = "Completion agreed; open an acceptance round on the final fingerprint."
    # A stale sign-off matters only between rounds; an open round's own next step comes first, and an
    # acceptance round already reports its target's state.
    if (out["stale_signoffs"] and out["phase"] in ("complete", "no_round") and out["kind"] != "acceptance"
            and out["next_action"] not in ("escalate", "amend")):
        out["next_action"] = "sign_off"
        out["message"] = ("An artifact changed after a sign-off; check it again and open an acceptance round on "
                          "the new fingerprint. " + out["message"]).strip()
    return out


def cmd_status(a):
    out = None
    for _ in range(5):
        try:
            with locked(a.dir, exclusive=False, blocking=False):
                st = load(a.dir)
                if a.reviewer is not None:
                    need_reviewer(st, a.reviewer)
                out = status_dict(st, a.reviewer)
            break
        except Busy:
            time.sleep(0.05)
    if out is None:
        out = {"busy": True, "next_action": "wait",
               "message": "Another reviewer is writing the ledger; check status again shortly."}
        print(json.dumps(out, indent=2) if a.json else out["message"])
        return
    if a.json:
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return
    print(f"round {out['round']} ({out['kind']}, {out['mode']}), phase {out['phase']}, "
          f"next action: {out['next_action']}")
    if out["waiting_on"]:
        print(f"waiting on: {', '.join(out['waiting_on'])}")
    for k in ("committed", "revealed"):
        if k in out:
            print(f"{k}: {out[k]}")
    if out["message"]:
        print(out["message"])
    for s in out["stale_signoffs"]:
        print(f"stale sign-off: {s['reviewer']} on {s['artifact']}")


def cmd_tally(a):
    with locked(a.dir, exclusive=False):
        st = load(a.dir)
    r = need_round(st, a.round, open_only=False)
    if r["kind"] == "findings":
        raise Refused("a findings round has no tally; read the review files")
    if not st.complete(a.round) and r["mode"] != "open":
        raise Refused(f"round {a.round} is not complete; its votes stay hidden until every ballot is in")
    rows = st.tally(a.round)
    if a.json:
        print(json.dumps(rows, indent=2))
        return
    print("| Item | " + " | ".join(st.roster) + " | Outcome |")
    print("| --- | " + " | ".join("---" for _ in st.roster) + " | --- |")
    for x in rows:
        print(f"| {x['id']} | " + " | ".join(x["votes"][p] for p in st.roster) + f" | {x['outcome']} |")


def cmd_assign(a):
    with locked(a.dir):
        st = load(a.dir)
        need_reviewer(st, a.owner)
        append_event(a.dir, {"type": "assign", "artifact": a.artifact, "owner": a.owner})
    print(f"{a.artifact} is owned by {a.owner}")


def cmd_fingerprint(a):
    if a.package:
        if not os.path.isdir(a.path):
            raise Refused(f"{a.path} is not a folder")
        text = manifest_text(a.path)
        if a.show:
            sys.stdout.write(text)
        print(sha256_bytes(text.encode("utf-8")))
        return
    h = current_sha(a.path, a.before)
    if h is None:
        raise Refused(f"{a.path} not found" + (f", or it has no line equal to {a.before!r}" if a.before else ""))
    print(h)


def cmd_signoff(a):
    with locked(a.dir):
        st = load(a.dir)
        need_reviewer(st, a.reviewer)
        if a.package and a.before:
            raise Refused("--before applies to a file, not to --package")
        cur = current_sha(a.artifact, a.before, a.package)
        if cur is None:
            raise Refused(f"cannot fingerprint {a.artifact}")
        if cur != a.sha:
            raise Refused(f"{a.artifact} is now {cur}, not {a.sha}; check it again before signing off")
        append_event(a.dir, {"type": "signoff", "reviewer": a.reviewer, "artifact": a.artifact, "sha": a.sha,
                             "before": a.before, "package": a.package, "vote": a.vote})
    print(f"{a.reviewer}: {a.vote} on {a.artifact} at {a.sha}")


def demote(md):
    return "\n".join(("##" + ln) if ln.startswith("#") else ln for ln in md.split("\n"))


def cmd_render(a):
    with locked(a.dir):
        st = load(a.dir)
        lines = ["<!-- Generated by consensus.py render. Do not edit by hand. -->", "",
                 f"# Review session: {st.session['objective']}", "",
                 f"- **Roster:** {', '.join(st.roster)}",
                 f"- **Default mode:** {MODE_NOTE[st.session['mode']]}",
                 f"- **Rule:** an item is adopted only when every reviewer agrees; after "
                 f"{st.session['max_amend']} amendment round(s) without unanimity, the user decides.", ""]
        for n in sorted(st.rounds):
            r = st.rounds[n]
            lines += [f"## Round {n} ({r['kind']}, {r['mode']})", ""]
            if r.get("target"):
                t = r["target"]
                flags = " --package" if t.get("package") else (f" --before {t['before']!r}" if t.get("before") else "")
                lines += [f"Pinned target: `{t['artifact']}`{flags} at `{t['sha']}`", ""]
            for it in r["items"]:
                lines.append(f"- **{it['id']}:** {it['text']}")
            lines.append("")
            done = st.complete(n)
            if r["kind"] == "findings":
                lines += [f"Findings in: {', '.join(sorted(r['revealed'])) or 'none yet'}"
                          + (f"; missing: {', '.join(r['missing'])}" if r["missing"] else "")
                          + ("" if done else f" (in progress; {len(r['commits'])} sealed)"), ""]
                continue
            if not done and r["mode"] != "open":
                if r["mode"] == "sealed":
                    lines.append(f"In progress: {len(r['commits'])}/{len(st.roster)} committed, "
                                 f"{len(r['revealed'])}/{len(st.roster)} revealed. Votes stay hidden until the "
                                 f"round is complete.")
                else:
                    lines.append("In progress: ballots are with the coordinator.")
                lines.append("")
                continue
            lines.append("| Item | " + " | ".join(st.roster) + " | Outcome |")
            lines.append("| --- | " + " | ".join("---" for _ in st.roster) + " | --- |")
            for x in st.tally(n):
                lines.append(f"| {x['id']} | " + " | ".join(x["votes"][p] for p in st.roster) + f" | {x['outcome']} |")
            lines.append("")
        if st.owners:
            lines += ["## Edit ownership", ""] + [f"- `{k}`: {v}" for k, v in sorted(st.owners.items())] + [""]
        if st.signoffs:
            stale = {(s["reviewer"], s["artifact"], s["before"], s["package"]) for s in st.stale_signoffs()}
            lines += ["## Sign-offs (latest per reviewer and target)", ""]
            for s in st.latest_signoffs():
                scope = " (package)" if s.get("package") else (f" (before {s['before']!r})" if s.get("before") else "")
                lines.append(f"- {s['reviewer']}: {s['vote']} on `{s['artifact']}`{scope} at `{s['sha']}`"
                             + (" (stale: it has changed since)"
                                if (s["reviewer"], s["artifact"], s.get("before"), bool(s.get("package"))) in stale
                                else ""))
            lines.append("")
        lines += ["## Review files", ""]
        for x in st.roster:
            p = os.path.join(a.dir, "reviews", f"{x}.md")
            if os.path.exists(p):
                with open(p, encoding="utf-8") as f:
                    lines += [f"<!-- reviews/{x}.md -->", demote(f.read().strip("\n")), ""]
        atomic_write(os.path.join(a.dir, "view.md"), "\n".join(lines).rstrip("\n") + "\n")
    print(f"wrote {os.path.join(a.dir, 'view.md')}")


def build_parser():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--dir", help="session folder (required for every command except fingerprint)")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init", help="create a session")
    s.add_argument("--objective", required=True)
    s.add_argument("--roster", required=True, help="comma-separated reviewer names")
    s.add_argument("--mode", choices=MODES, default="sealed", help="default mode for rounds")
    s.add_argument("--max-amend", type=int, default=2, help="amendment rounds before escalating to the user")
    s.add_argument("--artifact", action="append", help="artifact under review (repeatable)")

    s = sub.add_parser("open-round", help="freeze the options for the next round")
    s.add_argument("--round", type=int, required=True)
    s.add_argument("--kind", choices=KINDS, required=True)
    s.add_argument("--items", help="JSON file: list of {\"id\", \"text\"} (not for findings rounds)")
    s.add_argument("--prompt", help="what reviewers answer in a findings round")
    s.add_argument("--mode", choices=MODES, help="override the session's default mode for this round")
    s.add_argument("--target", help="acceptance rounds: the file, or folder with --package, being accepted")
    s.add_argument("--before", help="with --target: accept only the bytes before this line")
    s.add_argument("--package", action="store_true", help="with --target: accept a package folder")

    s = sub.add_parser("seal", help="sealed mode: commit a ballot or findings")
    s.add_argument("--round", type=int, required=True)
    s.add_argument("--reviewer", required=True)
    s.add_argument("--vote", nargs="+", help="ID=Agree|Disagree|Abstain for every item")
    s.add_argument("--findings", help="private findings file (findings rounds)")
    s.add_argument("--receipt", required=True, help="new private file outside the session folder")

    s = sub.add_parser("reveal", help="sealed mode: reveal after every reviewer has committed")
    s.add_argument("--round", type=int, required=True)
    s.add_argument("--reviewer", required=True)
    s.add_argument("--receipt", required=True)

    s = sub.add_parser("submit-findings", help="open or coordinator mode: record findings")
    s.add_argument("--round", type=int, required=True)
    s.add_argument("--reviewer", required=True)
    s.add_argument("--findings", help="file to append to your review file; omit if you wrote it there directly")

    s = sub.add_parser("vote", help="open mode: cast a visible ballot")
    s.add_argument("--round", type=int, required=True)
    s.add_argument("--reviewer", required=True)
    s.add_argument("--vote", nargs="+", required=True)

    s = sub.add_parser("import-batch", help="coordinator mode: import all ballots at once")
    s.add_argument("--round", type=int, required=True)
    s.add_argument("--file", required=True, help="JSON: {reviewer: {item: vote}}")

    s = sub.add_parser("close-round", help="close a complete round, or apply a cutoff")
    s.add_argument("--round", type=int, required=True)
    s.add_argument("--cutoff", action="store_true",
                   help="sealed: closes commitments if any are missing, otherwise closes reveals; "
                        "others: closes voting")

    s = sub.add_parser("status", help="non-blocking: where the session is and what to do next")
    s.add_argument("--reviewer")
    s.add_argument("--json", action="store_true")

    s = sub.add_parser("tally", help="per-item votes and outcomes once a round is complete")
    s.add_argument("--round", type=int, required=True)
    s.add_argument("--json", action="store_true")

    s = sub.add_parser("assign", help="record edit ownership of an artifact")
    s.add_argument("--artifact", required=True)
    s.add_argument("--owner", required=True)

    s = sub.add_parser("fingerprint", help="SHA-256 of a file, a file prefix or a package")
    s.add_argument("path")
    s.add_argument("--before", help="hash only the bytes before the first line equal to this text")
    s.add_argument("--package", action="store_true",
                   help="hash the manifest of '<sha256>  <relative path>' lines for every file under PATH")
    s.add_argument("--show", action="store_true", help="with --package, also print the manifest")

    s = sub.add_parser("signoff", help="record Accept or Reject against an exact fingerprint")
    s.add_argument("--reviewer", required=True)
    s.add_argument("--artifact", required=True, help="file, or folder with --package")
    s.add_argument("--sha", required=True)
    s.add_argument("--vote", choices=("Accept", "Reject"), required=True)
    s.add_argument("--before")
    s.add_argument("--package", action="store_true")

    sub.add_parser("render", help="write view.md")
    return p


def main(argv=None):
    a = build_parser().parse_args(argv)
    try:
        if a.cmd != "fingerprint":
            if not a.dir:
                raise Refused("--dir is required")
            if a.cmd != "init" and not os.path.isdir(a.dir):
                raise Refused(f"no session folder {a.dir}")
        globals()["cmd_" + a.cmd.replace("-", "_")](a)
    except Refused as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        print(f"refused: cannot use an input file: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
