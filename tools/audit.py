#!/usr/bin/env python3
"""Operational Process Audit & Self-Audit Tool.

Upholds Process 3 (Internal Self-Audit / Operational Measurement).
Reads the evidence chain (ledger.jsonl, rework.md), computes operational
metrics (yield, rework rate, cadence, lead time), runs mechanical gates,
and records the run's own receipt: `--report` is ONE invocation that writes the
dated artifact AND its telemetry run row, while `--stamp` records a row alone and
writes no artifact, so it does not satisfy the report step.

Usage:
  python3 tools/audit.py              # Run check & print metrics/gates
  python3 tools/audit.py --json       # Output machine-readable JSON
  python3 tools/audit.py --report     # Write evidence/scores/<date>-self-audit.md AND its run row
  python3 tools/audit.py --stamp      # Record a run row only (no artifact)
"""

from __future__ import annotations

import argparse
import ctypes
import datetime
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

REPO_ROOT = Path(__file__).resolve().parent.parent

def hygiene_namespace(repo_root: Path) -> str:
    """The scratch namespace this factory OWNS, resolved from ANY worktree (#174).

    `tools/hygiene.py` derives its own namespace from the directory the tool
    sits in, which is right only in the MAIN worktree: run from a linked
    worktree it globs `/tmp/<worktree-dir>-*`, a namespace belonging to nobody,
    and returns a clean verdict over a population it never examined. The
    canonical namespace is the main worktree's directory name, and
    `git rev-parse --git-common-dir` resolves it from either. A tree that is not
    a checkout at all falls back to its own directory name, which is the
    pre-#174 behaviour and the correct one there.
    """
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--git-common-dir"],
            cwd=repo_root, capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return repo_root.name
    if proc.returncode != 0 or not proc.stdout.strip():
        return repo_root.name
    git_dir = Path(proc.stdout.strip())
    if not git_dir.is_absolute():
        git_dir = repo_root / git_dir
    return git_dir.resolve().parent.name


def tree_condition(repo_root: Path) -> dict[str, Any]:
    """The tree condition this run READ, so a verdict carries its own provenance (#150).

    The audit reads the WORKING TREE -- it must, since that is the only tree a run has --
    so a peer lane's half-written file produces a verdict about the repository that the
    repository does not have. Measured twice, on the 2026-09-23 and 09-24 runs: a DEGRADED
    verdict naming one failure whose file was VALID at HEAD and invalid only in an
    uncommitted working-tree edit, so a reader took a lane's mid-turn state for a defect
    of the repository.

    The value is computed ONCE and both surfaces print FROM it, never re-deriving it: a
    reader that recomputes the condition can disagree with the run that experienced it
    (HQ ruling n=1167).

    A tree that is not a checkout, or a git that cannot answer, yields `None` for the sha
    and an EMPTY list. An unreadable tree is not a clean one, and `head_sha: None` says so
    rather than rendering as zero modifications.
    """
    head_sha: str | None = None
    modified: list[str] = []
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=repo_root, capture_output=True, text=True, timeout=10,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            head_sha = proc.stdout.strip()
        proc = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=no"],
            cwd=repo_root, capture_output=True, text=True, timeout=10,
        )
        if proc.returncode == 0:
            for line in proc.stdout.splitlines():
                if len(line) > 3:
                    modified.append(line[3:].strip())
    except (OSError, subprocess.SubprocessError):
        pass
    return {"head_sha": head_sha, "modified_count": len(modified), "modified_paths": modified}


# The telemetry reader is the SHARED predicate, never a local re-parse (issue #90).
# `n=405` PART 5 rules the CLASS — "it is why the class, not the three call sites, is
# the ruling" — so a fourth site may not carry its own scan. The path insert is the
# sibling form: this file is run as a script (its own dir is already on the path) and
# imported by `tests/`, and both must resolve the same reader.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from field_predicate import (  # noqa: E402
    declared_rework,
    declared_telemetry,
    mentioned_telemetry,
    declared_cause_count,
    declared_outcome_values,
)

# The gate-budget reader, on the SAME path-insert convention and for the same
# reason: this file is run as a script (its own dir is already on the path) and
# imported by `tests/`, and both must resolve the same reader (issue #94).
from gate_budget import (  # noqa: E402
    GATES_MANIFEST_ENV,
    GateBudgetManifestError,
    GateBudgets,
    TIMEOUT_EXIT_CODE,
    gate_key_for_cmd,
    gates_manifest_path,
    load_gate_budgets,
)

# The register's INTAKE metric (issue #271, HQ ruling 2026-10-02T18:21:56Z leg 2), on the
# same path-insert convention and for the same reason as the two readers above. It is
# GUARDED, because the store it reads lives OUTSIDE the tree: a bootstrapped factory has no
# register, and an unguarded import would make this file unrunnable there -- the failure #68
# recorded for a cron-table reader. The reader resolves the store itself and returns NOT RUN
# with its reason, so an absent register reports an absence rather than a zero.
try:  # noqa: E402
    from intake_metric import (
        format_line as _intake_line,
        intake_stats as _intake_stats,
        resolve_store as _intake_store,
    )
except ImportError:  # pragma: no cover - a tree shipping audit.py without the reader
    _intake_line = _intake_stats = _intake_store = None

# The `Subject` column's vocabulary, named once. `tests/test_rework.py` enforces the
# same three values on the document; they live here as well because the audit *reads*
# the column to derive a numerator, and a second hand-written pattern would let the
# gate and the reader disagree about what a determinate link looks like.
SUBJECT_NONE = "none"
SUBJECT_PRE_COLUMN = "not recorded (pre-column)"
SUBJECT_WORK_UNIT_RE = re.compile(r"#\d+")



# The `outcome` field's domain, named once (`docs/processes.md`: accepted · reworked ·
# abandoned · failed). Anything outside it is not an outcome, it is a typo.
OUTCOME_DOMAIN = ("accepted", "reworked", "abandoned", "failed")

def declared_outcome(detail: str) -> tuple[str, str | None]:
    """What the row DECLARES about its outcome: (bucket, problem).

    The bucket is one of the four domain values, or `"unstated"` when the row
    declares no outcome at all, or `"invalid:<value>"` when it declares one outside
    the domain. `problem` is a readable report for the two non-domain cases.

    Three rules. The first is #53 (ruling n=333 clause 4); the other two are its
    consequences, and the third was not delivered until #498 conformed this reader.

    * **Read the CANONICAL TRAILER, not `outcome=` in free prose.** The read is
      `field_predicate.declared_outcome_values` — the same positional read
      (`trailer_tokens` -> `keyed_value`) that `declared_rework`, `declared_duty` and
      `declared_telemetry_provenance` compose. It was NOT always so: until #498 this
      function hand-rolled a scan of the WHOLE detail and took the LAST `outcome=`
      token, which equals the trailer read only while the trailer is intact AND
      terminal. The DOMAIN stays here, beside `OUTCOME_DOMAIN`; only the READ moved,
      because a bucket is a classification and not a read.
    * **An earlier mention is prose, not a declaration.** `#53`'s live instance was a
      close row whose prose read `outcome=accepted.`, and the sentence's full stop
      travelled inside the value — which dropped a genuinely accepted work unit out of
      the success set.
    * **A token OUTSIDE the run is never a value at all.** The old reader cured the
      `#53` direction and left its mirror: measured at 3435 rows (#498), 61 rows
      diverged from the positional read, every one of them on a token outside its run,
      and the fabrications run BOTH ways — `n=2028` declares `telemetry=unavailable`
      and read as `failed` off prose quoting another row's trailer, `n=3275` declares
      `duty=completed` and read as `accepted` off a quotation, `n=1062` states it
      deliberately carries no `outcome=` and read as declaring `,`.

    An EMPTY value is a MENTION, not a declaration: `keyed_value` refuses an empty value
    by design, so `outcome=` states nothing even inside the run and the row reads
    UNKNOWN. A malformed value must be IN the run to be reported at all.

    An unstated outcome is UNKNOWN. It is never `accepted`: that default is the
    defect this clause removes, and it is why the two headline rates could only
    report success.
    """
    values = declared_outcome_values(detail)
    if not values:
        return "unstated", None
    value = values[-1]
    if value in OUTCOME_DOMAIN:
        return value, None
    return (
        f"invalid:{value}",
        f"outcome value {value!r} is outside the domain {OUTCOME_DOMAIN} — "
        f"reported, never bucketed as a verdict",
    )

def rework_bucket(value: str) -> str:
    """The FORM of a declared `rework` value — one bucket, never a verdict (#106).

    `work_unit` — a reference to the entry this close produced (`#N`), tested with the
    same `SUBJECT_WORK_UNIT_RE` the rework log's Subject column uses, so the count here
    and the gate that RESOLVES those references agree by construction. `none` — the close
    states it produced no entry. `unstated` — the row carries the absence token itself
    (#53 clause 2: an unrecorded disposition is UNKNOWN, never a value). `invalid:<value>`
    — anything else, reported by name rather than bucketed as a disposition.

    Classification lives here and not in `field_predicate.py` because it needs this
    module's vocabulary (`SUBJECT_WORK_UNIT_RE`, `SUBJECT_NONE`) and importing upward
    would invert the dependency; the POSITIONAL read stays there, where it is shared.
    `tests/test_rework_declared_landed.py` imports THIS function, so a value is never
    classified two ways.
    """
    if SUBJECT_WORK_UNIT_RE.fullmatch(value):
        return "work_unit"
    if value == SUBJECT_NONE:
        return "none"
    if value == "unstated":
        return "unstated"
    return f"invalid:{value}"

def format_rework_declaration_note(stats: dict[str, Any]) -> str:
    """The declaration count's buckets, so the share is never read alone (#106).

    Every bucket is printed. A row carrying `rework=unstated` is UNDECLARED, not a
    declaration — and a value outside the vocabulary is reported by name, because a
    malformed declaration silently counted as one is the defect the marker exists to
    make visible. The note states the PREDICATE with the number: the canonical trailer,
    read by position.
    """
    buckets = stats.get("rework_declarations_by_bucket", {}) or {}
    undeclared = stats.get("close_events", 0) - stats.get("close_rows_declaring_rework", 0)
    parts = [
        f"rework=#N {buckets.get('work_unit', 0)}",
        f"rework=none {buckets.get('none', 0)}",
        f"undeclared {undeclared}",
    ]
    if buckets.get("unstated", 0):
        parts.append(f"of which state rework=unstated {buckets.get('unstated', 0)}")
    invalid = stats.get("invalid_rework_reports", []) or []
    if invalid:
        parts.append(f"invalid {len(invalid)}")
    return (
        "canonical trailer read by position: " + "; ".join(parts)
        + " (printed, never gated — n=386 clause 5)"
    )


def format_yield_percent(value: float | None) -> str:
    """The yield as a percentage — THE rounding site, so every surface states one number.

    Origin (#143): one ratio was rendered two ways. The run row's `yield=` TRUNCATED
    (`int(ratio * 100)`) while the report ROUNDED to 1 dp, so a single run published two
    yields — and the divergence is not a large-denominator curiosity: modelled over all
    `a/d` pairs for d in 1..399, **74,451 of 80,199** diverge, the first at `1/3` (row
    `33%` against report `33.3%`). A fix scoped by denominator threshold would therefore
    be scoped wrong.

    The cure is to remove the SECOND rounding rather than trade truncation for a smaller
    error: this function is the only place a ratio becomes a percentage, and every
    renderer calls it. `None` means no run row stated an outcome, which is `n/a` and
    never `0%` — an unstated yield is UNKNOWN, not a failure.
    """
    return "n/a" if value is None else f"{round(value * 100, 1)}%"

def format_cost_usd(value: float | None) -> str:
    """A per-task cost figure — `n/a` when the ratio is UNDEFINED, never `$0.0000`.

    Origin (#620): a zero denominator published `0.0`, which renders as `$0.0000` — "a
    successful task costs nothing", the most favourable possible value for the least
    measurable state. The yield already carries the three-state contract (`None` -> `n/a`);
    a cost ratio whose denominator is zero is undefined in exactly the same way, so it
    travels the same shape rather than defaulting to a number nobody measured.
    """
    return "n/a" if value is None else f"${value:.4f}"

def format_elapsed_seconds(elapsed_secs: float) -> str:
    """The run row's `duration=` value, rendered from the run's OWN measured wall time.

    `duration=` is a TELEMETRY key — `docs/instruments/ledger.md` names it among the
    measurements the tool supplies — so a value in it must be one the emitting path
    measured. This function is the ONE site that renders it, and it takes the number as
    an argument precisely so no literal can live in the key: a constant here would be a
    fabricated measurement, which is not repaired by being small (#276, the #130 class).

    Integer seconds, matching every sibling run row's form (`duration=3s`, `duration=0s`).
    A sub-second run renders `0s`, which is a MEASUREMENT and not a floor: the audit
    stamps its row after the whole gate suite, so `0s` is a fact about a run that took
    less than a second, never a default standing in for an unmeasured one.
    """
    return f"{int(elapsed_secs)}s"

# THE SELF-AUDIT'S OWN SUBJECT STEM (#324). Two lawful forms name a self-audit row: the
# legacy bare stem, stamped before the run date was carried (rows n=29, n=1980, n=2027),
# and the dated form `internal-self-audit-YYYY-MM-DD` this change starts emitting. Both
# are matched by ONE predicate so the cadence check and any future reader cannot disagree
# about what counts as a self-audit row.
SELF_AUDIT_SUBJECT_STEM = "internal-self-audit"

# The declared cadence window: a daily duty, held at 30 hours so one late run does not
# read as a missed day. It is a WINDOW, never a schedule — this check reads no cron.
CADENCE_WINDOW_HOURS = 30.0


def self_audit_duty(outcome: str, gate_summary: str) -> str:
    """The run's duty disposition, in the three-token vocabulary the ruling fixed (#324).

    `skipped` is NOT a failure: a stamp-only run (`--stamp` with no gates) took no
    verdict, so recording it as `failed` would be a verdict nobody took, and recording it
    as `completed` would claim a duty it never discharged. Derived from the SAME
    `gate_summary`/`outcome` the row already carries, so the two can never disagree.
    """
    if gate_summary == "skipped":
        return "skipped"
    return "completed" if outcome == "accepted" else "failed"


def self_audit_subject_matches(subject: Any) -> bool:
    """True when `subject` names an internal self-audit row, and nothing else.

    BOUNDARY-CHECKED, in the shape of `patrol_host_state.receipt_subject_matches`: a
    subject that merely STARTS with the stem is not a self-audit row. So
    `internal-self-audit-notes` fails (the tail is not a date),
    `internal-self-audit-2026-13-01` fails (month 13 is not a date), and
    `internal-self-audit-2026-11-180` fails (the character after the date is a digit,
    which makes it a longer number rather than a date). This is what stops a future
    subject that happens to share the prefix from silently satisfying the cadence check.
    """
    text = str(subject or "")
    if text == SELF_AUDIT_SUBJECT_STEM:
        return True
    prefix = f"{SELF_AUDIT_SUBJECT_STEM}-"
    if not text.startswith(prefix):
        return False
    rest = text[len(prefix):]
    date_part, tail = rest[:10], rest[10:]
    if len(date_part) != 10:
        return False
    try:
        datetime.date.fromisoformat(date_part)
    except ValueError:
        return False
    return not tail[:1].isdigit()


def format_run_row_detail(
    stats: dict[str, Any], outcome: str, gate_summary: str, elapsed_secs: float
) -> str:
    """The self-audit run row's canonical detail — the ONE site that renders its `yield=`.

    Factored out so the row is PROBEABLE (#143): the row and the report disagreed because
    each rendered the ratio itself, and a probe that can only reach the report cannot catch
    the row's arithmetic. This function and the report's renderers all call
    `format_yield_percent`, so their agreement is an identity rather than a coincidence.

    `duration=` is rendered from `elapsed_secs` — the caller's own measurement of the run
    — and never from a literal (#276). `turns=0` is honest: a mechanical run takes no agent
    turns, so it stays.

    `duty=` is the TRAILER and is appended last (#324): three tokens for three states, so a
    stamp-only run is `skipped` rather than being misread as either a completion or a
    failure. It sits at the end deliberately — every existing reader matches `gate=` and
    `yield=` as substrings, so a token inserted between them would move nothing while a
    trailer cannot disturb them at all.
    """
    return (
        f"duration={format_elapsed_seconds(elapsed_secs)} turns=0 outcome={outcome} "
        f"gate={gate_summary} "
        f"yield={format_yield_percent(stats.get('first_pass_yield'))} "
        f"duty={self_audit_duty(outcome, gate_summary)}"
    )

def format_yield_rate(stats: dict[str, Any]) -> str:
    """The yield as a percentage, or `n/a` when no run row states an outcome."""
    return format_yield_percent(stats.get("first_pass_yield"))

def format_yield_note(stats: dict[str, Any]) -> str:
    """The yield's population and coverage, as the note column states it (clause 5)."""
    accepted = stats.get("runs_by_outcome", {}).get("accepted", 0)
    population = stats.get("first_pass_yield_population", 0)
    total = stats.get("run_events", 0)
    return (
        f"{accepted} accepted runs ÷ {population} runs stating an outcome "
        f"(coverage: {population} of {total} run rows)"
    )

def format_yield_text(stats: dict[str, Any]) -> str:
    """First-Pass Yield with its population and its coverage (clause 5).

    A rate is never printed alone. The undeclared rows are excluded from the ratio
    and COUNTED BESIDE IT, because counting them as accepted is the defect and
    counting them as failures would be a second fabrication in the other direction.
    The coverage is a printed disclosure, never a gate (clause 6): against
    append-only historical rows a threshold would be permanently RED with no lawful
    repair, which is the empty-repair-space defect ruled at n=328.
    """
    value = stats.get("first_pass_yield")
    population = stats.get("first_pass_yield_population", 0)
    total = stats.get("run_events", 0)
    accepted = stats.get("runs_by_outcome", {}).get("accepted", 0)
    rate = ("n/a — no run row states an outcome" if value is None
            else format_yield_percent(value))
    return (
        f"{rate} ({accepted} accepted runs ÷ {population} runs stating an outcome "
        f"— coverage: {population} of {total} run rows)"
    )

def format_cost_per_success_text(stats: dict[str, Any]) -> str:
    """Cost / Successful Task with its population and its coverage (clause 5)."""
    return (
        f"{format_cost_usd(stats.get('cost_per_successful_task_usd'))} "
        f"(${stats.get('total_cost_usd', 0.0):.4f} total cost ÷ "
        f"{stats.get('successful_closed_tasks', 0)} accepted closed subjects "
        f"— coverage: {stats.get('close_rows_stating_outcome', 0)} of "
        f"{stats.get('close_events', 0)} close rows state an outcome)"
    )

def format_cost_note(stats: dict[str, Any]) -> str:
    """Cost / Successful Task's population and coverage, for the note column."""
    return (
        f"${stats.get('total_cost_usd', 0.0):.4f} total cost ÷ "
        f"{stats.get('successful_closed_tasks', 0)} accepted closed subjects "
        f"(coverage: {stats.get('close_rows_stating_outcome', 0)} of "
        f"{stats.get('close_events', 0)} close rows state an outcome)"
    )

def format_out_of_trailer_note(stats: dict[str, Any]) -> str:
    """Which rows carry telemetry-shaped tokens the trailer scope EXCLUDED (issue #90).

    The count alone is a number without a referent: a reader cannot tell a census from
    a measurement without seeing the rows. So the note names them, and says why they
    are out — an exclusion that cannot be audited is indistinguishable from a loss.
    """
    rows = stats.get("out_of_trailer_rows", []) or []
    if not rows:
        return "none — every telemetry-shaped token in the ledger sits inside a canonical trailer"
    named = ", ".join(f"n={row.get('n')} ({row.get('event')})" for row in rows)
    return (
        "excluded from the totals above BY DESIGN: these rows carry a telemetry-shaped "
        f"token outside the canonical trailer — {named}. Read each as prose, not as spend"
    )

def format_undeclared_text(stats: dict[str, Any]) -> str:
    """What the ledger does NOT say, reported rather than absorbed (clause 4)."""
    reports = stats.get("invalid_outcome_reports", []) or []
    invalid = (
        f"; {len(reports)} invalid value(s) reported"
        if reports
        else "; no invalid value reported"
    )
    return (
        f"{stats.get('unstated_run_rows', 0)} run rows and "
        f"{stats.get('unstated_close_rows', 0)} close rows state none — UNKNOWN, "
        f"never accepted{invalid}"
    )

# The read instant's ONE form (#142). The gate parses THIS shape, so the writer and the
# reader hold one predicate rather than two that drift: `%Y-%m-%dT%H:%M:%SZ`, UTC, seconds
# precision -- the ledger's own `ts` form, so a reader needs no new habit.
READ_INSTANT_FORM = "%Y-%m-%dT%H:%M:%SZ"

def parse_ledger(ledger_path: Path) -> tuple[dict[str, Any], set[str]]:
    """Parse ledger.jsonl and calculate operational delivery metrics, including token/cost economics.

    Returns the metrics payload *and* the set of distinct closed work units. The set
    travels beside the numbers rather than being re-derived per consumer, because it
    IS the denominator every per-task rate names: handing each rate its own copy of
    the count is how two rates come to state different populations (#34).
    """
    if not ledger_path.is_file():
        return {
            "exists": False,
            "total_events": 0,
            "event_counts": {},
            "closed_tasks": 0,
            "closed_subjects": 0,
            "close_events": 0,
            "intake_tasks": 0,
            "run_events": 0,
            "runs_by_outcome": {},
            "close_rows_by_outcome": {},
            "run_rows_stating_outcome": 0,
            "close_rows_stating_outcome": 0,
            "unstated_run_rows": 0,
            "unstated_close_rows": 0,
            "invalid_outcome_reports": [],
            "rework_declarations_by_bucket": {},
            "close_rows_declaring_rework": 0,
            "rework_declaration_rate": 0.0,
            "invalid_rework_reports": [],
            "first_pass_yield": 1.0,
            "first_pass_yield_population": 0,
            "first_pass_yield_coverage": [0, 0],
            "lead_times_sec": [],
            "avg_lead_time_sec": 0.0,
            "total_cost_usd": 0.0,
            "avg_cost_per_closed_task_usd": None,
            "cost_per_successful_task_usd": None,
            "successful_closed_tasks": 0,
            "total_tokens_in": 0,
            "total_tokens_out": 0,
            "total_turns": 0,
            "out_of_trailer_rows": [],
            "out_of_trailer_count": 0,
            "latest_closed_subject": None,
            "spot_check": None,
        }, set()

    events: list[dict[str, Any]] = []
    with open(ledger_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    events.append(json.loads(line))
                except Exception:
                    pass

    event_counts: dict[str, int] = {}
    subjects_intake: dict[str, str] = {}
    subjects_claim: dict[str, str] = {}
    subjects_close: dict[str, str] = {}
    lead_times_sec: list[float] = []

    runs_by_outcome: dict[str, int] = {
        "accepted": 0,
        "failed": 0,
        "reworked": 0,
        "abandoned": 0,
    }
    close_rows_by_outcome: dict[str, int] = {}
    run_rows_stating_outcome = 0
    close_rows_stating_outcome = 0
    invalid_outcome_reports: list[str] = []
    # The close trailer's `rework` marker — the disposition a close DECLARES (#106,
    # ruling `n=386` clause 5). Read through the ONE predicate, `declared_rework`.
    rework_declarations_by_bucket: dict[str, int] = {}
    close_rows_declaring_rework = 0
    invalid_rework_reports: list[str] = []
    total_runs = 0
    total_cost_usd = 0.0
    total_tokens_in = 0
    total_tokens_out = 0
    total_turns = 0
    # Rows carrying a telemetry-shaped token OUTSIDE the canonical trailer (issue #90).
    # Recorded, never aggregated: they are the rows the trailer scope deliberately set
    # aside, and the count is what makes that exclusion auditable.
    out_of_trailer_rows: list[dict[str, Any]] = []

    successful_closed_subjects: set[str] = set()
    close_events = 0

    for ev in events:
        ev_type = ev.get("event", "unknown")
        event_counts[ev_type] = event_counts.get(ev_type, 0) + 1
        subj = ev.get("subject", "")
        ts = ev.get("ts", "")
        detail = ev.get("detail", "")

        # Telemetry is read from the canonical TRAILER, by POSITION and never by event
        # (issue #90 — this is `n=405` PART 5's class at its FOURTH call site). The old
        # form split the whole detail and took every `key=value` token, so a row that
        # REPORTED numbers was read as TAKING them: `n=382` is an intake row whose
        # `cost_usd=26` is a census — "26 close rows carry cost_usd" — and it became
        # the second-largest single cost in the ledger. Scope spans EVERY event, not
        # `close` only: 22 `run` rows carry canonical trailer telemetry, so an
        # event-scoped predicate would drop them.
        declared = declared_telemetry(detail)
        for key, value in declared:
            try:
                if key in ("cost_usd", "cost"):
                    total_cost_usd += float(value.rstrip("$"))
                elif key in ("tokens_in", "in_tokens"):
                    total_tokens_in += int(value)
                elif key in ("tokens_out", "out_tokens"):
                    total_tokens_out += int(value)
                elif key == "turns":
                    total_turns += int(value)
            except ValueError:
                pass

        # The rows whose telemetry-shaped tokens sit OUTSIDE the trailer, so the scope
        # above is auditable rather than silent. Visibility ONLY: these tokens are NOT
        # aggregated — that is the whole point — but a reader must be able to see what
        # the trailer scope set aside, and where. A multiset difference, so a token
        # both declared and merely mentioned still reports the mention.
        leftover = Counter(f"{k}={v}" for k, v in mentioned_telemetry(detail)) - Counter(
            f"{k}={v}" for k, v in declared
        )
        if leftover:
            out_of_trailer_rows.append(
                {"n": ev.get("n"), "event": ev_type, "tokens": sorted(leftover)}
            )

        if ev_type == "intake" and subj and subj not in subjects_intake:
            subjects_intake[subj] = ts
        elif ev_type == "claim" and subj and subj not in subjects_claim:
            subjects_claim[subj] = ts
        elif ev_type == "close" and subj:
            subjects_close[subj] = ts
            close_events += 1
            close_outcome, close_problem = declared_outcome(detail)
            close_rows_by_outcome[close_outcome] = close_rows_by_outcome.get(close_outcome, 0) + 1
            if close_problem:
                invalid_outcome_reports.append(f"n={ev.get('n')} close {subj}: {close_problem}")
            if close_outcome in OUTCOME_DOMAIN:
                close_rows_stating_outcome += 1
            if close_outcome == "accepted":
                successful_closed_subjects.add(subj)
            # One ROW declares one disposition, so the row count is taken once per
            # row however many tokens the run carries (the law gives a row one; the
            # list is what lets the resolving gate see every token it must resolve).
            row_declares = False
            for rework_value in declared_rework(detail):
                bucket = rework_bucket(rework_value)
                rework_declarations_by_bucket[bucket] = (
                    rework_declarations_by_bucket.get(bucket, 0) + 1
                )
                if bucket in ("work_unit", "none"):
                    row_declares = True
                elif bucket.startswith("invalid:"):
                    invalid_rework_reports.append(
                        f"n={ev.get('n')} close {subj}: rework value {rework_value!r} "
                        f"is not a work-unit reference (#N) or 'none'"
                    )
            if row_declares:
                close_rows_declaring_rework += 1

            if subj in subjects_intake:
                try:
                    t_in = datetime.datetime.fromisoformat(subjects_intake[subj].replace("Z", "+00:00"))
                    t_cl = datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
                    diff = (t_cl - t_in).total_seconds()
                    if diff >= 0:
                        lead_times_sec.append(diff)
                except Exception:
                    pass

        elif ev_type == "run":
            total_runs += 1
            outcome, outcome_problem = declared_outcome(detail)
            runs_by_outcome[outcome] = runs_by_outcome.get(outcome, 0) + 1
            if outcome_problem:
                invalid_outcome_reports.append(f"n={ev.get('n')} run {subj}: {outcome_problem}")
            if outcome in OUTCOME_DOMAIN:
                run_rows_stating_outcome += 1

    # First-pass yield: accepted runs ÷ the run rows that STATE an outcome.
    #
    # Not ÷ every run row. A row declaring no outcome is UNKNOWN, not a success
    # (#53, ruling n=333 clause 2): counting it as accepted is the defect, and
    # counting it as a failure would be a second fabrication in the other
    # direction. So it is excluded from the ratio and COUNTED BESIDE IT — the
    # printed coverage is what tells a reader how much of the ledger the number
    # speaks for (clause 5). No gate rides on the coverage (clause 6): against
    # append-only historical rows a threshold would be permanently RED with no
    # lawful repair, the empty-repair-space defect ruled at n=328.
    #
    # With runs present and not one stating an outcome the ratio is UNDEFINED, and
    # 1.0 would be exactly the favourable fabrication this clause removes.
    unstated_run_rows = runs_by_outcome.get("unstated", 0)
    unstated_close_rows = close_rows_by_outcome.get("unstated", 0)
    if run_rows_stating_outcome > 0:
        yield_val: float | None = (
            runs_by_outcome.get("accepted", 0) / run_rows_stating_outcome
        )
    elif total_runs > 0:
        yield_val = None
    else:
        yield_val = 1.0

    avg_lead_time = (sum(lead_times_sec) / len(lead_times_sec)) if lead_times_sec else 0.0
    # The work unit is a distinct closed SUBJECT, never a close ROW: a subject that is
    # re-opened and closed again carries two close rows, and counting rows would inflate
    # every per-task denominator. `close_events` travels beside it so the two are
    # reconcilable rather than silently disagreeing.
    closed_count = len(subjects_close)
    successful_closed_tasks = len(successful_closed_subjects)
    # An UNDEFINED quotient is `None`, never `0.0` (#620): a zero denominator publishes
    # `$0.0000`, which reads as "this costs nothing" — the flattering value for a state
    # nobody measured. `None` travels to the formatter as `n/a`.
    avg_cost_per_closed_task = (total_cost_usd / closed_count) if closed_count > 0 else None
    cost_per_successful_task = (
        total_cost_usd / successful_closed_tasks if successful_closed_tasks > 0 else None
    )

    # Spot check the latest closed subject
    latest_closed = None
    spot_check = None
    for ev in reversed(events):
        if ev.get("event") == "close":
            latest_closed = ev.get("subject")
            break

    if latest_closed:
        has_in = latest_closed in subjects_intake
        has_clm = latest_closed in subjects_claim
        spot_check = {
            "subject": latest_closed,
            "intake_verified": has_in,
            "claim_verified": has_clm,
            "close_verified": True,
            "sequence_intact": has_in and has_clm,
        }

    return {
        "exists": True,
        "total_events": len(events),
        "event_counts": event_counts,
        "closed_tasks": closed_count,
        "closed_subjects": closed_count,
        "close_events": close_events,
        "intake_tasks": len(subjects_intake),
        "run_events": total_runs,
        "runs_by_outcome": runs_by_outcome,
        "close_rows_by_outcome": close_rows_by_outcome,
        "run_rows_stating_outcome": run_rows_stating_outcome,
        "close_rows_stating_outcome": close_rows_stating_outcome,
        "unstated_run_rows": unstated_run_rows,
        "unstated_close_rows": unstated_close_rows,
        "invalid_outcome_reports": invalid_outcome_reports,
        "rework_declarations_by_bucket": rework_declarations_by_bucket,
        "close_rows_declaring_rework": close_rows_declaring_rework,
        "rework_declaration_rate": round(
            close_rows_declaring_rework / close_events if close_events > 0 else 0.0, 4
        ),
        "invalid_rework_reports": invalid_rework_reports,
        # The RAW ratio, never pre-rounded (#143). A 4 dp pre-round here was the second
        # site that made the disagreement: `int(round(r,4)*100)` and `round(round(r,4)*100,1)`
        # are two operations on two different numbers. One rounding, in the formatter.
        "first_pass_yield": yield_val,
        "first_pass_yield_population": run_rows_stating_outcome,
        "first_pass_yield_coverage": [run_rows_stating_outcome, total_runs],
        "lead_times_sec": lead_times_sec,
        "avg_lead_time_sec": round(avg_lead_time, 1),
        "total_cost_usd": round(total_cost_usd, 4),
        "avg_cost_per_closed_task_usd": (
            None if avg_cost_per_closed_task is None else round(avg_cost_per_closed_task, 4)
        ),
        "cost_per_successful_task_usd": (
            None if cost_per_successful_task is None else round(cost_per_successful_task, 4)
        ),
        "successful_closed_tasks": successful_closed_tasks,
        "total_tokens_in": total_tokens_in,
        "total_tokens_out": total_tokens_out,
        "total_turns": total_turns,
        "out_of_trailer_rows": out_of_trailer_rows,
        "out_of_trailer_count": len(out_of_trailer_rows),
        "latest_closed_subject": latest_closed,
        "spot_check": spot_check,
    }, set(subjects_close)


def parse_rework(rework_path: Path, closed_subject_set: set[str]) -> dict[str, Any]:
    """Parse rework.md for defects, unprevented items, and both rework rates.

    Two forms are returned, each named with its own denominator, because two
    different numbers travel under the name "rework rate" and the wrong one gets
    quoted:

      * rework_share     — entries ÷ (closed subjects + entries): how much of the
                           work done was repair. The form comparable across factories.
      * rework_per_close — entries ÷ closed subjects: repair paid per unit of
                           planned work.

    The denominator is distinct closed SUBJECTS, never close rows: a subject
    re-closed after a re-open must not inflate it. It arrives as the ledger's own
    closed-subject SET rather than as a count, so the population cannot drift between
    this function and its caller.

    A third metric is returned: **change fail rate** (O2 Stability) — closes that
    produced a rework entry ÷ closed work units — with its linkage coverage. The
    numerator is DERIVED from the `Subject` column, never stated: an entry counts only
    when its Subject names a work unit that actually closed, so a `#N` pointing at
    something that never landed is not a failed change. Coverage is mandatory and
    travels in the same payload, because an under-linked numerator of 0 reads as
    "nothing ever failed" when the truth is "nothing is linked".
    """
    closed_subjects = len(closed_subject_set)
    if not rework_path.is_file():
        return {
            "exists": False,
            "total_entries": 0,
            "unprevented_entries": 0,
            "closed_subjects": closed_subjects,
            "rework_share": 0.0,
            "rework_per_close": 0.0,
            "change_fail_rate": 0.0,
            "change_fail_rate_numerator": 0,
            "change_fail_rate_denominator": closed_subjects,
            "subject_coverage": 0.0,
            "subject_coverage_numerator": 0,
            "subject_coverage_denominator": 0,
        }

    entries = 0
    unprevented = 0
    determinate = 0
    change_failures = 0
    with open(rework_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line.startswith("|") and not line.startswith("| Column") and not line.startswith("|---"):
                parts = [p.strip() for p in line.split("|")]
                if len(parts) >= 7 and parts[1] and not parts[1].startswith("Date") and not parts[1].startswith("*"):
                    entries += 1
                    prevented_col = parts[6].lower()
                    if "nothing yet" in prevented_col or not prevented_col:
                        unprevented += 1
                    subject_col = parts[7] if len(parts) > 7 else ""
                    if SUBJECT_WORK_UNIT_RE.fullmatch(subject_col):
                        determinate += 1
                        if subject_col in closed_subject_set:
                            change_failures += 1
                    elif subject_col == SUBJECT_NONE:
                        # Not attributable to a closed work unit: determinate, not a failure.
                        determinate += 1

    rework_share = (entries / (closed_subjects + entries)) if (closed_subjects + entries) > 0 else 0.0
    rework_per_close = (entries / closed_subjects) if closed_subjects > 0 else 0.0
    change_fail_rate = (change_failures / closed_subjects) if closed_subjects > 0 else 0.0
    subject_coverage = (determinate / entries) if entries > 0 else 0.0

    return {
        "exists": True,
        "total_entries": entries,
        "unprevented_entries": unprevented,
        "closed_subjects": closed_subjects,
        "rework_share": round(rework_share, 4),
        "rework_per_close": round(rework_per_close, 4),
        "change_fail_rate": round(change_fail_rate, 4),
        "change_fail_rate_numerator": change_failures,
        "change_fail_rate_denominator": closed_subjects,
        "subject_coverage": round(subject_coverage, 4),
        "subject_coverage_numerator": determinate,
        "subject_coverage_denominator": entries,
    }

def parse_intake_metric(days: float = 30.0) -> dict[str, Any]:
    """The register's intake metric — how many of the OWNER's answers declined the question.

    Issue #271, HQ ruling 2026-10-02T18:21:56Z, leg 2: *"The measurement round counts, over
    a window, the answers whose text declines the question as internal, and prints
    `declined-as-internal: N of M answered` beside the existing human-gate count."*

    **Printed, never gated.** The predicate is a pattern set over free text -- semantics a
    gate cannot judge -- so the population is reported and the trend read by a human, the
    same shape the rework rates above already use. This closes the second half of the
    defect: the law declares the OPEN-QUESTION COUNT to be the human-gate metric, so a
    question that was internal all along over-reports the owner's queue by exactly the
    mis-routed volume, and until this number is printed nothing measures the leak.

    **NOT RUN is a first-class result and carries its reason.** The store lives outside this
    tree, so a factory with no register reports the absence rather than a zero: an absent
    store and a store with no declines must never read alike, or the metric's own silence
    becomes indistinguishable from a clean run.
    """
    absent = {
        "status": "not_run",
        "reason": "",
        "answered": 0,
        "declined": 0,
        "share": 0.0,
        "window_days": days,
        "matched": [],
    }
    if _intake_store is None:
        absent["reason"] = "tools/intake_metric.py is not present in this tree"
        return absent
    path, reason = _intake_store()
    if path is None:
        absent["reason"] = reason
        return absent
    try:
        store = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        absent["status"] = "unreadable"
        absent["reason"] = f"{path}: {exc}"
        return absent
    stats = _intake_stats(store, days=days)
    stats["status"] = "measured"
    stats["store"] = str(path)
    return stats


KILL_DRAIN_SEC = 5.0
"""How long a killed gate's pipes are given to drain before its output is abandoned.

Bounded rather than unbounded: the subtree was just SIGKILLed, so the pipes close as soon
as the kernel has reaped it -- but a grandchild that escaped the group could hold one open
forever, and a drain with no ceiling would turn a budget kill into a second hang.
"""

def _kill_gate_tree(proc: subprocess.Popen) -> str:
    """SIGKILL the gate's whole PROCESS GROUP, and say in words what was signalled.

    THE SUBTREE, NOT THE CHILD (#629 condition 3). `Popen.kill()` -- and the kill
    `subprocess.run` performs for you on a timeout -- signals the DIRECT CHILD only, so a
    gate that spawns anything of its own (a selftest, a pytest session, a shell) leaves
    that subtree running: measured twice on this box, alive 6 m 39 s and 4 m 39 s after the
    audit that started them had exited, still holding their pipes, reparented to the
    daemon. A leaked gate is not cosmetic. It deposits load on the box whose load every
    wall in `registry/gates.json` was measured under, so the leak corrupts the very regime
    that sizes the next wall -- the class #226 exists to keep out of the manifest.

    WHY THIS CAN REACH THE SUBTREE: the child is started with `start_new_session=True`, so
    it is a session and process-group leader and every process it forks inherits that
    group. `os.getpgid` is read rather than assumed, because the guarantee is the child's,
    not ours: a platform that ignored the flag would leave the child in OUR group, and
    signalling that group would kill the audit itself. The guard below therefore only ever
    signals a group that is NOT this process's own.

    FAIL-OPEN, like `_orphan_guard`: a group that cannot be resolved or has already exited
    is REPORTED, never raised -- the kill is a load bound, and losing it must not turn a
    budget exhaustion into a crash.
    """
    try:
        pgid = os.getpgid(proc.pid)
    except OSError:
        return f"no process group resolved for pid {proc.pid} — nothing was reaped"
    try:
        own = os.getpgid(0)
    except OSError:  # pragma: no cover - defensive; getpgid(0) does not fail in practice
        own = None
    if own is not None and pgid == own:
        # The flag did not take: this group is the AUDIT's. Killing it would kill the run
        # that is reporting the kill, so the direct child is signalled instead and the
        # shortfall is stated rather than hidden.
        try:
            proc.kill()
        except OSError as exc:
            return f"pid {proc.pid} shares this process group and could not be killed ({exc})"
        return (
            f"pid {proc.pid} shares the audit's own process group, so only the DIRECT CHILD "
            f"was killed — its subtree may survive"
        )
    try:
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        return f"process group {pgid} had already exited — nothing was left to reap"
    except OSError as exc:
        return f"process group {pgid} could NOT be signalled ({exc}) — its subtree may survive"
    return f"process group {pgid} SIGKILLed, subtree included"

def run_gate(
    cmd: list[str],
    cwd: Path,
    budget_sec: float,
    budget_source_label: str = "source unknown",
) -> dict[str, Any]:
    """Run an individual verification gate under its DECLARED time budget.

    `budget_sec` is a PARAMETER, never a constant, and that is the point of #94: the
    cap is a declared multiple of a measured runtime read from `registry/gates.json`
    (ruling n=744), so this function cannot know it and must not invent one.

    A gate that exhausts its budget is UNKNOWN -- it neither passed nor failed, and
    reporting it as either would be a verdict nobody measured. It carries the
    `unknown` flag and a DISTINCT exit code, so a killed gate is never read as a
    failed one; its recorded duration is the MEASURED elapsed time, because a
    timeout is a fact about the gate and must be readable as one.

    ONE BOUNDED RETRY, and ONLY for a timeout (#93 ruling n=574 PART 4). A
    load-dependent timeout is transient by nature, so a single retry distinguishes a
    flake from a gate that is genuinely too slow; a SECOND timeout is UNKNOWN. The
    retry is bounded to exactly one and its occurrence is RECORDED (`attempts`,
    `retried`, `first_attempt_sec`), because an unrecorded retry becomes a way to hide
    a gate that is genuinely too slow. It does NOT reopen the never-re-send family:
    that family governs duplicated SIDE EFFECTS, and a gate is a READ -- re-running it
    changes no state, so the reason for the ban is absent. A genuine FAIL (a non-zero
    exit) is a VERDICT and is never retried; only a timeout, which is no verdict at
    all, is.
    """
    attempts = 0
    first_attempt_sec: float | None = None
    while True:
        attempts += 1
        t0 = datetime.datetime.now()
        proc: subprocess.Popen | None = None
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=cwd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                # THE GATE GETS ITS OWN SESSION (#629 condition 3), which is what lets a
                # timeout reap the SUBTREE rather than the direct child. A gate that forks
                # -- a selftest, a pytest session, a shell -- leaves its children running
                # when only the child is signalled: measured twice, alive 6 m 39 s and
                # 4 m 39 s after the audit that started them had exited. Those orphans
                # deposit load on the box every wall in the manifest was measured under, so
                # the leak corrupts the regime that sizes the next wall.
                start_new_session=True,
                # The orphan half of #145: a gate must not outlive the run that started
                # it. `preexec_fn` leaves `cmd` untouched, so the budget key still
                # describes the command that ran.
                preexec_fn=_orphan_guard(),
            )
            out, err = proc.communicate(timeout=budget_sec)
            t_el = (datetime.datetime.now() - t0).total_seconds()
            return {
                "cmd": " ".join(cmd),
                "exit_code": proc.returncode,
                "passed": proc.returncode == 0,
                # A gate that CHOOSES the kill code exits NORMALLY, so it never raises
                # `TimeoutExpired` and would otherwise be recorded `unknown: False` -- a
                # plain FAILURE. That is one run described two ways by two surfaces, and
                # shipping the gate-side split alone would MOVE the false red rather than
                # remove it (#552, ruling `n=4167`). The choice is read as UNKNOWN for the
                # same reason a kill is: no verdict was taken. The wall-clock below stays a
                # real measurement -- the gate ended on its own -- which is why
                # `duration_is_lower_bound` remains False here and only here.
                # A REFUSAL IS ALSO NO VERDICT (#608, ruling `n=4688` clause b). The
                # shipped-audit gate exits 3 when another run holds the repository's run
                # lock: it MEASURED nothing, and it chose that code deliberately rather
                # than crashing. Read as a plain non-zero it lands `passed=False,
                # unknown=False`, and the partition at `judge_gates` buckets it into
                # `failed` -- so every round carried a phantom FAIL for a gate that never
                # opened the tree, the false-red class one layer up from where #606 fixed
                # it. Exit 3 is in this predicate for the same reason the kill code is:
                # a code a gate CHOOSES still means no verdict was taken.
                #
                # The constant is declared below, in the lock section, and read HERE at
                # call time -- `run_gate` executes from `main()` after the module is
                # fully loaded, so the forward reference resolves. Binding (c) of the
                # same ruling is satisfied without a second change: `all_passed` reads the
                # RAW `passed` field, which stays False over a refusal, so the run can
                # never print PASSED for a tree a gate never measured.
                "unknown": proc.returncode in (TIMEOUT_EXIT_CODE, LOCK_HELD_EXIT_CODE),
                "duration_sec": round(t_el, 2),
                # A COMPLETED run's wall-clock is the measurement. Its presence on every
                # record is what makes its ABSENCE on a kill readable as "this number is not
                # a measurement" rather than as a missing field (#226).
                "duration_is_lower_bound": False,
                "attempts": attempts,
                "retried": attempts > 1,
                "stdout": (out or "").strip(),
                "stderr": (err or "").strip(),
            }
        except subprocess.TimeoutExpired:
            # REAP THE SUBTREE FIRST, then drain what it wrote. The order matters: a
            # surviving grandchild holds the pipe open, so a drain before the kill blocks
            # on the very process the kill exists to remove.
            reaped = (
                _kill_gate_tree(proc) if proc is not None
                else "no child was started"
            )
            try:
                out, err = proc.communicate(timeout=KILL_DRAIN_SEC)
            except subprocess.TimeoutExpired:  # pragma: no cover - a group member escaped
                out, err = "", ""
            t_el = (datetime.datetime.now() - t0).total_seconds()
            if attempts == 1:
                first_attempt_sec = round(t_el, 2)
                continue
            return {
                "cmd": " ".join(cmd),
                "exit_code": TIMEOUT_EXIT_CODE,
                "passed": False,
                "unknown": True,
                "duration_sec": round(t_el, 2),
                # A KILLED gate's wall-clock is a LOWER BOUND, never a measurement: the gate
                # ran AT LEAST this long and was stopped at the cap, so the number is the
                # budget talking. Stated in the record so no reader -- and no future tool
                # deriving a `measured_sec` from an audit payload -- can promote the cap to a
                # base and derive the next cap from itself (#226).
                "duration_is_lower_bound": True,
                "attempts": attempts,
                "retried": True,
                "first_attempt_sec": first_attempt_sec,
                "stdout": "",
                "stderr": (
                    f"budget exhausted: the gate was killed at {budget_sec:.2f}s "
                    f"({budget_source_label}) after running {t_el:.2f}s, and killed AGAIN "
                    f"on the one bounded retry (first attempt {first_attempt_sec}s) — "
                    f"UNKNOWN, no verdict taken. Reap: {reaped}"
                ),
            }
        except Exception as e:
            t_el = (datetime.datetime.now() - t0).total_seconds()
            return {
                "cmd": " ".join(cmd),
                "exit_code": 99,
                "passed": False,
                "unknown": False,
                "duration_sec": round(t_el, 2),
                "duration_is_lower_bound": False,
                "attempts": attempts,
                "retried": attempts > 1,
                "stdout": "",
                "stderr": str(e),
            }


def last_reported_line(text: str, limit: int = 200) -> str:
    """The last non-blank line of a gate's output, whitespace-collapsed and BOUNDED.

    The LAST line, because a failing gate states its reason at the end of what it
    prints -- pytest writes its failure list there, and a killed gate writes its
    reason there too. BOUNDED, because this lands on one line of the headline report
    whose job is to let the reader decide whether to RE-RUN, not to reproduce the log.

    One helper, two call sites (the stdout report and the markdown report), so the two
    surfaces cannot disagree about which line states the cause.
    """
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return ""
    return " ".join(lines[-1].split())[:limit]


GATE_CAUSE_LIMIT = 140
"""One bound for a failing gate's recorded cause, shared by every surface that prints it.

Raised from the 60 the markdown cell used, because a SCRIPT-shaped failure states a COUNT
and a SPECIMEN and 60 characters cannot hold both (issue #158). The bound is KEPT: this
lands on one line of a table whose job is to let the reader decide whether to RE-RUN, not
to reproduce the log.
"""

_COUNT_FIRST_RE = re.compile(r"\b\d+\s+(?:problem|violation)\(s\)", re.IGNORECASE)
"""The FALLBACK count shape, reached only when a gate declares no marker (#205).

Two nouns, and they are a GUESS AT ENGLISH rather than a property: this factory's own
`tools/hygiene.py` prints `found N issue(s)`, which this class does not match, so the count
leg silently did nothing and the recorded cause fell to the output's last line. Widening the
class was measured and REFUSED — it would have landed correctly only by COINCIDENCE, because
the advisory block prints first and its noun is `item(s)`, which no widened class matches.
A class whose first match can sit in an advisory block records a NON-CAUSE as the cause.

So the primary reading is the DECLARED marker (`field_predicate.declared_cause_count`) and
this is the fallback, kept unchanged so a tool that has not adopted the marker behaves
byte-identically to before.
"""

def reported_cause(text: str, limit: int = GATE_CAUSE_LIMIT) -> str:
    """A failing gate's cause: its COUNT, AND its last line.

    The kit ships TWO output shapes and they put the summary in DIFFERENT places. A
    PYTEST-shaped gate writes its failure list LAST and carries no count line, so the last
    line IS the reason. A SCRIPT-shaped gate prints `N problem(s) in <path>` FIRST and then
    N violations, so the last line is one ARBITRARY specimen and the total is lost --
    measured on tests/test_ledger_schema.py, where SIX problems were recorded as a single
    truncated tail violation (issue #158).

    PRECEDENCE, and it is the whole of #205's ruling: the tool's own DECLARED marker is read
    FIRST, and the noun heuristic is the FALLBACK. A declaration cannot be moved by phrasing;
    a noun list is a guess at English, and reading it first is what recorded an INFORMATIONAL
    line as the cause of a real failure. The fallback stays because the change must be purely
    additive -- a tool that has not adopted the marker reads exactly as it did before.

    So the count line is recorded FIRST when one exists, and the last line is appended as
    the specimen. Both share ONE bound, and the join keeps the HEAD, so the count cannot be
    crowded out by a specimen longer than the remaining budget.
    """
    lines = [" ".join(ln.split()) for ln in text.splitlines() if ln.strip()]
    if not lines:
        return ""
    last = lines[-1]
    counted = next((ln for ln in lines if declared_cause_count(ln) is not None), None)
    if counted is None:
        counted = next((ln for ln in lines if _COUNT_FIRST_RE.search(ln)), None)
    if counted is None or counted == last:
        return last[:limit]
    return f"{counted} \u2014 {last}"[:limit]

GATE_CAUSE_STREAM_EMPTY = -1
GATE_CAUSE_STREAM_PROSE = 0
GATE_CAUSE_STREAM_COUNT = 1
GATE_CAUSE_STREAM_DECLARED = 2

def gate_cause_stream_rank(text: str) -> int:
    """How STRONGLY one stream DECLARES its cause: empty < prose < count line < marker.

    The rank is a property of what the text CONTAINS, never of its length or its position,
    so it cannot be moved by an advisory block printed before the real summary (#533).
    """
    if not text or not text.strip():
        return GATE_CAUSE_STREAM_EMPTY
    rank = GATE_CAUSE_STREAM_PROSE
    for line in text.splitlines():
        if not line.strip():
            continue
        if declared_cause_count(line) is not None:
            return GATE_CAUSE_STREAM_DECLARED
        if _COUNT_FIRST_RE.search(line):
            rank = GATE_CAUSE_STREAM_COUNT
    return rank

def gate_cause_from_streams(stdout: str | None, stderr: str | None) -> str:
    """THE STREAM JOIN, ranked by what each stream declares (#533).

    #205 settled WHICH line inside one text is the cause: the tool's own declared marker
    first, the count-line heuristic next, the last line last. The join ACROSS the two
    streams then threw that precedence away: `reported_cause(stdout) or reported_cause(stderr)`
    returns a non-empty string for ANY non-empty text (its last line at minimum), so a
    non-empty stdout always won and stderr was never read. A gate that prints prose to
    stdout and declares its count on stderr therefore recorded an INFORMATIONAL line as the
    cause -- measured on `tools/hygiene.py --audit --require-committed`, which writes its
    supersession advisories to stdout and `oc-cause-count: 1` to stderr, so the note named a
    different evidence file and dropped the count.

    So the rank travels ACROSS the boundary, which is #205's rule applied one layer up: take
    the higher-ranked stream, fall back to the other when one is empty, and when NEITHER
    declares (both prose, or one empty) keep `stdout or stderr` so a tool that has not
    adopted the marker reads byte-identically to before.

    A tie keeps stdout, deliberately: equal rank means neither stream has a better claim, and
    preserving the historical winner is the additive half of the change -- with ONE exception,
    below.

    WHEN BOTH STREAMS DECLARE AND THE COUNTS DISAGREE, the note names BOTH (HQ ruling
    2026-10-21T12). Two streams carrying different totals is itself the finding: silently
    keeping stdout would report one gate's failure count as if it were the other's, and the
    disagreement -- the only thing that says the two halves of one gate disagree about what
    happened -- would be the single fact the note omitted. Both counts are named BEFORE the
    specimen text, so the bound can truncate a specimen but never a count.
    """
    out_text = stdout or ""
    err_text = stderr or ""
    out_rank = gate_cause_stream_rank(out_text)
    err_rank = gate_cause_stream_rank(err_text)
    if out_rank == GATE_CAUSE_STREAM_DECLARED and err_rank == GATE_CAUSE_STREAM_DECLARED:
        out_count = declared_cause_count(out_text)
        err_count = declared_cause_count(err_text)
        if out_count is not None and err_count is not None and out_count != err_count:
            return (
                f"counts DISAGREE -- stdout {out_count}, stderr {err_count}: "
                f"{reported_cause(out_text)} | {reported_cause(err_text)}"
            )[:GATE_CAUSE_LIMIT]
    if err_rank > out_rank:
        return reported_cause(err_text)
    return reported_cause(out_text) or reported_cause(err_text)

def attach_gate_causes(gate_results: list[dict]) -> None:
    """Set `note` on every gate that did not pass, from the ONE predicate above.

    Computed once and read by all three surfaces (the JSON payload, the markdown report
    and the stdout headline), so they cannot disagree about what the gate said. A PASSING
    gate carries no note; an UNKNOWN gate is not a pass and does carry one.
    """
    for g in gate_results:
        if g.get("passed"):
            g.pop("note", None)
            continue
        g["note"] = gate_cause_from_streams(g.get("stdout"), g.get("stderr"))

def attach_gate_staleness(gate_results: list[dict], stale) -> None:
    """Set `stale_basis` on every gate whose declared basis no longer describes it (#231).

    THE JOIN, at the report layer and nowhere else. The staleness sweep and the gate
    verdicts are computed in the same run but in different scopes, and they are printed
    eleven lines apart -- so a reader meeting a kill sees ONE word, UNKNOWN, for TWO
    different questions: "is the cap a valid load bound?" (#226) and "does the basis
    describe a DIFFERENT test?" (#231). Joining them here is what lets the verdict LINE
    say which question the kill is evidence for.

    It computes nothing. Both operands already exist, and it touches NO value -- the
    values are the process owner's, never the implementing lane's (n=574 PART 5). The
    staleness sweep REPORTS and never gates; so does this join, and for the same reason:
    a basis whose bytes moved can be LOOSER than reality, so acting on it automatically
    would tighten a cap that was containing its gate.
    """
    by_key = {s.key: s for s in (stale or ())}
    for g in gate_results:
        s = by_key.get(g.get("gate_key"))
        if s is None:
            g.pop("stale_basis", None)
            continue
        g["stale_basis"] = {"legs": list(s.legs), "detail": s.detail}

def format_stale_basis_mark(g: dict) -> str:
    """The staleness suffix for one gate's line, or "''" where its basis still describes it.

    Both legs are named (`[STALE:bytes]`, `[STALE:bytes+runner]`) and the evidence carries
    the two blobs, so the reader sees WHICH comparison moved rather than a bare warning.
    """
    s = g.get("stale_basis")
    if not s:
        return ""
    legs = "+".join(s.get("legs") or [])
    detail = (s.get("detail") or "").replace("|", "/")
    return f" [STALE:{legs}] {detail}" if detail else f" [STALE:{legs}]"

def stale_killed_gates(gate_results: list[dict]) -> list[dict]:
    """The KILLED/UNKNOWN gates whose declared basis is stale -- the join's own population."""
    return [g for g in gate_results if g.get("unknown") and g.get("stale_basis")]

def render_gate_line(g: dict) -> str:
    """One gate's verdict line: the cause and the basis staleness co-located (#231).

    THREE marks, not two (#94 consequence 3): a gate that exhausted its budget is UNKNOWN
    -- it neither passed nor failed, and printing FAIL would assert a verdict nobody
    measured. The headline's three-state form is #93's; here the state is at least never
    silently green.

    THE CAUSE, ON THE LINE (#93 ruling n=574 PART 1(c)). A cause visible only via `--json`
    is a cause the reader does not have, and the reader of this line is the lane that must
    decide whether to RE-RUN. stdout first -- a failing pytest gate writes its failure
    summary there -- then stderr, which is where a KILLED or crashed gate states its reason.

    THE BASIS JOIN, ON THE SAME LINE (#231). A kill under a stale basis and a kill under a
    sound one are the same UNKNOWN, so the staleness the sweep already computed is printed
    beside the verdict it bears on -- the line says which question the kill answers.
    """
    mark = "UNKNOWN" if g.get("unknown") else ("PASS" if g["passed"] else "FAIL")
    dur = f">={g['duration_sec']}" if g.get("duration_is_lower_bound") else f"{g['duration_sec']}"
    line = f"  [{mark}] {g['cmd']} ({dur}s of {g.get('budget_sec', 0.0):.2f}s)"
    if mark == "UNKNOWN":
        # THE CAP'S ORIGIN, BESIDE THE KILL (#629 condition 2). A reader meeting
        # `killed at its budget` cannot tell a DECLARED wall -- a measurement of this gate
        # -- from the fleet default, a cap nobody measured for it, and the two mean
        # opposite things about the gate. It is not inferable from `exit 124` either: that
        # code says the gate was STOPPED, never why at that number. So the label resolved
        # with the cap is printed here, on the line that carries the verdict.
        line += f" [cap: {g.get('budget_source_label') or 'source unknown'}]"
    if mark != "PASS":
        cause = g.get("note") or ""
        if cause:
            line += f" — {cause}"
    line += format_stale_basis_mark(g)
    if g.get("retried"):
        line += f" [retried once — {g.get('attempts', 2)} attempt(s)]"
    return line

@dataclass
class GateVerdict:
    """The THREE-state verdict over a gate run (#93 ruling n=574 PART 2).

    GREEN / DEGRADED / UNKNOWN, and `None` when the suite was SKIPPED -- a skipped
    suite reports no verdict at all, because `all([])` is True and leaving `healthy`
    to be computed over it would print a green over gates that never ran (#28).

    UNKNOWN is a state of its own and NEVER a pass. A gate that exhausted its budget
    did not run to a verdict, so counting it in the pass total would be the vacuous
    pass in a new coat -- and reporting it as a failure would assert a verdict nobody
    measured. It is therefore in NEITHER the pass total nor the failure list, and it is
    as LOUD as FAIL: `status` is UNKNOWN, `healthy` is False, and the caller prints it.
    The three populations are carried apart so a report can state all three counts
    instead of collapsing them into one.

    `healthy` keeps the bool/None shape its existing consumers expect
    (`tools/roadmap.py` reads it, and the telemetry outcome below derives from it):
    True ONLY for GREEN, False for DEGRADED and for UNKNOWN, None when skipped.
    """

    status: str | None
    healthy: bool | None
    all_known_pass: bool | None
    passed: list[dict[str, Any]]
    failed: list[dict[str, Any]]
    unknown: list[dict[str, Any]]

    @property
    def examined(self) -> int:
        """Gates that RAN TO A VERDICT -- the population the pass total is taken over."""
        return len(self.passed) + len(self.failed)

    @property
    def total(self) -> int:
        """Every gate the runner attempted, UNKNOWN included."""
        return self.examined + len(self.unknown)


def judge_gates(
    gate_results: list[dict[str, Any]], cadence_ok: bool = True, gates_ran: bool = True
) -> GateVerdict:
    """Reduce gate results to the three-state verdict, keeping the populations apart.

    PURE over its inputs and free of I/O, so a probe can drive it with synthetic
    results -- including a timed-out gate -- without running the suite it judges. The
    headline's state is therefore testable without the 45-gate wall around it.

    A FAIL is a MEASURED statement and outranks an UNKNOWN, which is the absence of
    one: when a gate genuinely failed, DEGRADED is the verdict, and the UNKNOWN gates
    are still counted and named on the headline beside it rather than swallowed.
    """
    if not gates_ran:
        return GateVerdict(None, None, None, [], [], [])
    unknown = [g for g in gate_results if g.get("unknown")]
    failed = [g for g in gate_results if not g.get("unknown") and not g["passed"]]
    passed = [g for g in gate_results if not g.get("unknown") and g["passed"]]
    # The pass total is taken over the gates that ran to a verdict. An UNKNOWN is in
    # neither column: not a pass (that is the vacuous green) and not a failure (that is
    # a verdict nobody measured). `all([])` is True, which is right -- no gate ran to a
    # verdict and no gate failed -- and the status is UNKNOWN, so it is not a green.
    all_known_pass = all(g["passed"] for g in passed + failed)
    if failed or not cadence_ok:
        status = "DEGRADED"
    elif unknown:
        status = "UNKNOWN"
    else:
        status = "GREEN"
    return GateVerdict(status, status == "GREEN", all_known_pass, passed, failed, unknown)


def render_tree_line(tree: dict[str, Any]) -> str:
    """The provenance line beside the verdict (#150 criterion 2).

    `DEGRADED` must never be readable without the tree it was read on: the measured
    instance was a verdict that named a peer's half-written file, which a reader took as
    a statement about HEAD. The count comes FIRST because it is the fact that decides
    whether the failure list describes the repository or a lane's mid-turn edit, and the
    paths follow so the reader can attribute without a second `git status`.
    """
    sha = tree.get("head_sha")
    sha_txt = sha[:9] if sha else "UNREADABLE"
    count = tree.get("modified_count", 0)
    if not sha:
        # NO COUNT HERE, and the omission is the point: git could not answer, so the
        # modification count is UNKNOWN rather than zero. Printing "0 modified tracked
        # path(s)" would assert the strongest provenance claim -- a clean tree -- on the
        # weakest evidence, which is the false clean this whole field exists to prevent.
        return ("  - Tree read: HEAD UNREADABLE, modification count UNKNOWN "
                "\u2014 the verdict names no revision, so it is not a claim about any")
    if count:
        return (f"  - Tree read: HEAD {sha_txt} with {count} modified tracked path(s) "
                f"\u2014 the verdict describes THIS tree, not necessarily HEAD: "
                + ", ".join(tree.get("modified_paths", [])))
    return (f"  - Tree read: HEAD {sha_txt}, 0 modified tracked path(s) "
            f"\u2014 the verdict describes HEAD")


# THE CAUSES OF AN ABSENT VERDICT ARE THREE, AND THEY ARE NOT THE SAME FACT (#608,
# ruling `n=4688`). The headline used to say every no-verdict gate had "exhausted its
# budget", which was a false account of the other two: the shipped-audit gate exited 3 in
# 1.70 s, eight rounds running, having never opened the tree -- and the line told the
# reader it had been measured and could not finish. The vocabulary is `gate_select.py`'s
# (`NO_VERDICT_CLASSES`, #608): ONE law at two layers -- that module classifies the
# RUNNER's text lines, this one classifies the RECORDS the runner wrote, and both name
# only the classes a run actually carries. `never_ran` is absent here on purpose: a gate
# whose own cgroup could not be created is a failure of `gate_select`'s scope launch, and
# `run_gate` has no such path, so a record in this population cannot carry it.
NO_VERDICT_CAUSE_PHRASES = (
    ("budget", "killed at its declared budget"),
    ("kill_code_chosen", "exited with the kill code by its own choice"),
    ("refused", "REFUSED before it opened the tree \u2014 another audit held the run lock"),
)


def no_verdict_cause(gate: dict[str, Any]) -> str:
    """WHY this gate returned no verdict, read from the record it wrote.

    The two fields are the whole discriminator and neither is inferred: `exit_code` says
    which way the gate ended, and `duration_is_lower_bound` says whether the wall-clock is
    a MEASUREMENT or the budget talking. A KILL sets the bound (`run_gate`'s timeout arm);
    a gate that CHOSE the kill code exited normally, so its clock is real and the bound is
    False (#552, ruling `n=4167`); a REFUSAL exits before any wall applies (#608 clause b).
    A record matching no class is returned as `unclassified` rather than dropped: the
    headline must never claim a cause it did not read, and must never hide a record it
    could not classify either.

    `LOCK_HELD_EXIT_CODE` is declared below, in the lock section, and read HERE at call
    time -- `render_status_line` runs from `main()` after the module is fully loaded, the
    same forward reference the `unknown` predicate at `run_gate` already documents.
    """
    code = gate.get("exit_code")
    if code == TIMEOUT_EXIT_CODE:
        return "budget" if gate.get("duration_is_lower_bound") else "kill_code_chosen"
    if code == LOCK_HELD_EXIT_CODE:
        return "refused"
    return "unclassified"


def no_verdict_cause_counts(gates: list[dict[str, Any]]) -> dict[str, int]:
    """Count each no-verdict CLASS present in `gates`, in a stable order."""
    counts = {name: 0 for name, _ in NO_VERDICT_CAUSE_PHRASES}
    counts["unclassified"] = 0
    for gate in gates:
        counts[no_verdict_cause(gate)] += 1
    return counts


def no_verdict_cause_phrase(gates: list[dict[str, Any]]) -> str:
    """The causes this run's no-verdict gates actually carry, and nothing else."""
    counts = no_verdict_cause_counts(gates)
    parts = [
        f"{counts[name]} {phrase}"
        for name, phrase in NO_VERDICT_CAUSE_PHRASES
        if counts[name]
    ]
    if counts["unclassified"]:
        parts.append(f"{counts['unclassified']} carries no declared class")
    return "; ".join(parts) if parts else "no cause was recorded"


def render_status_line(verdict: GateVerdict) -> str:
    """The headline. THREE states, and UNKNOWN is never rendered as a green (#93 PART 2).

    `HEALTHY` stays in the green line because this factory's law, docs and close-row
    prose all name that state by it, while `GREEN` is the canonical three-state term the
    ruling uses -- so the line carries BOTH and no reader has to know which vocabulary
    the other surface was written in.

    UNKNOWN is printed with the population that produced it (`N of M`), because a
    third state that renders without its count is indistinguishable from one that never
    fired -- the same population-visibility rule the default-budget print already obeys.
    """
    if verdict.status is None:
        return "Status: GATES SKIPPED (metrics only)"
    if verdict.status == "GREEN":
        return (
            f"Status: HEALTHY (GREEN) — all {verdict.examined} gate(s) that ran to a "
            f"verdict passed"
        )
    if verdict.status == "UNKNOWN":
        return (
            f"Status: UNKNOWN — {len(verdict.unknown)} of {verdict.total} gate(s) "
            f"returned NO verdict ({no_verdict_cause_phrase(verdict.unknown)}); they are "
            f"counted in no pass total, and this is NOT a green"
        )
    line = f"Status: DEGRADED (FAIL) — {len(verdict.failed)} gate(s) failed"
    if verdict.unknown:
        line += (
            f", and {len(verdict.unknown)} more returned NO verdict "
            f"({no_verdict_cause_phrase(verdict.unknown)})"
        )
    return line


# PR_SET_PDEATHSIG's opcode (linux/prctl.h). Named rather than inlined so the one
# call below reads as what it is.
PR_SET_PDEATHSIG = 1

# The whole-run in-flight guard's lock, and its refusal exit code (issue #145, ruling
# n=940 Q2). SCOPE (#597, ruling n=4608): the lock's identity is the REPOSITORY, never the
# CHECKOUT. It resolves into the git COMMON dir, which every linked worktree of one
# repository shares, because a lock anchored at the worktree root is a lock per checkout:
# this repository had 31 worktrees when the defect was measured and each carried its own
# `.audit.lock`, so three peer audit suites ran in one window (loadavg peaking 47.18) while
# the guard that exists to prevent exactly that prevented nothing.
def git_common_dir(repo_root: Path) -> Path | None:
    """The repository's COMMON git dir — ONE path from every linked worktree, else None.

    `--path-format=absolute` is load-bearing rather than tidy: without it the main checkout
    answers the RELATIVE string `.git` while a linked worktree answers an absolute path, so
    two callers resolving the same repository would still not agree on a file. The naive
    form is driven and shown to differ in `tests/test_patrol_host_state.py`'s
    `git_common_dir` probe; this one resolves, so both worktrees land on one path.

    None means git could not answer: no repository, no git binary, a scratch fixture. The
    caller decides the fallback — this function never guesses one, because a guessed anchor
    is a lock two callers can disagree about.
    """
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    common = Path(proc.stdout.strip())
    return common if common.is_dir() else None

def run_lock_path(repo_root: Path = REPO_ROOT) -> Path:
    """Where the whole-run lock lives: the git COMMON dir, else the worktree root.

    THE UNIT IS THE RUN, AND ITS BOUNDARY IS THE REPOSITORY (#597). `REPO_ROOT` is the
    WORKTREE this copy of the tool sits in, so a lock anchored there is a lock per checkout.
    A per-checkout lock does not weaken the guard, it DELETES it: every worktree acquires a
    different file and every run succeeds. So the anchor is the common dir, which is the
    first surface all the worktrees of a repository already share.

    THE FALLBACK IS THE WORKTREE ROOT, and it is not an error path. With no repository
    there is no other checkout to serialize against, so a per-checkout lock is the whole
    population rather than a hole in it — and unlike `tools/ledger.py`'s fail-open (whose
    anchor is the ledger's own directory because `<repo>/.git` is absent in exactly the
    case that reaches it) the tool's own root always exists here. Two anchors are therefore
    possible and the reader is told which one it got: `acquire_run_lock` names the resolved
    path in every message it prints.
    """
    common = git_common_dir(repo_root)
    return (common if common is not None else repo_root) / ".audit.lock"

AUDIT_LOCK = run_lock_path()
LOCK_HELD_EXIT_CODE = 3

# THE HOST-WIDE AUDIT CEILING (issue #600, owner ruling n=4645).
#
# WHAT IT BOUNDS: the aggregate RSS of audit TREES, across every repository and every
# factory on this host. The measured failure is a SUM, not a single run: three peer
# `audit.py` suites live in one window took loadavg to 47.18, and the ops daemon was
# OOM-killed at 2.51 GiB anon-rss -- INSIDE its own 3 GiB bound, because the HOST ran out
# and not the cgroup. Memory is charged to whichever daemon spawned a run, so no
# repository owns the budget and no per-repository lock can bound it.
#
# THE SHAPE IS THE OWNER'S, and shape (1) is REFUSED in terms: a shared lock at a host
# path bounds a COUNT of concurrent trees and says nothing about their SIZE, so a close
# citing a semaphore is refused. Raising `MemoryMax` is named REFUTED by the same ruling.
#
# THE VALUE IS A MEASURED PEAK WITH DECLARED HEADROOM, never a round number: see
# `AUDIT_SCOPE_MEMORY_MAX_BASIS`. A ceiling below the real peak would turn a measurement
# duty into a reliable OOM, which is the failure this exists to prevent.
AUDIT_SCOPE_MEMORY_MAX_MIB = 2560
AUDIT_SCOPE_MEMORY_MAX_BASIS = (
    "the tree's own measured peak, read from the kernel: one full `python3 tools/audit.py --json` "
    "run under `systemd-run --user --scope` (unit `audit-peak-283291.scope`), polled every 5 s from "
    "the unit's `MemoryPeak` for its whole life -- 418 samples, peak 1265.9 MiB -- at "
    "2026-11-07T13:36:37Z. The run exited 1 on a dirty tree, which does not affect the peak. Polled "
    "DURING the run, never read at the end: a transient scope's cgroup vanishes on exit, so an "
    "end-only read answers 0 and manufactures a basis out of nothing. Declared headroom is 2x that "
    "peak (2531.8 MiB), rounded up to the next 256 MiB. Re-measure whenever the gate suite's size "
    "changes materially; the basis is printed on every run that applies the ceiling."
)
AUDIT_SCOPE_MEMORY_SWAP_MAX = "0"
AUDIT_SCOPE_ENV_MARKER = "AUDIT_TREE_SCOPED"


def audit_scope_unavailable_reason() -> str:
    """Why this run cannot be scoped, or "" when it can be.

    THE ABSENCE IS STATED, NEVER SILENT (#271). A run that cannot apply the ceiling must
    say so on its own output, because "no ceiling was applied" and "the ceiling was applied
    and held" are the same silence otherwise -- and the second is what a reader assumes.
    """
    if shutil.which("systemd-run") is None:
        return "systemd-run is not on PATH"
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if not runtime:
        return "XDG_RUNTIME_DIR is unset, so there is no systemd user session to scope into"
    if not (Path(runtime) / "systemd" / "private").exists():
        return f"no systemd user session at {runtime}/systemd/private"
    return ""


def ensure_scoped(argv: list[str]) -> int | None:
    """Re-exec this run under a systemd scope carrying the host-wide ceiling (#600).

    Returns the run's exit code when the scope CARRIED it, or None when this process
    should go on and run the audit itself. The two returns are deliberately different
    types: `0` is a successful audit, and a caller that confused the two would report a
    completed run for a process that never started one.

    THE SCOPE WRAPS THE WHOLE TREE -- the lock, the metrics, and every gate -- because the
    load this bounds is the tree's, and a ceiling on the parent alone bounds nothing that
    a forked gate does.
    """
    if os.environ.get(AUDIT_SCOPE_ENV_MARKER) == "1":
        return None  # already inside the scope: this IS the tree
    if "--no-scope" in argv:
        print(
            "audit scope: NOT APPLIED (--no-scope) -- this run is UNBOUNDED and contributes "
            "its whole tree's RSS to the host. Diagnostic use only.",
            file=sys.stderr,
        )
        return None
    if "--no-gates" in argv:
        # The same principled exemption the run lock takes: `--no-gates` spawns no gate
        # processes, so it contributes none of the load the ceiling bounds. It is also
        # what keeps the suite green -- `tests/test_audit_rates.py` is a registered gate
        # that runs `audit.py --json --no-gates` and asserts rc==0.
        return None
    reason = audit_scope_unavailable_reason()
    if reason:
        print(
            f"audit scope: NOT APPLIED ({reason}) -- this run is UNBOUNDED. The host-wide "
            f"ceiling of {AUDIT_SCOPE_MEMORY_MAX_MIB} MiB was NOT enforced for this tree.",
            file=sys.stderr,
        )
        return None
    systemd_run = shutil.which("systemd-run")
    unit = f"audit-tree-{os.getpid()}-{int(time.time())}"
    ceiling = f"{AUDIT_SCOPE_MEMORY_MAX_MIB}M"
    cmd = [
        systemd_run,
        "--user",
        "--scope",
        f"--unit={unit}",
        "-p",
        f"MemoryMax={ceiling}",
        "-p",
        f"MemorySwapMax={AUDIT_SCOPE_MEMORY_SWAP_MAX}",
        "--",
        sys.executable,
        str(Path(__file__).resolve()),
        *argv,
    ]
    env = dict(os.environ)
    env[AUDIT_SCOPE_ENV_MARKER] = "1"
    print(
        f"audit scope: ceiling {ceiling} (MemorySwapMax={AUDIT_SCOPE_MEMORY_SWAP_MAX}), "
        f"unit {unit}. Basis: {AUDIT_SCOPE_MEMORY_MAX_BASIS}",
        file=sys.stderr,
    )
    completed = subprocess.run(cmd, env=env, cwd=str(REPO_ROOT))
    return completed.returncode


def _orphan_guard() -> Callable[[], None]:
    """Build the child-side `preexec_fn` that binds a child's life to THIS process.

    THE PROPERTY (issue #145, ruling n=940): no process in a run's tree outlives the
    run. The lock does NOT close this — a dead holder releases the lock, so the lock
    never sees an orphan, and the orphan is exactly the load the guard exists to bound:
    a gate left running after its audit was killed keeps burning the cgroup the next
    run is about to contend for.

    WHY `preexec_fn` AND NOT A WRAPPER: the gate's command line IS its budget key
    (`gate_key_for_cmd`), so prefixing a supervisor onto `cmd` would silently re-key
    every entry in the manifest. `preexec_fn` runs in the forked child before `exec`,
    so the command line the budget describes is the command line that runs.

    WHY IT IS SAFE HERE: `preexec_fn` is documented as unsafe in a threaded program,
    and this runner is single-threaded — the gate loop is sequential and nothing in
    this file starts a thread.

    FAIL-OPEN, deliberately: on a platform without `prctl` the call is skipped and the
    run proceeds unguarded. The property is a load bound, never a correctness
    condition, so losing it must not stop an audit from running.

    THE RACE, and why the `getppid` check is not decoration: `PR_SET_PDEATHSIG` arms
    only for deaths AFTER it is set, so a parent that died between `fork` and this
    call leaves a child that would never be signalled. Re-parenting is detectable
    precisely because the parent pid changes, so a child that finds a different
    `getppid` exits itself rather than outliving the run that spawned it.
    """
    parent_pid = os.getpid()

    def _bind() -> None:
        try:
            libc = ctypes.CDLL("libc.so.6", use_errno=True)
            libc.prctl(PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0)
        except Exception:
            return
        if os.getppid() != parent_pid:
            os._exit(0)

    return _bind

def acquire_run_lock(*, wait: bool = False, lock_path: Path | None = None) -> Any | None:
    """Take the whole-run lock, or refuse. Returns the held handle, or None on refusal.

    SCOPE (ruling n=940 Q1): the contended unit is the RUN, not the gate. The gate loop
    is sequential — `for cmd in gates_to_run` — so one run can never overlap itself, and
    a per-gate guard would bound nothing while adding a lock acquisition per gate.

    WHY REFUSE AND NOT WAIT (Q2): `flock` self-heals, so the safety argument for
    refusing is gone; the argument that remains is that WAITING IS WHAT CREATES THE
    ORPHAN — a lane's turn that blocks on the lock can die before it ever holds it, and
    the run it was waiting to start then belongs to nobody. So the default is a
    non-blocking refuse and `--wait` is the caller's opt-in.

    The handle is returned rather than kept in a global so the lock's lifetime is the
    caller's `with` block, and the refusal is a NAMED stderr line so a consumer can tell
    did-not-run from ran-and-failed. Nothing is written on the refusal path — no run
    row: `OUTCOME_DOMAIN` is a closed four-token set and a refused run did no work, so
    its row would either red a gate or let it grade the yield it never measured.
    """
    path = AUDIT_LOCK if lock_path is None else lock_path
    try:
        handle = open(path, "w")
    except OSError as exc:
        # An unopenable lock is a DEFECT, never a silent fallback to unguarded running:
        # falling through would make the guard's absence indistinguishable from a free
        # lock, which is the exempt-by-silence shape this factory forbids.
        print(
            f"audit in-flight guard: cannot open the run lock at {path} — {exc}",
            file=sys.stderr,
        )
        return None
    flags = fcntl.LOCK_EX if wait else (fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        fcntl.flock(handle, flags)
    except OSError:
        handle.close()
        print(
            f"audit in-flight guard: another audit run holds {path} — this run did NOT "
            f"start, no gate ran and no run row was written (re-run when it finishes, "
            f"or pass --wait to block on it)",
            file=sys.stderr,
        )
        return None
    return handle

def registered_gates(repo_root: Path) -> list[list[str]]:
    """The argv of every mechanical gate this audit runs, in declaration order.

    This is the ONE home for "which gates does the audit run, and how is each invoked".
    `execute_mechanical_gates` reads it and runs it; `tools/gate_select.py` reads it and
    runs the SUBSET a change selects. Both callers therefore share a single projection, and
    neither can disagree with the other about how a gate is invoked (#436).

    Before #436 the selector did not read this at all. It re-derived each argv by re-parsing
    the audit's SOURCE TEXT through `tests/gate_registry.registration_entries`, which keeps
    only the string LITERALS of an append call. An argument the audit COMPUTES is not a
    literal and survived the scan as nothing: `--namespace hygiene_namespace(repo_root)`
    came back as a bare `--namespace`, argparse exited 2 ("expected one argument"), and the
    selector reported a RED on a gate the audit itself runs green. A projection of the audit
    is not the audit -- the same class as #178/#415 -- and the remedy is to stop projecting.

    The list is built by APPENDING, in the order the gates must run, and each entry is
    guarded by the existence of the file it invokes, so a bootstrapped factory runs the
    subset it ships and a missing gate is absent rather than fatal. The interpreter is
    included here, exactly once, so no caller has to re-add it (#416).
    """
    gates_to_run: list[list[str]] = []

    # 1. Ledger verify
    if (repo_root / "tools/ledger.py").is_file():
        gates_to_run.append([sys.executable, "tools/ledger.py", "verify"])

    # 2. Ontology gate
    if (repo_root / "tests/test_ontology.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_ontology.py"])

    # 3. Rework gate
    if (repo_root / "tests/test_rework.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_rework.py"])

    # 4. Single-writer gate
    if (repo_root / "tests/test_single_writer.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_single_writer.py"])

    # 5. Ledger schema & domain invariant gate
    if (repo_root / "tests/test_ledger_schema.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_ledger_schema.py"])

    # 5b. The derived ledger index — P29's mechanism for the index's own rule
    # ("derived, disposable, never a source of truth"). It asserts that a rebuild agrees
    # with a plain scan, on a FIXTURE, so it depends on no live ledger.
    if (repo_root / "tests/test_ledger_index.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_ledger_index.py"])

    # 6. Template sync gate
    if (repo_root / "tests/test_template_sync.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_template_sync.py"])

    # 7. Workspace hygiene audit
    if (repo_root / "tools/hygiene.py").is_file():
        # The namespace is passed EXPLICITLY. The tool's own default follows its
        # RUN SITE, so an audit run from a worktree would grade a namespace
        # belonging to nobody and read clean (#174).
        #
        # STATED SKIP: the ENCLOSING repo's working tree. `hygiene_namespace` resolves the
        # MAIN worktree deliberately (#174), so run from the SHIPPED tree this leg judges the
        # repository that CONTAINS it — a population the ROOT audit already owns — and can go
        # RED for reasons entirely outside the shipped tree (a peer's in-flight file past the
        # grace window). The shipped tree is not a git repository of its own, so there is no
        # "the shipped tree's hygiene" for this leg to judge; #199 declares the leg rather
        # than reading that ambient verdict as a property of the kit.
        gates_to_run.append([
            sys.executable, "tools/hygiene.py", "--audit",
            "--namespace", hygiene_namespace(repo_root),
        ])

    # 8. Visual roadmap and process-to-product matrix audit
    if (repo_root / "tools/roadmap.py").is_file():
        gates_to_run.append([sys.executable, "tools/roadmap.py", "--audit"])

    # 9. Best practice law-to-gate coverage audit (P29)
    if (repo_root / "tests/test_law_coverage.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_law_coverage.py"])

    # 10. Session binding and UUID integrity audit
    if (repo_root / "tests/test_session_bindings.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_session_bindings.py"])
    # 11. Law structure audit: numbered sections contiguous in every law file
    if (repo_root / "tests/test_law_structure.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_law_structure.py"])

    # 11b. Law/owning-doc drift gate: a law line naming the `score-conversion` leg must
    #      also name the `conversion` row that leg reads, and no law line may assert the
    #      declaration on a score row (law defect reported by Triage 2026-10-21: the skill
    #      restated a join `docs/measurement-procedure.md` §5.4 point 5 had already
    #      refuted, and no gate compared the two artifacts). META-ONLY: a member carries
    #      SKILL.md.tmpl, which never shipped the sentence, so this file is not in
    #      TEMPLATE/tests and the registration skips on `is_file()`.
    if (repo_root / "tests/test_law_conversion_join.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_law_conversion_join.py"])

    # 11c. Law/mechanism SOURCE-SET join: every containment source the re-derivation tool
    #      declares must be named inside `docs/measurement-procedure.md` §5.2 (#576).
    #      The law enumerated three triggers while the tool applied four, and the pairing
    #      gate that would normally catch it (`tests/test_shipped_mechanism_law.py`) resolves
    #      its mechanism under TEMPLATE/, where this tool has no twin - so the live-only tool
    #      was outside every law join. The set is DERIVED from the tool's own declaration, so
    #      a fifth source reds without this gate being edited. META-ONLY: it reads the live
    #      tool and the live procedure, neither of which ships in TEMPLATE/tests.
    if (repo_root / "tests/test_law_mechanism_triggers.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_law_mechanism_triggers.py"])

    # 12. Documentation sync gate: a doc shipped in both trees must not drift
    if (repo_root / "tests/test_docs_sync.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_docs_sync.py"])

    # 12b. Law/mechanism same-commit gate: a law surface may not name a mechanism
    #      absent at the commit that writes it (#48). The hook refuses the commit;
    #      this gate is the detection half and the wiring assertion.
    if (repo_root / "tests/test_law_mechanism_same_commit.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_law_mechanism_same_commit.py"])

    # 13. Hygiene namespace gate: the scratch audit globs only owned prefixes
    if (repo_root / "tests/test_hygiene_namespace.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_hygiene_namespace.py"])
    # 14. Rate gate: the rework number is reported in two named forms and the change
    #     fail rate with its linkage coverage — each carrying its own denominator, and
    #     the numerator derived from the log rather than stated (issues #31 and #34).
    if (repo_root / "tests/test_audit_rates.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_audit_rates.py"])
    # 15. Score-gate verdict gate: a measurement run records its closing workspace-gate
    #     verdict and the HEAD sha it committed at (issue #32).
    if (repo_root / "tests/test_score_gate_recorded.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_score_gate_recorded.py"])
    # 16. HQ delegation gate: HQ implements nothing, and every law that declares lanes
    #     declares one for HQ to delegate to (owner order 2026-09-18 — retires the
    #     "HQ alone is a valid answer" doctrine).
    if (repo_root / "tests/test_hq_delegation.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_hq_delegation.py"])
    # 17. Template integrity gate: every file the template ships is accounted for by a
    #     pair, a class or a declared entry, and every add-on pack is registered
    #     (issues #33 and #35). Run under pytest so the in-flight-window probes
    #     travel with it (issue #38 — an uncommitted-yet file is not unshipped).
    if (repo_root / "tests/test_template_integrity.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_template_integrity.py"])
    # 18. Hygiene in-flight gate: the working-tree audit separates a lane's live
    #     work (advisory) from an abandoned path (violation), and the run-scoped
    #     invariant still blocks with no grace (issue #38; #28 stays fixed).
    if (repo_root / "tests/test_hygiene_inflight.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_hygiene_inflight.py"])
    # 19. Board-close gate: every close row records that the board issue was closed
    #     with it, so a subject cannot be complete-by-ledger while still open on the
    #     board (issue #44).
    if (repo_root / "tests/test_close_board_recorded.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_close_board_recorded.py"])

    # 20. Ledger clause gate: a commit carrying the ledger names the concern and cites no
    #     row numbers — forward-only, bounded by a marker commit, because a history-wide
    #     form would be permanently red (issue #47, clause 4).
    if (repo_root / "tests/test_ledger_commit_cites_no_rows.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_ledger_commit_cites_no_rows.py"])

    # 20b. Issue-receipt gate: a commit authored after an issue closed, whose subject cites
    #      that issue, must add a ledger row naming it — the citation is the claim, the row
    #      is the receipt. Forward-only from a declared marker, because a history-wide form
    #      would be permanently red and a permanently red gate is one lanes learn to ignore
    #      (#529).
    if (repo_root / "tests/test_commit_subject_issue_refs.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_commit_subject_issue_refs.py"])

    # 20c. Close-ruling gate: the ruling WRITE path refuses a close on an item whose latest
    #      board ruling comment no `ruling` row pairs — the omission that produced every
    #      entry in docs/ruling-board-exemptions.json. `tools/rule.py` is optional, so a lane
    #      that types `gh issue comment` diverges the board from the ledger silently and a
    #      patrol finds it hours later. The leg in patrol_host_state.py is the DETECTOR; this
    #      covers the WRITER, which is where the doctrine puts the remedy (#611).
    if (repo_root / "tests/test_close_ruling_paired.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_close_ruling_paired.py"])

    # 21. Commit pathspec law gate: the shared-tree rule is stated on the repo law and on
    #     every card that commits, and it names the invocation rather than only the flags
    #     it forbids — the shape the defect slipped past (issue #47, clause 1, P29).
    if (repo_root / "tests/test_commit_pathspec_law.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_commit_pathspec_law.py"])

    # 22. Criteria-count gate: every stated quality-criteria/family count on a scanned law
    #     or doc surface matches the live rubric, with a labelled historical reference
    #     excused — the number was stated in twelve places and checked in none, so it
    #     drifted silently (issue #43, P29).
    if (repo_root / "tests/test_criteria_count.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_criteria_count.py"])

    # 23. Synthesizer interface gate: the tool's usage block advertises exactly the
    #     flags argparse defines, and its rework parser is width-safe and reads the
    #     Defect column rather than the Source column beside it (issue #42).
    if (repo_root / "tests/test_synthesize_interface.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_synthesize_interface.py"])

    # 24. Roadmap-transition gate: the product declaration is factory data, not template
    #     law, so an un-onboarded factory is RED by design — and the gate asserts the
    #     correspondence (green iff declared artifacts exist), not a state. It was born
    #     permanently red because the product list shipped inside the paired tool and one
    #     entry was an artifact no other factory can have (issue #40, P29).
    if (repo_root / "tests/test_roadmap_transition.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_roadmap_transition.py"])

    # 25. Board-intake gate: a board issue and its ledger `intake` row are two records
    #     of one act, so the predicate reads both and reports each direction under its
    #     own soundness condition — forward over the open set, reverse only over the
    #     FULL board, with a pre-gate subject excused rather than backfilled. Nothing
    #     read the board against the ledger, so an owner-filed issue could sit open with
    #     no intake row while each surface stayed internally consistent (issue #56, P29).
    if (repo_root / "tests/test_board_intake_recorded.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_board_intake_recorded.py"])

    # 26. Gate-fixture closure gate: a fixture that runs a tool inside a throwaway tree
    #     must stage the tool's import CLOSURE, not the file alone. Copying the file alone
    #     encodes an unstated assumption of self-containment, so it holds silently until
    #     the tool gains a lawful intra-repo import — and then the gate reds on a correct
    #     change and the red misreads as the tool's fault. The predicate resolves
    #     module-level path constants, because the fourth site stages its tool as
    #     `copy2(REPO_ROOT / TOOL_REL, ...)` and a literal-only match reports it clean
    #     (issue #60, P35, P29).
    if (repo_root / "tests/test_gate_fixtures_closure.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_gate_fixtures_closure.py"])

    # 27. Ledger gate: the single-writer claim, tested rather than asserted — twenty
    #     concurrent appends keep the row numbers 1..N, the append-time guard refuses a
    #     reverted working file, and the refusal names the first divergent row. The law
    #     cites this file as the PROOF of the property, yet nothing registered it, so the
    #     probes ran nowhere while the audit printed HEALTHY over them. Its absence is
    #     itself probed from inside the file (issue #59, P29).
    if (repo_root / "tests/test_ledger.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_ledger.py"])


    # 28. Gate-registry gate: every file that declares itself a gate must be REGISTERED
    #     in this file, and declare itself CANONICALLY. A gate that never runs is
    #     indistinguishable from a gate that passes — that was #59, and the proof it is a
    #     CLASS and not one file is that tests/test_gate_fixtures_closure.py was born
    #     unregistered during #59's own fix window. A self-check closes the carrier only,
    #     so the scan extracts LOOSELY (any tests/test_*.py whose opening docstring line
    #     contains "gate") and asserts STRICTLY on top, so a departure from the canonical
    #     opener is loud rather than invisible (issue #59, P29).
    if (repo_root / "tests/test_gate_registration.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_gate_registration.py"])

    # 29. Close-row revision gate: a close row's receipts describe a TREE, so the row must
    #     name the revision it measured. Without it the receipt is not false, it is
    #     UNCHECKABLE — a reader cannot tell whether "27 gates, 0 FAIL" describes the tree
    #     that shipped or one that has since moved four commits. The value is validated as
    #     a FIELD (`head=<sha>`), never as prose: measured at landing, a loose hex-shaped
    #     pattern matches 30 of 54 close rows but only 4 carry the field, and a hex-shaped
    #     token is not even necessarily a revision — 2 of the 30 match only inside the
    #     append tool's own telemetry trailer (`tokens_out=`, rows n=349 and n=353) and 7
    #     more cite a 10-digit GitHub comment id that `git cat-file -t` does not resolve
    #     (n=10, 303, 341, 368, 370, 372, 374). Carries a boundary —
    #     pre-invariant rows are excused and reported by count, and nothing is backfilled
    #     (issue #63, P29).
    if (repo_root / "tests/test_close_row_revision.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_close_row_revision.py"])

    # 30. Score-artifact section gate: the day's score artifact carries every section step 7
    #     requires. The run's own output was the one surface no gate covered, so a
    #     restructure dropped the per-family criterion scorecards while every gate still
    #     read rc=0. Forward-only from 2026-09-20, with the landing day's artifact excused
    #     and never backfilled. The same gate is P7's upholding mechanism: the pacemaker
    #     thinness the run verifies is a required section of that artifact, because cron
    #     state lives in the harness database rather than in the tree, so a gate reading it
    #     would red in every bootstrapped factory (issue #69, P29).
    if (repo_root / "tests/test_score_artifact_sections.py").is_file():
        gates_to_run.append(
            [sys.executable, "-m", "pytest", "tests/test_score_artifact_sections.py"]
        )

    # 31. Duplicate-prose gate: a law file must not state the same prose claim twice.
    #     Two live instances were found in shipped law and no gate read prose structure
    #     at all — the structure gate reads heading numbers, and the profile and template
    #     copies are not paired because they differ by design — so the audit sat rc=0
    #     HEALTHY with the duplication in place. Two arms, because the class took two
    #     shapes and neither arm covers the other: consecutive identical lines are one
    #     block repeating inside itself, which the block arm cannot see, and a repeated
    #     paragraph block is invisible to a line-granular scan (issue #73, P29).
    if (repo_root / "tests/test_duplicate_prose.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_duplicate_prose.py"])

    # 32. Ledger no-shrink gate: a row present in the pushed lineage is never removed by a
    #     lawful path — a retired identity is restored by APPENDING a row naming it, never
    #     by deleting it from the file. Detection, not prevention: a writer that never
    #     calls tools/ledger.py takes no lock and leaves no reflog trace, and once its
    #     shrink is COMMITTED the append guard compares working against committed, goes
    #     self-consistent, and verify reads clean too. So the ARTIFACT is read instead of
    #     the code, and the predicate is a set difference over the #52 identity tuple
    #     (n, ts, event, actor, subject) — a keyword search finds nothing (issue #58,
    #     ruling n=354 clause 4, P11).
    if (repo_root / "tests/test_ledger_no_shrink.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_ledger_no_shrink.py"])

    # 33. Ledger subject-form gate: a subject that APPEARS to name an issue must BE one.
    #     Every subject-keyed predicate in the repo resolves an issue through `^#(\d+)$`,
    #     and `issue_reference()` returns None for anything else — so a near-miss is not
    #     reported as malformed: it is silently reclassified as a DESCRIPTIVE subject and
    #     leaves the population of every one of those predicates without ever being
    #     reported as wrong. Measured at landing over the live ledger: 2 bare-integer rows
    #     (n=516, n=529), both defects, zero false positives on that predicate, and 4
    #     `#`-prefixed clause labels as the false-positive guard the mechanism must leave
    #     alone. Pure and offline — no `gh`, no network, no board lookup, because the
    #     ledger's subject namespace is not bound to this factory's board (n=433 and n=436
    #     cite another repository's issue). Carries a DECLARED boundary read through
    #     tests/ledger_boundary.py: pre-invariant rows print as `excused:` and nothing is
    #     backfilled (issue #80, ruling n=538, P29).
    if (repo_root / "tests/test_subject_form.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_subject_form.py"])

    # 34. Factory-registry drift gate: the registry's declared half is valid, bound and
    #     covered, and its generated half is byte-reproducible. The registry is the fleet's
    #     self-description surface — a peer reads it to learn which topic reaches which
    #     factory — so it rots in two directions and each has its own failure mode: a
    #     fragment that stops validating, a lane whose declared thread_id no longer
    #     resolves to a live binding, a factory group the fleet knows that nobody enrolled,
    #     and a committed render that no longer equals a fresh one over its state-bearing
    #     bytes. The render comparison renders the fresh side at the COMMITTED artifact's
    #     own instant and substitutes that literal stamp for RESOLVED_SENTINEL on both
    #     sides, so a moved binding or a hand-edit fails while a fresh timestamp does not;
    #     the sentinel is declared in the renderer precisely so the two cannot disagree
    #     about it. `resolved_at` is gated separately on its own terms (present, parseable,
    #     not in the future, agreed by both artifacts) so the normalization can never
    #     smuggle an absent timestamp past the comparison. Checks 2, 3 and 5 read live
    #     state — session bindings and the DECLARED factory set — which is why the file was
    #     once classified in gate_registry.OPTIONAL_GATES: it hardcoded this box's six
    #     factories, so a bootstrapped factory would have RED-ed on coverage before it had
    #     enrolled anything. That is fixed, not deferred: the fleet is declared in
    #     `registry/fleet.json`, the probe pair is taken from the manifest in order, and the
    #     gate now runs REQUIRED in a bootstrapped factory against that factory's own fleet
    #     (P29 — the rule is upheld by a gate that can pass where it is copied).
    if (repo_root / "tests/test_registry.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_registry.py"])

    # 35. Patrol host-state gate: the board-intake predicate is fed LIVE host state, so its
    #     forward leg examines a real open set instead of zero. The predicate itself
    #     (tests/test_board_intake_recorded.py) is pure and offline by necessity — a repo
    #     gate cannot call `gh` — so its live test passes an EMPTY board, and a forward leg
    #     that examines 0 open issues reports the same green as one that passes.
    #     tools/patrol_host_state.py is part (b), the host-side runner the predicate's own
    #     docstring defers: it reads the board WHOLE (the reverse leg is sound only over the
    #     full board), feeds it to board_intake_problems(complete_board=True), and prints
    #     each leg's own coverage count so "clean" and "not examined" are never the same
    #     output. A board that could not be read exits 2 and emits NO verdict — a broken
    #     read rendering as a clean patrol is the one failure mode a patrol cannot survive.
    #     This gate is OFFLINE: every probe injects a synthetic board, so the audit itself
    #     never calls `gh` (issue #95, ruling n=580 PART 2).
    #      #602 split it into ONE GATE PER LEG so a single slow leg can no longer
    #      withhold a verdict from the whole fleet: the monolith measured 411.65 s
    #      organic, then 1489-2400 s under load, and its wall could never be
    #      re-derived. Each leg below carries its own measured budget.
    if (repo_root / "tests/patrol_fixtures.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_patrol_criterion.py"])
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_patrol_ruling.py"])
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_patrol_tree_instants.py"])
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_patrol_worktree.py"])
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_patrol_publish.py"])
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_patrol_workspace.py"])
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_patrol_round_receipts.py"])
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_patrol_cron_duty.py"])
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_patrol_render.py"])
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_patrol_census.py"])
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_claim_standing.py"])
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_patrol_board.py"])
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_patrol_preamble.py"])

    # 36. Rework relative-revision gate: an attribution names an ABSOLUTE sha, never a
    #     moving-HEAD-relative form. The receipt rule above (gate 29) governs RECEIPTS,
    #     which is a claim a lane writes down; this governs INVESTIGATION, which a probe
    #     that writes no receipt never reaches. `HEAD~1` means *the parent of whatever HEAD
    #     is when the probe runs*, so in a shared worktree where other lanes commit
    #     concurrently the revision it resolves is not the revision the author meant — and
    #     the verdict is wrong in the direction that EXONERATES the change under
    #     investigation. Measured at landing (2026-09-19, issue #86, ruling n=558): a
    #     stash-then-checkout probe ran a gate at `HEAD~1` and read a docs/ drift as
    #     PRE-EXISTING because a peer lane's commit landed between the stash and the
    #     checkout. The durable trace of an investigation is evidence/rework.md, so the
    #     predicate reads THAT log: the probe is transient, its record is not. It is a
    #     REVISION-CITATION predicate, never a bare tilde match — the live log carries 4
    #     tildes and 7 carets and only 6 sit in a citation, the rest being a
    #     home-directory path and four regex anchors, so a character match would red the
    #     audit on its first run while reporting nothing true. Exemptions are factory data
    #     in docs/rework-relative-revision-exemptions.json, and the gate prints its
    #     population on every run so a clean run and an unexamined one are never the same
    #     output (issue #86, ruling n=558, P29).
    if (repo_root / "tests/test_rework_relative_revision.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_rework_relative_revision.py"])

    # 37. Close-leg pre-flight gate: `append --event close` refuses a close whose subject
    #     has no preceding intake and claim, so the sequence defect is named at the WRITE
    #     PATH instead of being discovered in history after the board is already closed.
    #     ONE predicate, TWO call sites: `verify` asks it about every close row it reads,
    #     `append` asks it about the row it is about to write, with `index = len(rows)`,
    #     the line that row will occupy. Measured twice before it existed — `#50` at n=304
    #     and `#86` at n=589, the second time with the invalid row sitting uncommitted in
    #     the SHARED tree, where the next lane to stage the ledger would have carried it
    #     into history with no act of its own. The refusal carries NO exemption surface
    #     and needs none: a close appended now can never predate the gate. SKILL.md §State — every surface has one writer's guarantee
    #     is one append path, not tamper-proof, so the order leg and any row written
    #     AROUND the path stay `verify`'s — both are probed here (issue #98, ruling n=596,
    #     P29).
    if (repo_root / "tests/test_ledger_close_preflight.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_ledger_close_preflight.py"])

    # 65. The CLAIM half of the same pre-flight (#137 half 2). The sequence predicate ran on
    #     `close` rows only, so a `claim` whose subject had no `intake` ANYWHERE was invisible:
    #     `verify` read GREEN while the ledger was already defective, and the defect surfaced
    #     hours later when someone tried to close. Measured by the reporting factory at their
    #     ledger 257 rows: `verify` returned 0 problems while this leg named the claim, about
    #     nine minutes before the close that turned the gate red. The leg is asked of the claim
    #     itself at BOTH call sites, and its intake search is ANYWHERE in the subject's history
    #     rather than positional, because a late-reconstruction intake lands AFTER the original
    #     claim by design. Ported from the reporter's own diff; their one ordering test was
    #     adapted because this repo RETIRED that clause (two lanes, independent wake latencies).
    if (repo_root / "tests/test_ledger_claim_preflight.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_ledger_claim_preflight.py"])

    # 73. The REF-KIND half of the same pre-flight (#232). `parse_refs` validated a ref's FORM
    #     at the write path and its KIND only at `verify`, so a lane could invent a kind, the
    #     row was written, pushed, and only then refused — and a row is immutable once pushed,
    #     so the only remedy left is to DECLARE the kind after the fact. Same class as #187 one
    #     field over, which was itself #157's class one field over: the third instance in this
    #     tool. Measured harm: 1 instance, on a MEMBER factory (ai-antispam `n=118`, ref
    #     `issue:23` — append rc=0, then `verify` rc=1), cleared by declaring the kind in that
    #     member's own tree, which is the lawful route and was available all along. The harm
    #     rate is not the argument; the class is: an undeclared kind travels under a name no
    #     declaration admits, and a factory that never runs `verify` keeps the row. The check
    #     sits INSIDE `parse_refs` because that function already holds the predicate — it
    #     prints `known_ref_kinds()` on a malformed ref — so the two paths cannot disagree
    #     about what a factory declares, and it runs before the append lock is taken. It
    #     closes the UNDECLARED half only: whether a `row:` value RESOLVES stays the gate's
    #     existence leg, and `issue:` / `commit:` values stay opaque by design — the line #187
    #     drew. Paired and REQUIRED: the population is the ledger every factory has.
    if (repo_root / "tests/test_ledger_refs_preflight.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_ledger_refs_preflight.py"])

    # 74. A DECLARED EVENT'S POPULATION COVERS THE CLAIM POPULATION (#526, ruling n=3908).
    #     A DECLARED event carries no core matrix row, so its `by_event` entry is its ENTIRE
    #     population. The vacuity pin in `tests/test_ledger_schema.py` asks whether such an
    #     event authorizes ANYBODY; it cannot ask whether it authorizes EVERYBODY it should,
    #     and an event naming 8 of 14 lanes passes it while the six it omits are refused BY
    #     NAME at the append. Measured twice, both found by MEASUREMENT and never by a gate:
    #     `conversion` (#462) — `surveys`, the lane the ruling names as the declarer, could
    #     not write the row its own leg reads, and zero conversion rows existed twelve days
    #     after the event was created; `release` (#461) — 373 claim rows against 0 release
    #     rows in 3085, because no lane that could TAKE a claim could WITHDRAW one. The
    #     population is correct today BY HAND, which is a fact about the current file and not
    #     a property of the tree, so it decays the moment the next event is declared. The
    #     gate reads both surfaces through the SHARED reader — `load_refs_kinds` and
    #     `authorized_for_event`, never a second parse — and takes `claim` as the referent
    #     because it carries a core row and therefore cannot itself be narrow. An empty
    #     declaration SKIPS with its reason AND its population printed (#116), because the
    #     shipped example declares no events and a silent green would be indistinguishable
    #     from a clean one. It carries its own hermetic bite pair so it is not a vacuous
    #     green on a population that happens to be right. BOUND, stated so it is not
    #     reopened: a DETECTOR, not a prevention — nothing offline can require the vocabulary
    #     half and the authorization half to land in ONE unit (two files, two offices, #210's
    #     own recorded bound). Paired and REQUIRED: the population is the ledger every
    #     factory has.
    if (repo_root / "tests/test_declared_event_population.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_declared_event_population.py"])

    # 66. THE SHIPPED TREE'S OWN AUDIT (#199). Nothing in the root audit executed any of the
    #     gates `TEMPLATE/` ships, so a shipped gate that reds or crashes IN THE TREE IT SHIPS
    #     FROM was invisible until someone ran it by hand -- measured: five instances in one
    #     day, one of them the SAME gate crashing twice, the second crash 15 h after the first
    #     fix, because each was found by a lane reading a file rather than by a mechanism.
    #     This gate runs that audit and classifies every verdict into four classes, with a
    #     SILENT skip a defect exactly as a FAIL is. It asserts the shipped tree's OWN
    #     CONTRACT and never "green by the root standard": that tree is not a factory, so a
    #     gate reding on non-green would be a permanent red and would teach lanes to ignore
    #     red -- the class #83 closed. Repo-side only (it cannot live in the tree it runs).
    if (repo_root / "tests/test_shipped_audit_runs.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_shipped_audit_runs.py"])

    # 71. THE SHIPPED LAW STATES ITS MECHANISMS' PRECONDITIONS (#170). TEMPLATE/ ships the
    #     patrol's receipt legs, the shared field predicate and their tests, and its law
    #     stated NONE of their preconditions: measured 2026-09-28, TEMPLATE/SKILL.md.tmpl
    #     carried 0 occurrences of `receipt_subject`, `duty=completed`, `retired_logs` and
    #     `named after ITS OWN JOB`, against 1/1/1/2 in the live law. A factory bootstrapped
    #     from the template therefore inherited both legs with none of the rules that make
    #     them work -- section 11's own clause: a mechanism whose precondition is undocumented
    #     is a permanent silent exclusion. No gate could see it: the two law files are
    #     deliberately NOT byte-paired (independent documents, different section numbering),
    #     so test_template_sync reports clean over them BY CONSTRUCTION, and
    #     test_law_structure asserts section-numbering contiguity only. This gate asserts
    #     BOTH ends of each declared clause: the TOKEN is present in the shipped mechanism's
    #     own source (so a declaration cannot go stale when the mechanism changes) and the
    #     CLAUSE PHRASE is present in the shipped law (so a mechanism cannot ship with its
    #     precondition unstated). Repo-side only, and OPTIONAL rather than REQUIRED: it
    #     judges the tree the deliver HANDS OUT, so it reads TEMPLATE/ and would red in a
    #     bootstrapped factory that has none.
    if (repo_root / "tests/test_shipped_mechanism_law.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_shipped_mechanism_law.py"])

    # 72. NO SHIPPED TOOL REFERENCES A NAME IT NEVER BINDS (#235). On 2026-09-29 the cron's
    #     own invocation, `python3 tools/audit.py --report`, died with `NameError: name
    #     'budgets' is not defined` -- three references in `main()`, which binds
    #     `gate_budgets`. Nothing saw it: the shipped-audit gate drives `--json`, which
    #     returns BEFORE the text render, and the crash sits ABOVE both the dated artifact
    #     write and the `internal-self-audit` run row, so the run died before recording
    #     anything. The class -- an undefined name reachable on a flag no gate exercises --
    #     had no observer at all. The check is `symtable`-based rather than lexical, so a
    #     name in a comment or a string is never a hit by construction, and it is stdlib-only
    #     because the kit ships no dependency list. Paired, and REQUIRED: the population is
    #     `tools/`, which every factory has, so it is clean where the kit lands.
    if (repo_root / "tests/test_audit_undefined_names.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_audit_undefined_names.py"])

    # 38. Telemetry-reader registry gate: a telemetry field read out of a row's `detail`
    #     must go through the shared predicate in `tools/field_predicate.py`, because a
    #     free-prose `detail` QUOTES trailers as evidence and a private scan takes a
    #     quotation for a measurement — `n=586` over-reported cost 16x by aggregating
    #     `n=303`'s quoted trailer. Four call sites were repaired one at a time before the
    #     CLASS was seen (#88, n=405 clause 5), and the class moves to the next module
    #     after each repair, so the mechanism is a registry rather than a fifth repair.
    #     The predicate is AST-shaped, never a substring scan: `telemetry.py` CONSTRUCTS
    #     the tokens (a declared writer, allow-listed and printed every run) and
    #     `patrol_host_state.py` carries the word `turns` inside "re-turns" — a blunt scan
    #     reported both and would have needed a permanent exemption for a non-defect.
    #     Measured: 14 modules in the live tree, 0 private readers (issue #99, ruling
    #     n=599, P29).
    if (repo_root / "tests/test_telemetry_reader_registry.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_telemetry_reader_registry.py"])

    # 39. Commit-pair hook gate: the refusal point for a one-sided byte pair (#92, ruled
    #     at n=630). `tests/test_template_sync.py` has always caught the class, but only
    #     AFTER the commit lands — it recurred (#80, then c3b60d5) with a red on `main`
    #     until the next audit. `tools/hooks/pre-commit` refuses it at the only moment it
    #     is refusable, and it reads the INDEX rather than the working tree: a hook that
    #     read the working tree would PASS a commit that staged one side and fixed the
    #     other side on disk without staging it, i.e. a green light on the exact defect
    #     it exists to catch, which is worse than no hook at all.
    #     This gate is the offline half, because an uninstalled hook is SILENT and so
    #     absence must be RED rather than an advisory. Its installation predicate is
    #     SHARED with gate 20's hook through `tests/hook_installation.py` — one
    #     predicate, two call sites, since two implementations of one predicate drift.
    #     The hook's pair table IS `PAIRS` in `tests/test_template_sync.py`, loaded
    #     rather than copied and asserted BEHAVIOURALLY, because a lookalike table under
    #     the same name would satisfy a textual probe (P29).
    if (repo_root / "tests/test_commit_pair_hook.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_commit_pair_hook.py"])

    # 40. Registry-render gate: the renderer's own rules — dedupe, freshness and render
    #     determinism — asserted over SYNTHETIC contexts, so the suite is hermetic and
    #     offline. It was written as `#102`'s prevention and `evidence/rework.md` names it
    #     in that entry's Prevented-by cell, yet NO RUNNER RAN IT until issue #107 (ruling
    #     n=639): its only executions in this factory's history were manual, inside the
    #     closing-turn prose of two close rows. A gate that never runs is
    #     indistinguishable from a gate that passes, and because the file is byte-paired
    #     into TEMPLATE the false prevention shipped to every factory.
    #     THE FORM IS PYTEST, AND THAT IS NOT A STYLE CHOICE. The file defines `def test_*`
    #     at module level and has NO `__main__` block, so `python3 tests/test_registry_render.py`
    #     binds 29 test functions and EXECUTES NONE — it exits 0 with empty output. The
    #     script form would therefore register a gate that prints PASS while running
    #     nothing, which is the exact class this registration exists to close. Measured
    #     both ways at landing: script form rc=0 with no output, pytest form 29 passed.
    #     `tests/gate_registry.py` direction 4 now asserts this pairing mechanically, so
    #     the form cannot silently regress.
    if (repo_root / "tests/test_registry_render.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_registry_render.py"])

    # 41. Rework declared-to-landed gate: a close row's canonical trailer declares the
    #     rework entry it PRODUCED, and a declaration naming an entry that never landed is
    #     a claim nothing checked — the row then reads as evidence of a lesson recorded
    #     while the log carries no such entry. BOTH sides go through the shared predicates,
    #     never a private parse: the declaration through `tools/field_predicate.py`
    #     (`trailer_tokens` over the canonical run, then `keyed_value(token, "rework")` per
    #     token — `rework` is not a TELEMETRY_KEY, and `keyed_value` takes ONE token, so the
    #     list is iterated), the landed entries through `tests/rework_table.py`
    #     (`column_cells(text, "Entries", "Subject")` — read by NAME, because a positional
    #     read is silently wrong the moment a column moves, which is the live defect
    #     `tools/audit.py::parse_rework` still carries).
    #     THE BOUND, stated so the gate is not oversold: the property is EXISTENCE of the
    #     named entry, never TRUTH of the production claim. n=633 declares `rework=#102` and
    #     that token is FALSE — the close RESOLVED entry #102 and produced none, retired by
    #     name at n=642 — but #102 EXISTS, so the gate passes n=633 CORRECTLY on its own
    #     narrow property. No retirement surface is owed and none is built: `rework=#N` is
    #     not a sha, so it never enters `docs/ledger-retirements.json`'s population of
    #     shape-valid `head=` tokens, and an entry for it would match nothing (n=642).
    #     LOUD-FAIL-ON-ZERO, and this gate is that kind: its population is the WHOLE
    #     history, so an empty read means the parse broke, never that the factory is young.
    #     The forward-only sibling (#112) is the opposite case and must not copy this guard.
    #     No exemption surface: a declaration written now can never predate the gate, and
    #     history was measured clean at landing — 7 declarations in scope, all resolved
    #     (issue #110, ruling n=642, P29).
    if (repo_root / "tests/test_rework_declared_landed.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_rework_declared_landed.py"])

    # 42. Reconstructed-claim gate: a `claim` row stamped AFTER the work it accepts must
    #     DECLARE itself (the token `claim=reconstructed`) and name the BASIS it rests on
    #     under the canonical marker `BASIS:`. That is the whole predicate, and it is
    #     deliberately narrow: it is the author-controlled half, which is the only half a
    #     gate may judge.
    #     WHAT IT REPLACED, AND WHY (#115, ruling n=687): it used to require the row to
    #     declare the interval between its own `ts` and its close row's `ts` as the token
    #     `claim_gap`, and it compared that declaration against a recomputation. That
    #     requirement is WITHDRAWN for the reason the law already carried one paragraph
    #     down — a gate must test a property its author controls. The author controls the
    #     ACT of declaring, never the interval: the claim's `ts` is one of the five
    #     `ROW_IDENTITY` fields, while the close row's `ts` is assigned by
    #     `tools/ledger.py` under the append lock after `extract_task_telemetry` has run
    #     (~17-19s measured on this host), so the declared value was never the author's to
    #     compute. A gate over it would have compared the tool's own arithmetic against the
    #     rows that arithmetic was computed from — a check that cannot fail. Two
    #     alternatives were ruled out with it: having the TOOL write the token on the close
    #     row (same cannot-fail shape), and an atomic claim+close append (structurally zero
    #     interval, at the cost of a second append path).
    #     THE INTERVAL MOVES FROM DECLARED TO RECOMPUTED-AND-PRINTED. This gate recomputes
    #     it from the two rows' own `ts` values — tool-sourced on BOTH sides, no typed
    #     expectation — and PRINTS it beside each row it examines. It is REPORTED, never
    #     judged. `tools/ledger.py verify` prints it too, because the amended law asserts
    #     that it is printed and a law with no mechanism reading it is the dead-text class
    #     P29 forbids. The close row is resolved by SUBJECT with the row number as the
    #     tie-break — never by adjacency, because a claim's neighbour is a property of the
    #     file's order rather than of the work unit — and a work unit with no close row yet
    #     prints `no close row yet` rather than failing, because a lane reconstructing its
    #     claim mid-work has not closed yet and the gate must not fail a state the work has
    #     not reached.
    #     THE POPULATION IS DOUBLY SCOPED: `event == "claim"` AND the row declares
    #     `claim=reconstructed`. Both halves are load-bearing — the lexical scan finds rows
    #     that merely QUOTE the token (a ruling that states the token it defines, a run that
    #     quotes it, a close that quotes the claim it closes) and the event scope is what
    #     keeps them out (`n=602`). The BASIS marker is read over the WHOLE detail rather
    #     than positionally, and the head/trailer question cannot arise for it:
    #     `trailer_tokens` collects only tokens carrying `=`, so a colon-bearing marker can
    #     never be part of the canonical run. Two scoping questions, two predicates.
    #     THE MARKER IS MANDATED FORWARD ONLY. Measured before the gate was written: `n=647`
    #     is an honest reconstruction that names its basis in prose WITHOUT the marker, while
    #     five of the six historical reconstructions carry it — so a retroactive marker gate
    #     would have fired on an honest row, the defect class rework entry 157 records.
    #     ⚠️ FORWARD-ONLY — AND THIS GATE MUST NOT COPY BLOCK 41'S LOUD-FAIL-ON-ZERO GUARD,
    #     which is the contrast block 41 already names in its own comment. Its live
    #     population is legitimately EMPTY until the next reconstruction, so an empty read is
    #     the EXPECTED state rather than a broken parse; it takes the PROPORTIONAL guard
    #     instead (`tests/ledger_boundary.py::population_skip_reason`), which SKIPS with a
    #     stated reason and never passes silently. The boundary is a DECLARED FACTORY
    #     PARAMETER (`docs/ledger-invariants.json`, key `reconstructed_claim_declared`): all
    #     six historical reconstructions are OUTSIDE the population and print as `excused:`
    #     on every run, because NOTHING IS BACKFILLED. Its population is printed on every
    #     run, so a clean run and a run that examined nothing are never the same output
    #     (issue #112 ruling n=657, amended under issue #115 ruling n=687, P29).
    if (repo_root / "tests/test_reconstructed_claim_declared.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_reconstructed_claim_declared.py"])

    # 43. The skill-version contract (issue #71, ruling n=455 clause 3, P29). A commit that
    #     moves a LAW FILE's body must move the skill's `version:` line in the SAME commit,
    #     because the donor factory's version-drift check reads that line and a version-keyed
    #     staleness check reading
    #     a field that does not move reports "no drift" for a law that changed. Measured at
    #     n=455: of the 36 commits touching the law file, 32 changed the law body without
    #     moving the version — the decoupling is the norm, not an edge case.
    #
    #     Its population is COMMITS, not rows, so it reads a git history rather than the
    #     ledger, and it DISCOVERS the law file (`git ls-files` matched against the skill
    #     globs) instead of hardcoding the slug — that discovery leg is what lets it ship in
    #     the template and judge a bootstrapped factory's own skill.
    #
    #     Forward-only by construction: the boundary is a DECLARED FACTORY PARAMETER
    #     (`docs/ledger-invariants.json`, key `skill_version_contract`), commits before it are
    #     OUTSIDE the population, and NOTHING IS BACKFILLED — a commit cannot be repaired
    #     after the fact, so grandfathering is the only honest option and it is stated rather
    #     than implied. An absent key SKIPS with a stated reason; a key that is present but
    #     unreadable FAILS, because an unreadable declaration is not an absent one.
    #
    #     The loud-fail-on-zero form would be the WRONG guard here: this gate's population is
    #     legitimately EMPTY until the next law commit, so an empty window is a STATED SKIP
    #     and never a silent pass. The gate PRINTS the population it examined on every run —
    #     the boundary, the law files it discovered, and the commit count — so a clean run and
    #     a run that examined nothing are never the same output. Its non-vacuity is shown by a
    #     PROBE instead: the test file builds synthetic git histories (the repo's first) and
    #     proves the gate BITES on a body-only change and passes when the version moves.
    if (repo_root / "tests/test_skill_version_contract.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_skill_version_contract.py"])

    # 44. Cron-thinness gate (issue #54, P7 + P28). A pacemaker cron exists to WAKE the
    #     session that owns a periodic process; the substantive work runs there, under the
    #     current law. P7 and P28 both state that, and until #54 neither had a mechanism:
    #     P7 was mapped to `tools/hygiene.py`, which declares its own scope as P20 and
    #     never reads a cron row, and P28's mapped targets carried no cron reference
    #     either. `tests/test_law_coverage.py` asserts only that a mapped target EXISTS,
    #     so a file that exists and implements nothing passed both — the hole #50 lived
    #     in, where a live and unbounded P7 violation was found by a lane reading a cron
    #     row by hand because no gate could see it.
    #
    #     The predicate is PURE over a LIST of cron rows, and it must stay so: the rows
    #     live in the harness `cron_jobs` table while the mechanical suite runs offline
    #     against a tree, so a gate that read that table would RED in every bootstrapped
    #     factory that has no such table (the failure #68 measured). It reads BOTH
    #     `deliver_to` and the prompt, because the meta-factory's own correctly-thin
    #     pacemaker carries its wake IN THE PROMPT with `deliver_to` NULL — a
    #     `deliver_to`-only predicate flags a healthy factory — and "thin" is not a byte
    #     count either: a 1326-byte prompt running one notify command is thin, while a
    #     shorter prompt carrying a work order is not. A row it cannot classify is
    #     EXCUSED and PRINTED, never silently clean.
    #
    #     Its population is the CALLER's, and the host-side runner that feeds it live
    #     rows is WIRED (#121, ruling n=739): tools/patrol_host_state.py reads every
    #     OpenCrabs home in place through a mode=ro URI and hands its own factory's
    #     rows to pacemaker_problems. This gate's own evidence nevertheless remains
    #     its synthetic probes, because the predicate is PURE over a list and cannot
    #     read live state — not because no caller exists. Those probes pin all three
    #     live shapes and both directions of the byte-count trap.
    if (repo_root / "tests/test_cron_thinness.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_cron_thinness.py"])

    # 45. Close-telemetry provenance gate (issue #130). A close row's five measurement
    #     keys (`cost_usd`, `tokens_in`, `tokens_out`, `turns`, `duration`) have TWO
    #     possible writers: `tools/ledger.py`'s close guard fills them from a window it
    #     MEASURED, and the author may have declared them by hand. Nothing structural
    #     distinguishes the two -- HQ measured all three candidate predicates (POSITION,
    #     COMPLETENESS, VALUE EQUALITY) and each FAILED -- so the row must CARRY its
    #     provenance: exactly one `telemetry=` token in its canonical trailer, one of
    #     `measured` / `typed` / `unavailable`. The guard states it on all three of its
    #     branches, so the predicate is the WRITER'S OWN GUARANTEE and needs no key list.
    #
    #     The population is EVERY post-boundary close row, not only those declaring a
    #     measurement: the narrower predicate is strictly WEAKER, because a row whose
    #     guard never ran at all declares no measurement to hang provenance on. The gate
    #     PRINTS the population it examined (P29) and reports a stated SKIP -- never a
    #     silent pass -- when that population is empty or the boundary is undeclared.
    #
    #     The boundary is a DECLARED FACTORY PARAMETER read from
    #     `docs/ledger-invariants.json`, never a date hardcoded here: this gate file is
    #     paired byte-identically into `TEMPLATE/tests/`, and a baked-in date would RED
    #     in the tree it ships to (#76's class, P35). It is FORWARD-ONLY: the rows
    #     written before the guard landed -- including #130's own hand-typed class,
    #     `n=368`/`n=372`/`n=374` -- print as `excused:` on every run and are never
    #     backfilled, because a value reconstructed after the fact is a falsified record
    #     rather than a repair.
    if (repo_root / "tests/test_close_telemetry_provenance.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_close_telemetry_provenance.py"])

    # 46. Insights-gate verdict gate (issue #46). Process 3 declares TWO artifacts as its
    #     output contract -- `evidence/scores/<date>.md` AND `evidence/insights.jsonl` --
    #     and the score file got its closing invariant under #32 while the insights half
    #     got none. So on 2026-09-18 the synthesis run appended insight #22, wrote its own
    #     `run` row carrying `audit=DEGRADED-hygiene-modified-tracked-files`, reported
    #     anyway, and ended with the artifact uncommitted for over two hours: it RECORDED
    #     the dirty tree instead of clearing it. This gate is #32's rule one artifact over,
    #     and it reads the same two tokens rather than minting a vocabulary of its own --
    #     `workspace_gate=rc=0`, the closing workspace verdict, and `head=<sha>`, the HEAD
    #     the run committed at. Tokens are read through the SHARED
    #     `tools/field_predicate.py::keyed_value`, never a substring test, because a row
    #     that merely NAMES a field is not a row that declares it.
    #
    #     The population is an ACT scoped TWICE -- `event == "run"` AND
    #     `subject == "weekly-insight-synthesis-pacemaker"` -- because the ledger carries
    #     other `run` rows under other subjects, and a predicate on `event` alone would
    #     govern them. The subject is a LANE-LOCAL string, not a schema name, so a factory
    #     that names its pacemaker differently edits that one constant in its own copy.
    #     The gate PRINTS the population it examined (P29) and reports a stated SKIP --
    #     never a silent pass -- when that population is empty or the boundary is
    #     undeclared.
    #
    #     The boundary is a DECLARED FACTORY PARAMETER read from
    #     `docs/ledger-invariants.json`, never a date hardcoded here, so no factory's
    #     history is baked into the file (#76's class, P35). It is FORWARD-ONLY: rows
    #     written before the boundary -- including the run row that motivated it -- print
    #     as `excused:` on every run and are never backfilled, because a verdict written
    #     today for a run that predates the rule would be a falsified record rather than a
    #     repair.
    #
    #     FACTORY-LOCAL, and no longer a kit member (owner order 2026-09-28: "this insights
    #     tool should not be a part of the kit -- it's the meta factory's subject matter
    #     only"). It was byte-paired into TEMPLATE/tests/ and REQUIRED; both are withdrawn.
    #     A bootstrapped factory has no insights register to govern, so it inherited a
    #     boundary parameter with no artifact to apply -- which the template's own doctrine
    #     already stated (`TEMPLATE/docs/addons/domain/stories.md` classes the insights tool
    #     and store as "the factory creates it"). The gate stays registered HERE, behind the
    #     same presence guard every factory-local gate uses: absent file, no gate, clean run.
    if (repo_root / "tests/test_insights_gate_recorded.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_insights_gate_recorded.py"])

    # 47. Binding-mechanism-existence gate (issue #74, ruling n=485). SKILL.md §State — every surface has one writer gives the
    #     durable ledger exactly one writer, `tools/ledger.py append`, and a law clause now
    #     states that an ad-hoc probe, scratch script or throwaway harness must never append to
    #     live state. The REQUIREMENT is product-neutral and lives in the core law; the
    #     product-specific MECHANIC — which variables redirect which append path, and the
    #     incantation that uses them — lives in `docs/methodology/04-harness-binding.md` §10.
    #     A binding that names a redirect the tool no longer reads is a law naming a mechanism
    #     that does not exist, and nothing checked that: the defect was found by a lane that had
    #     been told the seam existed and watched it not work (#48's class), so this gate reads
    #     the variable names OUT OF THE BINDING DOCUMENT and probes the tool for each one.
    #
    #     The predicate is BEHAVIOUR, never a string match, and the population is derived from
    #     the document rather than from a second list kept beside it — a list would be free to
    #     drift from the doc the law points readers at. Each named variable is pinned at a
    #     throwaway path, an append is run, and the gate asserts the row landed THERE and that
    #     the tool's own default path was NOT created; `OC_ACTORS_PATH` is probed in both
    #     directions (a declared lane ACCEPTED, an absent file REFUSED), because acceptance
    #     alone would not distinguish the override from the repo's live vocabulary still being
    #     read. The third probe asserts the gate's own hermeticity: no marker row reached the
    #     live ledger. A ledger that moved WITHOUT the marker is printed as consistent with a
    #     concurrent lawful append, never as a leak — a peer lane's honest write must not turn
    #     this gate RED.
    #
    #     Forward-only by construction: the gate reads the two artifacts as they stand, so there
    #     is no boundary to declare and nothing to grandfather. Its non-vacuity is shown by
    #     construction rather than by a probe over history — it asserts the binding named at
    #     least one variable, so a table it could not parse FAILS loudly instead of passing over
    #     an empty population (P29). It is byte-paired with a TEMPLATE copy, so the manifest
    #     grain is what keeps a factory from dropping the runner and keeping the file.
    if (repo_root / "tests/test_binding_mechanism_exists.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_binding_mechanism_exists.py"])

    # 48. Brain-metrics gate: the standing-reading instrument measures what it says.
    #     Registered because a gate that never runs is indistinguishable from a gate that
    #     passes (#59's class, P29): `docs/measurement-procedure.md` §5 declares the
    #     brain-metrics COMPANION readings as a standing obligation every factory owes, and
    #     this is the file that proves the mechanism behind them exists and behaves. Its run
    #     is FIXTURE-DRIVEN and offline by construction -- the live figures are properties of
    #     an INSTANT, never of a revision (leg A's files are in no repository, so a revision
    #     stamp pins nothing about them: measured 09-19 -> 09-21, leg A moved +82 lines and
    #     419 B inside a single turn's window), so this gate asserts the ARITHMETIC against
    #     fixtures and the instrument REPORTS freshness. A criterion pinned to a live figure
    #     would fail a correct instrument. (The number above is 48, not 47: the two entries
    #     preceding this one both read `# 47.` -- noted rather than renumbered, because
    #     renumbering a peer's entry inside a commit about this gate would bury the fix.)
    if (repo_root / "tests/test_brain_metrics.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_brain_metrics.py"])

    # 49. In-flight guard gate: two audit runs contending for one cgroup is real load —
    #     17 cron jobs fired inside a 19-second window on 2026-09-22 after the scheduler
    #     starvation filed as opencrabs#504, and the pile included audits from MORE THAN
    #     ONE repository. The contended unit is the RUN, not the gate: the loop below is
    #     sequential, so a run can never overlap itself. A second run now refuses on its
    #     own exit code (3, distinct from the gate-failure 1 and the budget-manifest 2),
    #     prints a named stderr line, and writes NO run row — `OUTCOME_DOMAIN` is a closed
    #     four-token set, so a refused row would either red a gate or let a run that did no
    #     work grade the yield it never measured.
    #     THE EXEMPTION UNDER `--no-gates` IS LOAD-BEARING, and this registration is why:
    #     `tests/test_audit_rates.py` is itself a registered gate that runs
    #     `audit.py --json --no-gates` and asserts rc==0, so a NAIVE whole-run guard makes
    #     the outer run hold the lock while its own gate's nested run refuses, and that gate
    #     reds. The gate below drives BOTH directions — a guard that is absent fails the
    #     refusal probe, and a guard that is too wide fails the recursion probe.
    #     The second half is the ORPHAN PROPERTY: no process in a run's tree outlives the
    #     run. The lock cannot close it (a dead holder releases the lock, so the lock never
    #     sees an orphan), so `PR_SET_PDEATHSIG` is set in the gate child before exec and
    #     the gate proves it against a CONTROL arm.
    #     THE BOUND, stated so the guard is not oversold: a per-repo lock cannot bound the
    #     ops cgroup, which is shared ACROSS repositories — at least three other repos run
    #     this same template audit inside it, each with its own lock. (issue #145, ruling
    #     n=940, P29).
    if (repo_root / "tests/test_audit_inflight_guard.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_audit_inflight_guard.py"])

    # 50. Commit-session-trailer gate (issue #138, ruled at ledger n=928; plan 2646d31a
    #     step 6). The commit-msg hook now APPENDS a `Session-Id:` trailer carrying
    #     `OPENCRABS_SESSION_ID`, because a commit in this repo could previously not be
    #     attributed to a lane at all: measured, 0 of the last 200 commits carried the
    #     trailer and every one carried a shared author identity, so on 2026-09-21 two
    #     lanes chased the wrong culprit over a commit that named nobody.
    #     The trailer is a TOOL-written field, not a rewrite of the author's text --
    #     the same act as the ledger's own `ts` and `n`, which no author supplies --
    #     and it is written only AFTER the subject passes the citation clause, so a
    #     REFUSED commit is never stamped.
    #     THE LIMIT THIS GATE CANNOT CROSS, stated because it is the whole reason the
    #     probe is built the way it is: it can prove the MECHANISM (driven directly,
    #     with a synthetic message and session, both directions plus the refusal), and
    #     it cannot prove a historical commit carries a trailer, because the hook was
    #     installed late and history is not rewritten. A live-state population belongs
    #     to a patrol leg, never to a gate over history.
    #     It drives the hook DIRECTLY rather than making a real commit: the hook
    #     resolves its predicate through `git rev-parse --show-toplevel`, so a
    #     throwaway repository would have to carry this repo's whole gate file -- a
    #     fixture testing a fixture. Direct invocation tests the code git runs.
    if (repo_root / "tests/test_commit_session_trailer.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_commit_session_trailer.py"])

    # 51. Ledger-identity gate (issue #138, ruled at ledger n=928; plan 2646d31a step 8).
    #     The ledger's `actor` is DERIVED from `OPENCRABS_SESSION_ID` and the per-event
    #     authorization matrix is enforced at the write path, because identity was
    #     previously whatever a lane typed into `--actor` and was checked for membership
    #     only -- measured: three `intake` rows in one member factory carried
    #     `actor=worker`, and `intake` is Triage's, so the write path accepted every one
    #     and the schema gate reported them a day later.
    #     EVERY ARM RUNS IN A STAGED TREE, and the reason is structural: the strict branch
    #     (derivation, agreement, matrix) is reachable ONLY when `OC_LEDGER_PATH` is
    #     absent, and with it absent the tool's target is its own `REPO/evidence/ledger.jsonl`.
    #     So the strict path cannot be exercised against a redirected ledger by
    #     construction -- either the redirect is set and the fixture branch runs, or it is
    #     absent and the write goes to the live ledger. `gate_fixtures.stage_tool` builds
    #     the only tree where the live path is a temp file. This was found by writing the
    #     arms the wrong way first: the contradiction arm through `OC_LEDGER_PATH` returned
    #     rc=0, and the cause was the PROBE, not the tool.
    #     It SKIPS WITH A STATED REASON when the lane resolver cannot be read, which is
    #     what a bootstrapped factory with no fleet manifest looks like.
    if (repo_root / "tests/test_ledger_identity.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_ledger_identity.py"])

    # 52. Kit-manifest gate (plan 2646d31a step 9). `registry/kit.json` is the reference the
    #     cross-factory drift leg measures against, and it is GENERATED from `TEMPLATE/` rather
    #     than hand-kept -- because a hand-kept list of shipped files is a second copy of the
    #     tree that goes stale silently, which is the class this factory has ruled against
    #     repeatedly. The gate proves the manifest AGREES with the tree AND, by mutation on a
    #     copy, that the check REJECTS a drifted, a deleted and an unlisted file, each named:
    #     `--check` returning 0 is exactly what a vacuous implementation would print, so the
    #     mutation arms are what make the agreement arm mean anything.
    #     Its population is `TEMPLATE/`, so a bootstrapped factory has no such tree and the
    #     gate SKIPS WITH ITS REASON rather than passing silently.
    if (repo_root / "tests/test_kit_manifest.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_kit_manifest.py"])

    # 53. Synthesizer unit gate: the tool's own behaviour, including the two non-vacuity
    #     proofs its #166 and #168 closes owe. The classifier's key must match the WORD and
    #     never a word that CONTAINS it -- `lock` matched `block` and `clock`, `race` matched
    #     `trace`/`traceback`/`brace`, and because the chain is `elif` each such entry was
    #     DIVERTED from its true bucket and never reached it. The dedup guard must read the
    #     PERSISTED file, not the list it just built in the same call, which was a tautology
    #     that could never fire. Both probes are FIXTURE-driven, because on the live tree
    #     every id is already persisted and both predicates return the same empty answer --
    #     the arms would be indistinguishable and the gate would pass vacuously.
    #     It is DECLARED HERE rather than left to a by-hand `pytest` run because a probe the
    #     audit never runs is dead text: the two items above closed on non-vacuity that
    #     nothing would have executed. Registered as OPTIONAL, not REQUIRED -- its subject
    #     tool `tools/synthesize_insights.py` is meta-factory-only and does not ship, which
    #     is the same reason `tests/test_synthesize_interface.py` sits in OPTIONAL_GATES.
    if (repo_root / "tests/test_synthesize_insights.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_synthesize_insights.py"])

    # 54. Attestation-dispatch gate: the registry clock's OWN logic, which shipped to every
    #     factory with no gate of any kind. `tools/registry_attest.py` is installed by
    #     BOOTSTRAP step 4d, wakes every factory HQ with the three attestation questions, and
    #     until issue #162's parent work measured it carried ZERO gates -- no gate named for
    #     it, and no gate importing it (n=1130). That is the exact hole this project was
    #     opened to close: an instrument that reads as ADOPTED because the file is present,
    #     while nothing exercises what it promises. The brief it sends is the declared half's
    #     whole anti-rot surface, so a silent drop of one question is invisible from the send
    #     side -- the send still succeeds.
    #     WHAT IT PROBES that the resolver's own gate cannot: `test_registry.py` covers
    #     `resolve_lane`. Under test here is the dispatcher layered ON TOP -- fail-open (one
    #     malformed fragment must not silence the fleet's clock), ambiguity refusal (two lanes
    #     claiming `hq` must never silently pick one), and the brief's three questions
    #     surviving `format`. The fail-open arm is ordering-robust ON PURPOSE: a resolvable
    #     fragment sits AFTER each problem branch, because the first version placed it last
    #     and so passed on an early `return` that lost nothing downstream -- decorative, caught
    #     only by running the mutation control. All five mutants are caught by their intended
    #     arm.
    #     THE FORM IS PYTEST, AND THAT IS NOT A STYLE CHOICE. The file defines `def test_*` at
    #     module level with NO `__main__` block, so `python3 tests/test_registry_attest.py`
    #     binds its 9 test functions and EXECUTES NONE -- it exits 0 with empty output, which
    #     is the class this registration exists to close. `tests/gate_registry.py` direction 4
    #     asserts the pairing mechanically.
    #     REQUIRED, not OPTIONAL: the file is byte-paired into TEMPLATE and shipped by step 4d,
    #     so a manifest that omitted it would let a factory drop the runner and keep the file
    #     (issue #107, ruling n=639).
    if (repo_root / "tests/test_registry_attest.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_registry_attest.py"])

    # 55. Kit-delivery gate (plan 2646d31a step 7). The kit could TELL a factory it had drifted
    #     and had no mechanism to hand it the update: the law corpus carried `vendor` 0,
    #     `re-sync` 0, `propagat` 0-1, and `registry/kit.json` is a manifest, not a channel.
    #     `tools/kit_deliver.py` is that transport, and this gate is its evidence -- a
    #     transport that ships without a gate is a mechanism whose only proof is its author's
    #     word.
    #     WHAT IT PROVES: a factory at an older kit state RECEIVES the update; its OWN gate is
    #     green after, with a NEGATIVE CONTROL showing that same gate reds on the state a
    #     non-atomic update would leave (bytes moved, pin not) -- so "green after" is measured
    #     rather than a property the gate could never fail; its `seed`-class declarations
    #     and its own data are BYTE-UNCHANGED by digest; a local fork is SKIPPED, not
    #     overwritten; and `--dry-run` writes nothing.
    #     IT IS NOT A KIT FILE, and that is why it is OPTIONAL rather than REQUIRED: a member
    #     delivers to nobody, so the transport must not ship. Same grain as gate 52.
    if (repo_root / "tests/test_kit_deliver.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_kit_deliver.py"])

    # 56. Member-side pin gate (plan 2646d31a step 8). The SELF-JUDGEMENT half of drift:
    #     gate 52 measures what every member has ported (ours), while this one lets a factory
    #     judge ITSELF against the pin IT vendored — so a member's verdict moves only when its
    #     own tree diverges from its own declaration, never when we move. A gate against OUR
    #     live manifest would make a member's audit a function of our working tree and our
    #     backlog, which is the coupling the vendored pin exists to remove.
    #     IT JUDGES THREE POPULATIONS AND PRINTS ALL THREE, because each is an exclusion a
    #     reader must be able to see: ABSENT paths are the population filter (a factory ports
    #     a SUBSET, so reddening on those would punish the behaviour the port rule asks for);
    #     `seed`-class paths are excluded BY CLASS, since those are seeds the factory owns
    #     and its copy legitimately differs; the rest are judged byte-for-byte.
    #     BUILDING IT EXPOSED A DEFECT IN THE PREDICATE IT CALLS. `undeclared_divergence`
    #     compared `seed`-class paths byte-for-byte while the class doc says such a file
    #     "is never compared byte-for-byte, because the factory's copy legitimately differs" —
    #     and `TEMPLATE/README.md` maps to `README.md`, so EVERY factory would have been
    #     reported as diverging on its own README. Both were fixed in this change, and the
    #     arm that keeps it from regressing asserts the fixture's differing README is green
    #     BECAUSE it was excluded, not merely that a count is printed.
    #     REQUIRED, not OPTIONAL: the file is byte-paired into TEMPLATE, so a manifest that
    #     omitted it would let a factory drop the runner and keep the file (issue #107).
    if (repo_root / "tests/test_kit_pin.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_kit_pin.py"])

    # `test_kit_census.py` (plan 2646d31a step 9) publishes the fleet census that a plan is
    # corrected against, so it is registered HERE rather than left to a by-hand run: a gate
    # nobody invokes has twelve arms that never execute. OPTIONAL, and the deciding fact is
    # its population -- it sweeps the FIVE MEMBER repositories, which a member does not have.
    # A member running it would be census-taking a fleet it is not part of.
    if (repo_root / "tests/test_kit_census.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_kit_census.py"])

    # `test_kit_names.py` (plan 2646d31a step 10) is the fleet-wide NAME census: which tree
    # carries which name, and whether one name means two things. OPTIONAL for the same reason
    # as its sibling -- its population is the OTHER trees, and a member does not sweep the
    # fleet. Registered rather than left to a by-hand run so its eleven arms execute.
    if (repo_root / "tests/test_kit_names.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_kit_names.py"])

    # `test_kit_surfaces.py` (issue #214) is the gate for the surface census itself. It was
    # run by NOTHING -- `grep -c kit_surfaces tools/audit.py` -> 0 -- so the instrument's own
    # verdict reached no consumer, which is how an S1 predicate that could never match a
    # hyphenated tool survived as its own headline red. OPTIONAL for the same reason as its
    # siblings: its population is `TEMPLATE/tools/`, and `tools/kit_surfaces.py` does not
    # ship (docs/instruments/kit.md section 2.1), so a member has neither the tool nor the
    # tree it sweeps.
    if (repo_root / "tests/test_kit_surfaces.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_kit_surfaces.py"])

    # `test_kit_questions_homes.py` (issue #188 step 2) is the kit gate for the questions
    # register's ONE HOME. It began as a TWO-HOME comparator: `TEMPLATE/tools/questions`
    # here against the EXECUTING copy an owner's tap actually reached, asserting the
    # difference was CONFINED TO a declared parameter layer (PROG, RENDER_SRC, USAGE,
    # FORK_REPO) plus one NAMED kept local fix (OC_ACTOR), tolerating byte-identity so it
    # stayed green once the owner-ordered adoption completed. Since 2026-12-31 that second
    # home is GONE: the store moved to `~/oc-questions/state`, opencrabs-dev was de-vendored
    # (#460) and `/root/opencrabs-skill` does not exist, so the copy the tap executes IS
    # `TEMPLATE/tools/questions`. The diff is RETIRED and the gate asserts the ONE-HOME
    # IDENTITY -- exactly one answering candidate, that candidate IS the template home and
    # lies UNDER `TEMPLATE/tools`, and it is a regular executable file -- with three
    # control arms proving each fact still bites. OPTIONAL and unshipped, for the deciding
    # fact its siblings state: its POPULATION is the answering copy, resolved through
    # `tools/kit_census.py`, which is repo-side and unshipped. It is this factory's
    # instrument for the RETURN leg nothing owned: a fix landed on the template alone while
    # the executing copy kept the pre-fix refusal for two days (#183 -> #188).
    if (repo_root / "tests/test_kit_questions_homes.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_kit_questions_homes.py"])

    # 56. Publish gate (issue #146, ruling n=1168): the pusher holds a commit inside its
    #     grace window, publishes one past it, reports a diverged branch without resolving
    #     it, and carries no force or rebase in its executable path. Registered rather than
    #     left to a by-hand run because the mechanism it guards runs from a CLOCK with no
    #     lane watching it: a probe the audit never runs is dead text, and this is the only
    #     surface that would notice a pusher that stopped working.
    #     REQUIRED, not OPTIONAL: the gate drives synthetic repositories under a temp dir --
    #     no live board, no fleet manifest, no box-local fixture -- so it passes in a
    #     bootstrapped factory exactly as it does here, and it is byte-paired into TEMPLATE
    #     so a factory cannot drop the runner and keep the file.
    if (repo_root / "tests/test_publish.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_publish.py"])

    # 57. Subject-anchor gate (board #149, ruling n=1158). The rubric's D1 anchor became a
    #     DECLARED ACCEPTED SET stated in `docs/quality-criteria.md`, and done criterion 4 is
    #     the load-bearing half: the measurement run must print WHICH artefact resolved per
    #     factory, because a floor that reads the same as a missing file is how the defect
    #     stayed invisible for four runs. `tools/subject_anchor.py` is that instrument and
    #     this gate is its evidence -- a declared anchor with no instrument is dead text, and
    #     an instrument with no gate is a reading nobody can check (P29).
    #     WHAT IT PROVES that nothing else can: the accepted set is READ from the document and
    #     never restated (two declarations, two answers), the parse is SECTION-SCOPED (an
    #     unscoped row predicate matched FIFTEEN rows on the live document during this
    #     instrument's own construction), a member's declared minimum is enforced, a factory
    #     that resolves nothing is NAMED member by member, and an absent rubric SKIPS with its
    #     reason while a present-but-unparseable one REDs -- the #164 split.
    #     REQUIRED, not OPTIONAL, for the reason that decides every entry around it: the gate
    #     drives synthetic rubrics and synthetic manifests under a temp directory -- no live
    #     fleet, no box-local fixture -- so it passes in a bootstrapped factory exactly as it
    #     does here, and it is byte-paired into TEMPLATE so a factory cannot drop the runner
    #     and keep the file. Where no rubric ships it takes the stated-skip path, which is what
    #     a bootstrapped factory looks like by design.
    #     THE LIVE FLEET READING IS REPORTED, NEVER ASSERTED, and that is deliberate: every
    #     figure the instrument prints is a property of an INSTANT (a factory's tree moves), so
    #     an acceptance criterion pinned to one would fail a CORRECT instrument. The gate
    #     asserts the instrument's arithmetic against fixtures and the instrument reports
    #     freshness -- the same division `tests/test_brain_metrics.py` (gate 48) draws.
    if (repo_root / "tests/test_subject_anchor.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_subject_anchor.py"])

    # 58. Questions selftest gate (board #182 item 2). `tools/questions` carries its own
    #     `selftest` subcommand, and NOTHING invoked it: no `test_*questions*` existed
    #     anywhere and the tool's only appearance in this file was the English word in three
    #     comments. A selftest that no gate runs is a check nobody performs -- a green run
    #     proves nothing about a tree, because nothing asks it to run (P29: a law needs an
    #     upholding mechanism, and so does a capability).
    #     WHAT IT PROVES that nothing else can: the instrument still runs END TO END -- every
    #     verb, the register round-trip, the page build and the notify path -- after any
    #     change to it.
    #     THE POPULATION IS SYNTHETIC, and that is why it is REQUIRED rather than OPTIONAL:
    #     the selftest builds a THROWAWAY register under a temp directory, so it reads no live
    #     register, no fleet manifest and no box-local fixture, and it passes in a bootstrapped
    #     factory exactly as it does here. A gate needing live state is a gate that skips
    #     everywhere it ships.
    #     THE TOOL IS LOOKED FOR IN TWO LAYOUTS: `tools/questions` (a factory, where the kit
    #     delivers it) and `TEMPLATE/tools/questions` (this repo, before delivery). A tree
    #     carrying neither takes the gate's STATED SKIP, so an absent tool is never a silent
    #     pass. It is byte-paired with a TEMPLATE copy, so the manifest grain is what keeps a
    #     factory from dropping the runner and keeping the file.
    if (repo_root / "tests/test_questions.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_questions.py"])

    # 59. Citation clause-title gate (board #184, ruling n=1231). The kit's own code cited
    #     the kit's own law by section NUMBER, into a file the receiving tree does not carry:
    #     `TEMPLATE/` ships `SKILL.md.tmpl`, and a member's law is authored per tree, so the
    #     same numbered citation names a DIFFERENT clause in each. The harm was measured, not
    #     hypothetical: a brief asserting "your law'''s eleventh section prescribes a remedy"
    #     reached miidas HQ, whose eleventh section is its Verification law and whose SKILL.md
    #     contains no "repair" at all.
    #     WHAT IT PROVES that nothing else can: every citation marker in the shipped
    #     instruments and their gates names its DOCUMENT and a clause TITLE that RESOLVES here, in this repo'''s
    #     law corpus - the title form survives a tree whose numbering differs or is absent
    #     (miidas's law carries no numbered headings at all).
    #     THE POPULATION IS A TREE, and it PRINTS it: files examined, citations examined, and
    #     every exemption with its reason - a citation into a document this repo does not
    #     carry cannot be resolved offline, so it is reported as an exemption on EVERY run
    #     rather than read as a pass. Zero citations examined fails loudly.
    #     IT READS SYNTHETIC INPUT in seven probes (one per rule: the numbered defect, the
    #     bare number, a resolving title, an unresolvable title, a title at the head not the
    #     middle, a carried document's own numbering, and a title continuing into prose), so
    #     the gate is non-vacuous wherever it ships.
    if (repo_root / "tests/test_citation_clause_titles.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_citation_clause_titles.py"])

    # 60. Self-audit read-instant gate (board #142, ruling n=919). The self-audit artifact
    #     reads the LIVE ledger -- appended during its own run -- and named only a date, so
    #     its figures were a property of an instant it never recorded: neither replayable
    #     from recorded inputs nor readable as fresh (section 8). The gate asserts a
    #     committed artifact names a PARSEABLE instant, forward-only with the earlier
    #     artifacts excused and counted. Its live population is legitimately empty until the
    #     next instance lands, so non-vacuity rides a probe rather than a loud-fail-on-zero.
    if (repo_root / "tests/test_self_audit_instant.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_self_audit_instant.py"])

    # 61. Gate invocation mode (board #195, ruling n=1340). The audit invokes its gates
    #     under TWO conventions -- some as scripts, some collected by pytest -- and the
    #     split was declared nowhere, so a member wiring these gates into a pytest-based CI
    #     enforced a SILENTLY PARTIAL population: measured on one member, `pytest` over two
    #     gate files collected 8 items from one and nothing from the other, which was rc=1
    #     with 4 violations under its own script form. The split is intended and is not
    #     converted; this gate asserts the DECLARATION against the call sites themselves,
    #     because a gate keyed on the budget manifest would cover 46 of 64 and go green over
    #     the rest. It SKIPS with its reason where the map is absent (a factory that has not
    #     adopted it), and FAILS where the map exists and cannot be read.
    if (repo_root / "tests/test_gate_invocation_mode.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_gate_invocation_mode.py"])

    # 62. Audit tree condition (board #150, ruling n=919). The audit reads the WORKING TREE
    #     -- it must, since that is the only tree a run has -- so a peer lane's half-written
    #     file produced a verdict about the repository that the repository did not have.
    #     Measured twice (2026-09-23 and 09-24): a DEGRADED verdict named one failing gate
    #     whose file was VALID at HEAD and invalid only in an uncommitted edit, and settling
    #     which tree the run read was manual work done by the run rather than by the tool.
    #     The gate asserts the JSON carries tree.head_sha / tree.modified_count /
    #     tree.modified_paths and that the render prints them; its seven probes drive a
    #     synthetic dirty repo and a synthetic unreadable one, so it reads no live board, no
    #     fleet manifest and no box-local fixture, and it passes in a bootstrapped factory.
    if (repo_root / "tests/test_audit_tree_condition.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_audit_tree_condition.py"])

    # 63. Instrument-census gate (the review-rotation instrument): the census's DECLARED leg
    #     is the half a reader over-reads -- a complete file set with no decision behind it is
    #     not an adoption (template-instruments.md §1.3), and a declaration the registry REFUSES is not a
    #     disposition either. The gate runs against the repo's own `tools/registry.py` rather
    #     than a restatement of the schema, so a refusal it prints is the registry's real one,
    #     and it carries a NON-VACUITY arm so its refusal arms fail for the reason they name
    #     rather than because the gate is stuck. It was BORN UNREGISTERED and this very scan found
    #     it -- #59's class, reproduced once more on 2026-09-27, and the reason the carrier
    #     here is a scan over the tree rather than a self-check inside the gate.
    if (repo_root / "tests/test_instrument_census.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_instrument_census.py"])

    # 64. Ledger header closure (#137): the header told a factory to copy the file
    #     byte-identically, and the file is not standalone -- it imports three siblings at
    #     module level, so a faithful copy dies at import with ModuleNotFoundError, and the
    #     kit's real unit (a closure plus a per-factory event set) was stated nowhere. The
    #     gate asserts the docstring's `Closure:` and `Deferred:` declarations EQUAL the
    #     file's actual intra-repo imports of each kind, in BOTH trees, so the header cannot
    #     drift from the code it describes. A declaration in a sentence cannot be compared to
    #     anything, which is exactly why the defect survived; the marker is what makes it
    #     checkable. Four probes drive constructed sources (an omitted import, a stale name,
    #     an import declared under the WRONG KIND, and no declaration at all), so the gate
    #     bites for each reason it names and reads no live board.
    if (repo_root / "tests/test_ledger_header_closure.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_ledger_header_closure.py"])

    # 65. Insights AUTHOR gate (owner order 2026-09-28): the register's rows must say WHO
    #     authored them — the lane's name, or `Alexey` for the owner's own insights. Until
    #     now the register carried no author at all, so a lane's insight and an
    #     auto-synthesised one were indistinguishable to every reader, and the ambiguity is
    #     exactly what a second consumer (the miidas content unit the owner derives from the
    #     same rows) cannot survive. Under test is the field's THREE failure modes, each a
    #     way it can LIE rather than merely be absent: an append that accepts a blank, a
    #     `verify` that passes one, and a derivation that DEFAULTS instead of refusing —
    #     the ledger's own defect class one surface over, where a default stamps an author
    #     no lane ever claimed and reads as provenance. The fragment leg is asserted to WIN
    #     over the title leg, so the ordering is checked rather than assumed.
    #     FIXTURE-DRIVEN BY CONSTRUCTION: every probe redirects INSIGHTS_PATH into a
    #     temporary directory, because a probe that appended to evidence/insights.jsonl to
    #     test the append would be writing the artifact it measures. Registered as OPTIONAL,
    #     not REQUIRED — its subject tool `tools/insights.py` is meta-factory-only and does
    #     not ship, the same reason its synthesizer sibling sits in OPTIONAL_GATES.
    if (repo_root / "tests/test_insights_author.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_insights_author.py"])

    # tests/test_insights_audience.py -- the AUDIENCE field on the same register: the reader
    # a claim has OUTSIDE this factory, which is what routes it to a publishing surface. The
    # same three failure modes one field over: an append that accepts no audience, an append
    # that accepts an UNKNOWN one (a typo'd audience passes any "is it set?" check and still
    # routes the row nowhere), and a `verify` that passes a stored blank. It also guards the
    # RETIREMENT of the `class` axis, which is kept as history and validated against nothing.
    # Its MODE is declared in registry/gates.json in the SAME landing -- the omission #204
    # had to repair, not repeated here.
    if (repo_root / "tests/test_insights_audience.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_insights_audience.py"])

    # tests/test_insights_status.py -- the STATUS field on the same register: the WORKFLOW
    # axis, orthogonal to the routing group (audience, process, surface). It guards the
    # failure modes the audience field does not have: a row that opens with a silent blank
    # instead of `pending`, a status stored without the instant that lets it be aged out, a
    # transition that restates a claim while moving the label, and the two cross-axis
    # invariants the status and the routing group must never contradict. Its MODE is declared
    # in registry/gates.json in the SAME landing -- the omission #204 had to repair, not
    # repeated here.
    if (repo_root / "tests/test_insights_status.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_insights_status.py"])

    # 74. Law-file raw session uuid gate (board #254, ruling n=1810). A law file that
    #     reaches a peer lane by RAW SESSION UUID hands the reader a value to FOLLOW
    #     instead of one to RESOLVE, and it rots the moment the topic is re-opened: the
    #     measured instance named `d72bd52d-...` for OpenCrabs HQ, an id that carried ZERO
    #     bindings while its topic lived on under `0117dd29-...`. It read exactly like the
    #     live id beside it, which is why it survived -- a stale pointer and a fresh one
    #     are the same characters to a reader. The section 11 rule already says a lane is
    #     addressed by the session id resolved LIVE at dispatch, so the shape the law must
    #     carry is the topic/role, never the uuid.
    #     DECLARED DEBT, NOT FORGIVENESS: the predicate is a shape test over law files, and
    #     an occurrence that is genuinely not a routing instruction is excused only from
    #     the FACTORY DATA file `docs/law-uuid-exemptions.json`, keyed path+uuid, with the
    #     reason and proof stated. Every excused occurrence PRINTS on every run, an
    #     exemption that matches nothing is an ERROR rather than a pass, and the set the
    #     gate does NOT cover is declared and printed with its reason -- so a clean verdict
    #     is never the same output as a silent one (#112, ruling n=657 item 8).
    #     REQUIRED, not OPTIONAL: the predicate is PURE over the tree -- it reads law files
    #     and its own exemption table, no live board, no fleet manifest, no box-local
    #     fixture -- so it passes in a bootstrapped factory exactly as it does here. It is
    #     byte-paired with a TEMPLATE copy, so the manifest grain is what keeps a factory
    #     from dropping the runner and keeping the file. Its MODE is declared in
    #     registry/gates.json in the SAME landing -- the omission #204 had to repair.
    if (repo_root / "tests/test_law_no_raw_session_uuid.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_law_no_raw_session_uuid.py"])

    # 75. Hygiene build-residue gate (G3 in the surface inventory; q15 ruled 2026-09-30).
    #     The residue pytest and ruff create is SELF-IGNORING -- each writes a `.gitignore`
    #     containing `*` into the cache it makes -- so `__pycache__/`, `.pytest_cache/`,
    #     `.ruff_cache/` and `.audit.lock` are absent from `git status`, excluded from the
    #     manifest as transient, and outside hygiene's `/tmp`-only scratch glob. No leg of
    #     `tools/hygiene.py` could see the class, which is the failure mode that instrument
    #     exists to catch: a surface that reads clean because nothing looked. The owner
    #     ruled it DECLARED OUT rather than reaped (a worktree's cache is that worktree's
    #     and dies with the tree), so the remedy is a POPULATION PRINTED on every run --
    #     and this gate holds the leg to that, plus the structural refusal (`removes: no`)
    #     and the non-vacuity arm, because a promise in a docstring is not a mechanism.
    #     REQUIRED, not OPTIONAL: it drives the leg over THROWAWAY directories under a temp
    #     root -- no live board, no fleet manifest, no box-local fixture -- so it passes in
    #     a bootstrapped factory exactly as it does here. It is byte-paired with a TEMPLATE
    #     copy, so the manifest grain is what keeps a factory from dropping the runner and
    #     keeping the file. Its MODE and its budget are declared in `registry/gates.json`
    #     in the SAME landing.
    if (repo_root / "tests/test_hygiene_build_residue.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_hygiene_build_residue.py"])

    # 76. hygiene declaration cross-sweep (G2, q13) -- origin 2026-10-02, the owner's ruling
    #     that hygiene owns the WHOLE inventory and builds a gate for every ungated surface.
    #     THE MECHANISM IT GUARDS: the `docs/*.json` declaration files are the factory's own
    #     debt register -- an exemption, a skip or an authorization is a promise that some
    #     named target exists and deserves it -- and NOTHING checked that promise. A target
    #     renamed, moved or deleted leaves the entry behind, and a stale exemption is worse
    #     than none: it reads as a live grant while granting nothing, so the next reader
    #     honours a debt already paid and the surface it protected is silently unguarded.
    #     This gate holds the sweep to its own declarations: every family on disk is DECLARED
    #     in the leg's map, a planted missing target is REPORTED (with its live counterpart
    #     as the positive control), an unanswerable commit probe is a THIRD state and never a
    #     clean zero, an absent file is `absent` and not `clean`, and every unswept family
    #     states its reason. It also scans the leg's own source for a removal call, because
    #     the leg is REPORT-ONLY (`removes: no`) and each surface's own tool keeps its write
    #     path -- a second predicate over an owned population is the defect this factory
    #     files against. REQUIRED, not OPTIONAL: it reads only the tree it ships in and
    #     plants its fixtures under a temp root, so it passes in a bootstrapped factory
    #     exactly as it does here. It is byte-paired with a TEMPLATE copy. Its MODE is
    #     declared in `registry/gates.json` in the SAME landing; its BUDGET lands in the
    #     basis commit that follows, because a base may never name its own commit.
    if (repo_root / "tests/test_hygiene_declaration_sweep.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_hygiene_declaration_sweep.py"])
    # 77. Ruling-pairing gate (board #270, ruled n=1925, dispatched n=1927). A ruling is
    #     two acts in two surfaces -- a board comment and a ledger `ruling` row -- and
    #     until #270 nothing bound them, so they diverged: 11 instances, then 13 while the
    #     detector watched. The board-ruling leg in `tools/patrol_host_state.py` reads the
    #     BOARD and so cannot live in an offline suite; this gate reads the LEDGER alone
    #     and asserts the row side -- every `ruling` row at or after the pairing
    #     requirement carries `comment=<id>` in its canonical terminal run, so the pairing
    #     is recorded on the surface that travels with the tree. Pre-requirement rows are
    #     EXCUSED with their count and never backfilled; a token that IS declared must be
    #     a well-formed numeric id resolving to a board issue whatever its age. The
    #     forward-only arm's population is legitimately zero until `tools/rule.py` is next
    #     used, so the run PRINTS the population and the PROBES carry non-vacuity -- the
    #     split ledger n=657 item 8 rules. It is byte-paired with a TEMPLATE copy. It
    #     carries NO `registry/gates.json` entry: a budget value is the process owner's
    #     (n=574 PART 5) and is never the implementing lane's to mint, so this gate runs
    #     on the DECLARED DEFAULT and the audit prints that it did.
    if (repo_root / "tests/test_ruling_row_recorded.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_ruling_row_recorded.py"])

    # 77. hygiene placement map (G5, q13) -- origin 2026-10-02, the owner's ruling that
    #     hygiene owns the WHOLE inventory and builds a gate for every ungated surface.
    #     THE MECHANISM IT GUARDS: `ONTOLOGY.md` states the naming half of this surface only
    #     as PATTERNS (`## Naming law`), and nothing answered the placement half at all -- so
    #     a file could sit in a directory its content does not belong to and every leg of
    #     `tools/hygiene.py` would still read clean. The name census (`tools/kit_names.py`)
    #     answers a different question (one name meaning two things across TREES) and is
    #     CITED by the law doc, not replaced. This gate holds the declared map to the TREE:
    #     a directory holding files that neither PLACEMENT_MAP nor PLACEMENT_UNMAPPED names
    #     is reported UNDECLARED, a planted misplaced file is REPORTED (with an allowed-class
    #     sibling as the positive control), an unrecognised suffix is never silently
    #     defaulted, the naming pattern is read from the law's own example and shown to
    #     discriminate, an absent directory is `absent` and never a clean zero, the shipped
    #     mirror is judged too, and every unmapped directory states its REASON. It also
    #     scans the leg's own source for a removal call, because a misplaced file is a
    #     decision for a human to make and this leg only REPORTS (`removes: no`). REQUIRED,
    #     not OPTIONAL: every fixture is planted under a THROWAWAY root, so it reads no live
    #     board and no fleet manifest and passes in a bootstrapped factory exactly as it does
    #     here. It is byte-paired with a TEMPLATE copy. Its MODE is declared in
    #     `registry/gates.json` in the SAME landing; its BUDGET lands in the basis commit
    #     that follows, because a base may never name its own commit.
    if (repo_root / "tests/test_hygiene_placement.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_hygiene_placement.py"])

    # 78. hygiene stale directories (G6, q13) -- origin 2026-10-02, the owner's ruling that
    #     hygiene owns the WHOLE inventory and builds a gate for every ungated surface.
    #     THE MECHANISM IT GUARDS: the reaper globs `/tmp/<namespace>-*`, and that glob is
    #     the whole of its vision -- so a directory this factory created at any other path is
    #     invisible to every leg of `tools/hygiene.py`. `git worktree add` is the declared
    #     creation convention that produces exactly that class, and the path is the caller's
    #     choice: `/tmp/af-223` and `/tmp/af-225/wt` are both trees this factory made and
    #     NEITHER matches the pattern. This gate holds the leg to git's OWN census
    #     (`git worktree list --porcelain`), never a `/tmp` glob, and plants census fixtures
    #     so the population is shown to MOVE. It also holds three disciplines: an unreadable
    #     census is NOT RUN and never a clean zero, an unanswerable reachability check
    #     degrades to a stated NOT RUN rather than `0 landed`, and `landed`/`age` stay COUNTS
    #     -- this very worktree sat on a landed commit while the leg was written, so a landed
    #     tree is not an abandoned one. A prunable tree is ENUMERATED BY NAME with git's own
    #     reason. The gate scans the leg's own source for a removal call, because
    #     `git worktree prune` is a write and the tree may hold a peer lane's uncommitted
    #     work: this leg REPORTS (`removes: no`). REQUIRED, not OPTIONAL: every fixture is
    #     in-memory or under a THROWAWAY root, so it reads no live board and no fleet
    #     manifest and passes in a bootstrapped factory exactly as it does here. It is
    #     byte-paired with a TEMPLATE copy. Its MODE is declared in `registry/gates.json` in
    #     the SAME landing; its BUDGET lands in the basis commit that follows, because a base
    #     may never name its own commit.
    if (repo_root / "tests/test_hygiene_stale_dirs.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_hygiene_stale_dirs.py"])

    # 79. hygiene evidence supersession (G7, q13) -- origin 2026-10-02, the owner's ruling
    #     that hygiene owns the WHOLE inventory and builds a gate for every ungated surface.
    #     THE MECHANISM IT GUARDS: `evidence/` and `reviews/` are append-only history -- an
    #     artifact is never deleted when a later run replaces it -- so the ONLY thing that
    #     says which snapshot governs is a hand-written notice, or the reader noticing a
    #     later dated sibling. Measured 2026-10-02: 25 dated artifacts over 15 families, and
    #     ZERO `superseded_by` markers anywhere in the tree, so every supersession here is
    #     prose-only. This gate holds the leg to two signals that fail differently: the
    #     DECLARED naming convention (an older dated member of a family is superseded; a TIE
    #     at the newest date is a set of CURRENT siblings, not a supersession) and a PROSE
    #     notice naming a successor path (which catches the singleton the convention cannot
    #     see). A mechanical `superseded_by` naming a LIVE path EXCUSES the artifact, so the
    #     census MOVES; a marker naming nothing is a STALE MARKER reported separately, never
    #     folded into `marked`, because a fabricated supersession reads as a decision
    #     somebody made and is worse than an unmarked one. An absent evidence/ tree is
    #     `absent` and never a clean zero -- a bootstrapped factory has none yet. The gate
    #     scans the leg's own source for a removal call, because what a successor IS is a
    #     judgement by the lane that produced the artifact and this leg only REPORTS
    #     (`removes: no`). REQUIRED, not OPTIONAL: every fixture is planted under a
    #     THROWAWAY root, so it reads no live board and no fleet manifest and passes in a
    #     bootstrapped factory exactly as it does here. It is byte-paired with a TEMPLATE
    #     copy. Its MODE is declared in `registry/gates.json` in the SAME landing; its
    #     BUDGET lands in the basis commit that follows, because a base may never name its
    #     own commit.
    if (repo_root / "tests/test_hygiene_evidence_supersession.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_hygiene_evidence_supersession.py"])

    # 80. the ledger's own citation leg (board #262, ruled n=2246, dispatched n=2247).
    #     THE MECHANISM IT GUARDS: the ledger is the one surface whose rows cite by
    #     section number and are never re-read out of tree. The shipped citation gate
    #     (`tests/test_citation_clause_titles.py`) covers `tools/`, `tests/` and their
    #     TEMPLATE twins, and the ledger sits outside all four -- but it sits outside by a
    #     DIRECTORY BOUNDARY, not by that gate's own reason for excluding prose: a ledger row
    #     MAY number its own sections (#547, 31 post-boundary rows at 2026-10-27), but it
    #     carries no DOCUMENT token, so a section number in it cites another document or a
    #     named ROW and never a `*.md` inside this tree. So the shipped gate keeps ONE
    #     population and ONE predicate and `SCOPE_DIRS` gains nothing; this leg is separate
    #     and lives with the ledger's OWN gate set (`docs/instruments/ledger.md` section 5).
    #     The predicate is QUOTING-AWARE and that is the load-bearing half: a row's `detail`
    #     is free prose that QUOTES other documents, so the scan runs over the row's OWN
    #     VOICE through the SHARED `tools/field_predicate.own_voice_text`, IMPORTED and
    #     never re-implemented -- repeating that error in a second reader is the class
    #     `docs/instruments/ledger.md` section 9.8 ("one field, one predicate") names.
    #     FORWARD-ONLY: the ledger is append-only and its rows are immutable once published,
    #     so a historical bare citation is a RECORD and not a repairable defect -- nothing
    #     is backfilled. The boundary is declared in `docs/ledger-invariants.json` under
    #     this gate's own name and read through `tests/ledger_boundary.py`; rows before it
    #     print as `excused:` on every run. The run PRINTS the population it examined beside
    #     its verdict, so a clean read is never indistinguishable from a vacuous one, and it
    #     SKIPS with a stated reason where the factory has declared no boundary. It is
    #     byte-paired with a TEMPLATE copy. Its MODE is declared in `registry/gates.json` in
    #     the SAME landing. It carries NO `registry/gates.json` BUDGET ENTRY: a budget value
    #     is the process owner's -- that manifest's authoritative writer is the measurement
    #     duty (n=574 PART 5) -- and is never the implementing lane's to mint, so this gate
    #     runs on the DECLARED DEFAULT and the audit prints that it did. Same grain as gate
    #     77 above.
    if (repo_root / "tests/test_ledger_citation_declared.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_ledger_citation_declared.py"])

    # 81. the blast-radius gate selection (board #294, ruled n=2106, dispatched n=2109).
    #     THE MECHANISM IT GUARDS: the law binding a commit that touches the surface used to
    #     name a manual full-audit run, and that instruction was UNEXECUTABLE inline --
    #     1387.9 s measured against a 600 s ceiling -- so a lane hand-picked its own subset,
    #     and the author of a change is structurally the least likely to select the gate that
    #     reads their own edit (#197's close, `3927d28`, RED on main for ~4 min). The remedy
    #     is a DERIVATION from the changed paths with DEFAULT-DENY, and a derivation is only
    #     trustworthy while its map covers every registered gate: a map that has lost a gate
    #     selects a SILENT SUBSET, which is the very defect the derivation exists to remove.
    #     So the gate asserts COVERAGE (every gate this file registers is a map key or sits
    #     on the floor) and drives the default-deny branch with a synthetic uncovered path,
    #     FAILING the instant that branch is gutted. It resolves the map through the
    #     SELECTOR's own loader (live, then the shipped example), so a factory that copied
    #     the example passes as this box does, and it prints the copy command rather than
    #     passing silently where no map resolves at all. It is byte-paired with a TEMPLATE
    #     copy. Its MODE is declared in `registry/gates.json` in the SAME landing, and the
    #     runner here is PYTEST because the file is pytest-FORM by the definition
    #     `tests/gate_registration.py` direction 5 uses: it carries module-level `def test_*`
    #     AND a `__main__` guard, and such a file is judged by its RUNNER -- a script
    #     invocation would run `main()` and leave all nine `def test_*` legs dead, which is
    #     the measured #124 class. So the `def test_*` nodes are the legs this file runs
    #     under the audit, and `main()` stays for the manual run. It carries
    #     NO `registry/gates.json` BUDGET ENTRY: a budget value is the process owner's --
    #     that manifest's authoritative writer is the measurement duty (n=574 PART 5) -- and
    #     is never the implementing lane's to mint, so this gate runs on the DECLARED DEFAULT
    #     and the audit prints that it did. Same grain as gates 77 and 80 above.
    if (repo_root / "tests/test_gate_triggers.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_gate_triggers.py"])

    # 82. score-artifact measurable count (board #430, ruling n=2777, dispatched n=2778).
    #     THE MECHANISM IT GUARDS: `docs/measurement-procedure.md` §5.3 -- ruled 2026-10-07
    #     (board #421, ruling n=2747) -- requires every family figure in the run's
    #     `### Family-level fleet view` to print its measurable count beside it, so a mean
    #     computed over a reduced population is never indistinguishable from one computed
    #     over the whole family. It landed with NO gate reading it: its sibling gate 30 above
    #     (same origin #69) asserts the family view's PRESENCE and cannot read its arithmetic,
    #     and the docs-twin gate keeps the two procedure copies identical without asserting
    #     the clause is there at all -- so the disclosure requirement was prose a later edit
    #     could drop silently. Forward-only from 2026-10-07, with the landing round's own
    #     artifact excused and PRINTED rather than repaired: it still prints Output's mean
    #     over all 18 cells, and a disclosure reconstructed after the fact would be fabricated
    #     provenance rather than a measurement. The requirement is COUPLED to the procedure --
    #     the gate asserts `docs/measurement-procedure.md` §5.3's own clause markers appear in it -- because a gate whose
    #     requirement is stated nowhere enforces a rule nobody was told. It is byte-paired
    #     with a TEMPLATE copy. Its runner is PYTEST for the same measured reason as gate 81:
    #     the file carries module-level `def test_*` legs AND a `__main__` guard, so a script
    #     invocation would run `main()` and leave every leg dead (#124). It carries NO
    #     `registry/gates.json` BUDGET ENTRY -- a budget value is the process owner's, never
    #     the implementing lane's (n=574 PART 5) -- so it runs on the DECLARED DEFAULT and
    #     the audit prints that it did.
    if (repo_root / "tests/test_score_artifact_measurable.py").is_file():
        gates_to_run.append(
            [sys.executable, "-m", "pytest", "tests/test_score_artifact_measurable.py"]
        )

    # 83. declared-boundary census (board #431, ruling n=2799, dispatched n=2793).
    #     THE MECHANISM IT GUARDS: the census that should have caught the #428 class cannot
    #     be the obvious one. A sweep for the MARKER a gate carries (`grep INVARIANT_LANDED`)
    #     enumerates its population by the very name it is checking, so a boundary spelled
    #     anything else is invisible -- and that self-selection IS the defect: six such
    #     literals lived in five byte-paired gates until #428, and a SEVENTH was written
    #     while #428 sat open, under a different name that no marker sweep would ever have
    #     matched. This gate enumerates its population by WHAT a module READS -- an
    #     `evidence/` path fragment, or the `ledger_boundary` seam that centralises those
    #     paths (post-#428 a gate carries no `evidence/` literal at all, so the seam is the
    #     signal that survives) -- and within that population REPORTS a MODULE-LEVEL
    #     date-like constant consumed by a scope that is not a probe. A boundary that JUDGES
    #     live data is reached from the judging scopes (`main`, `evaluate`, the predicates);
    #     a fixture boundary is reached only from probes and tree-builders, which is where a
    #     literal belongs. The predicate reads module-level constants and never inline
    #     literals, and says so: measured over the live tree (2026-10-07), 53 inline
    #     date-like literals sit in non-probe scopes and every one is fixture data, so an
    #     inline sweep would red the audit on its first run while reporting nothing true.
    #     It PRINTS its population, the constants examined and the defects, so a clean run
    #     and an unexamined one are never the same output (#116), and it carries a POSITIVE,
    #     a SEAM, a NEGATIVE and a MARKER-ONLY control so a predicate that has only seen
    #     clean input is never taken as one that bites. REQUIRED, not OPTIONAL: it reads
    #     SOURCE and never `evidence/`, so it runs identically in a bootstrapped factory and
    #     in the TEMPLATE tree -- which is also why its population rule cannot be a bare
    #     `twin.exists()`. It is byte-paired with a TEMPLATE copy. Its runner is SCRIPT: the
    #     file carries a `__main__` guard and no module-level `def test_*` leg, so a pytest
    #     collection would gather nothing and read as a pass. Its MODE is declared in
    #     `registry/gates.json` in the SAME landing; it carries NO budget entry -- a budget
    #     value is the process owner's, never the implementing lane's (n=574 PART 5) -- so it
    #     runs on the DECLARED DEFAULT and the audit prints that it did. Same grain as gate 81.
    if (repo_root / "tests/test_declared_boundary_census.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_declared_boundary_census.py"])

    # 84. the citation-publication gate (board #441, ruled n=2907, dispatched n=2909).
    #     THE MECHANISM IT GUARDS: a ruling is ONE act in TWO surfaces -- a comment on the
    #     PUBLIC board and a `ruling` row stamped by the same invocation -- so the row is by
    #     construction in the WORKING TREE at the instant the comment becomes public, and a
    #     commit authored this turn cannot be published this turn (the pusher holds every
    #     commit younger than its 900s grace window, #146/n=1168 scoped by #284/e133c87d --
    #     a window this gate does NOT touch). Measured 2026-10-08: two ruling comments named
    #     `n=2900-2905` on the public board from 06:40:46Z while the commit carrying those
    #     rows was not authored until 06:48:39Z and not published until 07:09:08Z -- ~28
    #     minutes in which a public citation named rows reachable nowhere. The remedy is the
    #     third of the three the ruling offers and the only one that preserves the act's
    #     atomicity: the writer RESOLVES the publication of the rows its body names, against
    #     the tracking ref, and STATES the result in the text both surfaces carry.
    #     WHAT IT PROVES that nothing else can: the predicate is TWO-SIDED on a real
    #     repository (a row in the worktree ledger and absent from the tracking ref is
    #     UNPUBLISHED, and the same row reads published once its commit is pushed -- one
    #     side alone is satisfied by a predicate stuck on one answer), an UNREADABLE blob is
    #     a `reason` and never a clean empty (so "I could not ask" cannot render as
    #     "everything is reachable"), a RANGE (`n=2900-2905`) expands to every row it names
    #     (expanding only the first endpoint is the silent-partial-citation defect the
    #     incident itself demonstrated), the acknowledgement NAMES each unreachable row, and
    #     the writer is WIRED to the predicate before it touches either surface -- a
    #     predicate nothing calls is dead text (P29). It carries TWO MUTATION CONTROLS: the
    #     predicate neutered to always answer "published" and the note's listing removed,
    #     each of which must make its arm DISAPPEAR -- a probe that has only ever seen the
    #     good build has not been shown to bite. REQUIRED, not OPTIONAL: it drives synthetic
    #     repositories under a temp dir -- no live board, no fleet manifest, no box-local
    #     fixture -- so it passes in a bootstrapped factory exactly as it does here. It is
    #     byte-paired with a TEMPLATE copy. Its runner is SCRIPT: the file carries a
    #     `__main__` guard and no module-level `def test_*` leg, so a pytest collection
    #     would gather nothing and read as a pass. It carries NO budget entry -- a budget
    #     value is the process owner's, never the implementing lane's (n=574 PART 5) -- so
    #     it runs on the DECLARED DEFAULT and the audit prints that it did. Same grain as
    #     gates 81 and 83.
    if (repo_root / "tests/test_citation_published.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_citation_published.py"])

    # GATE 85 -- issue routing surfaces (board #454, ruling n=3024). The owner order of
    #     2026-10-09 retired the issue-routing discriminator: EVERY OpenCrabs binary issue
    #     goes to the fork board `leshchenko1979/opencrabs`, and upstream
    #     `opencrabs/opencrabs` receives PULL REQUESTS ONLY. Four live surfaces of this
    #     factory's OWN law went on restating the RETIRED routing, because the class had no
    #     observer -- the rework log's #305 entry states the bound in its own words: no gate
    #     compares these prose surfaces. The gate's predicate is that NO declared routing
    #     surface names upstream as a binary ISSUE home (it MAY name it as the PR
    #     destination, which is the live law), over a DECLARED population of eight surfaces,
    #     with the retired discriminator's phrases as a second leg. It carries a POSITIVE
    #     CONTROL over the defect's own pre-fix bytes -- a gate that never looked cannot
    #     pass -- and it FAILS LOUDLY if its population reads empty, so a rename cannot turn
    #     it green. REQUIRED, not OPTIONAL: it drives SYNTHETIC claim units under a temp
    #     dir -- no live board, no fleet manifest, no box-local fixture -- so it passes in a
    #     bootstrapped factory exactly as it does here. It is byte-paired with a TEMPLATE
    #     copy. Its runner is SCRIPT: the file carries a `__main__` guard and no module-level
    #     `def test_*` leg, so a pytest collection would gather nothing and read as a pass.
    #     It carries NO budget entry -- a budget value is the process owner's, never the
    #     implementing lane's (n=574 PART 5) -- so it runs on the DECLARED DEFAULT and the
    #     audit prints that it did. Same grain as gate 84.
    if (repo_root / "tests/test_issue_routing_surfaces.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_issue_routing_surfaces.py"])

    # GATE 86 -- harness bindings (issue #79, ruling n=531, dispatch n=532). The template
    #     PRESCRIBED a profile skill symlink (`BOOTSTRAP.md`, the harness-link step) and
    #     shipped NO mechanism anywhere that verified it: a factory could bootstrap, pass
    #     every gate, and have its law never load at runtime -- a codified law with no
    #     active process and no deterministic gate upholding it, which is the failure P29
    #     names. The surface is a DECLARED manifest (`docs/harness-bindings.json`), never a
    #     derivation over the repo's own `skills/` directory: a derivation sees only what
    #     EXISTS, and the property under test is that a load path is OWED -- the repo
    #     directory is empty exactly when the factory has not yet created one, so a gate
    #     keyed on it returns the empty set and passes on the one case that motivated the
    #     finding. Its COVERAGE leg DISCOVERS every law file the tree ships (a filesystem
    #     walk, never `git ls-files`, so an UNCOMMITTED law file is seen in the worktree
    #     that added it -- the #207 class), PRINTS the discovered set on every run, and REDs
    #     naming every discovered law file no binding row covers, on BOTH admissible
    #     layouts. REQUIRED, not OPTIONAL: it drives SYNTHETIC trees under a temp dir -- no
    #     live board, no fleet manifest, no box-local fixture -- so it passes in a
    #     bootstrapped factory exactly as it does here. Its profile leg reads a surface
    #     OUTSIDE the tree and SKIPS WITH ITS STATED REASON unless a profile root is
    #     supplied, so the live binding is upheld by a patrol rather than asserted by a gate
    #     that cannot reach it. It is byte-paired with a TEMPLATE copy, as is the shared
    #     reader it imports. Its runner is SCRIPT: the file carries a `__main__` guard and a
    #     module-level `def test_*` leg, so a pytest collection would gather the live leg and
    #     print its verdict; the script form is what PRINTS the discovered set and exits
    #     non-zero on a problem. It carries NO budget entry -- a budget value is the process
    #     owner's, never the implementing lane's (n=574 PART 5) -- so it runs on the DECLARED
    #     DEFAULT and the audit prints that it did. Same grain as gate 85.
    if (repo_root / "tests/test_harness_bindings.py").is_file():
        gates_to_run.append(
            [sys.executable, "-m", "pytest", "tests/test_harness_bindings.py"]
        )

    # 87. the register's intake clause and its metric leg (board #271, ruled by HQ
    #     2026-10-02T18:21:56Z). The ruling's leg 3 asks for exactly this: a gate asserting
    #     the clause's presence in the instrument's law and the pointer in SKILL.md §State — every surface has one writer. The metric
    #     itself is PRINTED, never gated -- its predicate is a pattern set over free text,
    #     which a gate cannot judge -- so this gate proves the metric CAN SEE (on a fixture
    #     reproducing the measured burst, q25's `cli` recording excluded by `answered_via`)
    #     and that the measurement round prints it. PYTEST form: the file carries module-level
    #     `def test_*`, so a script runner would execute none of them and exit 0 (#124's
    #     class, which `test_gate_invocation_mode.py` now catches).
    if (repo_root / "tests/test_question_intake.py").is_file():
        gates_to_run.append(
            [sys.executable, "-m", "pytest", "tests/test_question_intake.py"]
        )

    # 88. the TEMPLATE-pairing leg (#488). A shipped gate is ADDED, or its subject-root
    #     derivation CHANGES, and the shipped depth can no longer carry its subject. That is
    #     #459's class, whose remedy reached the routing gate and did not reach the bound
    #     reader, so #487 recurred as a shipped copy reddening the shipped audit. The
    #     predicate reads the STAGED INDEX -- the commit, not the working tree, because a
    #     worktree that holds its new files uncommitted is exactly the surface a tree-wide
    #     reader cannot see -- and demands one of three: the shipped depth CARRIES the gate
    #     (proved by RUNNING it with cwd=TEMPLATE, never by inspecting it), the skip surface
    #     `docs/shipped-audit-skips.json` DECLARES it with a reason marker present in the
    #     gate's own source, or the shipped audit does not register it at all. SCRIPT form:
    #     the file carries `main()` and no module-level `def test_*`, so a pytest runner
    #     would collect nothing and exit 0 (#124's class).
    if (repo_root / "tests/test_template_gate_pairing.py").is_file():
        gates_to_run.append(
            [sys.executable, "tests/test_template_gate_pairing.py"]
        )

    # 89. the declaration-drift leg (#313). Two committed homes declare which surfaces this
    #     factory owns: the law table in `skills/meta-factory/SKILL.md` (home A) and every
    #     `surface`-headed table in `docs/instruments/*.md` (home B). `test_single_writer.py`
    #     parses home A ALONE, so a surface declared in B and never mirrored into A reads
    #     clean -- the #311 instance, where the publish receipt was declared in
    #     `pacemaker.md` and absent from the table. The predicate is ONE-DIRECTIONAL (B must
    #     be a subset of A; A may lawfully declare surfaces no single instrument enumerates),
    #     it reads only COMMITTED files, and it PRINTS the population it examined so an empty
    #     run is distinguishable from a clean one (#116's class). SCRIPT form: the file
    #     carries `main()` and no module-level `def test_*`, so a pytest runner would collect
    #     nothing and exit 0 (#124's class). Its arms spawn it as a child, and the recursion
    #     is capped by `DRIFT_DEPTH` in the ENVIRONMENT -- an argv flag was dropped once and
    #     forked the box 152 ways (2026-10-16), so the cap is structural, never argv.
    if (repo_root / "tests/test_declaration_drift.py").is_file():
        gates_to_run.append(
            [sys.executable, "tests/test_declaration_drift.py"]
        )

    # 90. the landing-route leg (board #485, ruled n=3307, dispatched n=3308). A cron
    #     envelope that DECLARES a `receipt_subject:` promises a receipt row; the class is an
    #     envelope that promises the row and names no route to LAND it, so the receipt is
    #     never written and the round reads complete. Four instances were recorded in three
    #     days (#474, #479, #480, #481) and no gate could see any of them: the census
    #     predicate that found them (`push|publish|land|origin/main`, case-insensitive) is a
    #     PRESENCE test, so it passes the shape that survived the repair -- an envelope that
    #     NAMES a route and points it at the pre-#445 pusher in the shared tree, which writes
    #     the legacy receipt and lands nothing. The predicate is therefore TWO legs, and the
    #     second is the discriminating one: (a) a route is PRESENT, and (b) its target
    #     RESOLVES at `origin/main`. An EXECUTED path out of the shared tree is a violation; a
    #     `git ... show origin/main:<path>` READ is not, and that is what keeps
    #     `factory-publish` GREEN by construction -- it fetches the pusher from `origin/main`
    #     at run time and declares `receipt_subject: none`.
    #
    #     PURE over a LIST of cron rows, and it must stay so: the rows live in the harness
    #     `cron_jobs` table while the mechanical suite runs offline against a tree, so a gate
    #     that read that table would RED in every bootstrapped factory that has no such table
    #     (#68's class, measured on the gate this one mirrors). Its POPULATION is the rows
    #     that declare a subject other than `none`, and it PRINTS that population, so an empty
    #     run is never the same output as a clean one (#116's class).
    #
    #     The live arm reconciles against `docs/landing-route-debt.json`, and that
    #     reconciliation is what makes it a gate rather than a report: an UNDECLARED violation
    #     is a new instance of the class and REDs, and a DECLARED entry that no longer
    #     reproduces REDs as stale, so a repaired envelope must be struck from the file in the
    #     same change that repairs it. The TEMPLATE half ships the `.example.json` skeleton and
    #     no live table, so a bootstrapped factory starts with zero declarations -- a clean
    #     file, not an excused one.
    if (repo_root / "tests/test_cron_landing_route.py").is_file():
        gates_to_run.append(
            [sys.executable, "-m", "pytest", "tests/test_cron_landing_route.py"]
        )

    # 91. the binding-sync leg (board #503, ordered by the ruling on #502). The tree that
    #     serves a profile's law binding is a SHARED WORKING TREE that nothing fetches into
    #     and nothing checks out, so its currency was owned by nobody: measured
    #     2026-10-17T00:58Z, HEAD `a0ba409b` against `origin/main` `65d954fe`, the loaded
    #     `state.md` at `8d354b69d8ac` against `a93fe1d4600f`, its own ledger at 2657 rows
    #     against 3469 -- and two crons resolve their REPO from `__file__`, so both computed
    #     against a stale ledger. `tools/sync_binding.py` is the mechanism, and its REFUSAL
    #     is the point: the hand reconciliation of 2026-10-17 was safe because a human read
    #     the 192 displaced paths, and a cron that reset automatically would have destroyed
    #     them silently. So `--ff-only` is the only move the tool may make, and this gate
    #     proves the refusal fires on a local-only commit and on a dirty path before it
    #     proves the move works.
    #
    #     PURE over a FACTS dict, which is what lets it ship: every branch of the predicate
    #     is probed with a synthetic dict, and the one leg that needs a repository builds its
    #     own under a temp directory, so the copy passes in a bootstrapped factory that has
    #     no binding declared. The refusal probe carries a DISCRIMINATING PAIR -- the same
    #     facts minus `local_only` must flip to fast-forward -- so a predicate that refused
    #     everything cannot pass it (rule 6). SCOPE BOUND, stated in the gate: it proves the
    #     TOOL, never the CRON that invokes it, because the job lives in the harness
    #     `cron_jobs` table and a suite that read that table would RED in every factory
    #     without one (#68's class).
    if (repo_root / "tests/test_binding_sync.py").is_file():
        gates_to_run.append(
            [sys.executable, "-m", "pytest", "tests/test_binding_sync.py"]
        )

    # 92. the branch-occupancy leg (#504). The worktree census has parsed every tree's
    #     `branch` since it was written and NO leg read it, so two trees on one branch was
    #     invisible to every check -- and it does not stay invisible in its EFFECT: when the
    #     second tree commits, the branch ref moves and the SHARED tree's HEAD re-points
    #     under an index that never moved, so a published ledger row renders as a staged
    #     DELETION in a tree that lost nothing. Measured 2026-10-17: `/tmp/af-487` and
    #     `/root/agent-factories` both held `main`, and the shared tree showed rows 3484/
    #     3485/3486 as deleted three times running.
    #
    #     The leg is REPORT-ONLY (`removes: no`) and structurally asserted to be so: it must
    #     not import `subprocess` and must not carry a write verb, because the remedy -- a
    #     worktree detached off the branch -- is a decision about someone else's tree, and
    #     rules 22/23 make that a human read, never an automatic one. The gate carries a
    #     POSITIVE CONTROL (a synthetic census with two trees on one branch must read
    #     VIOLATION) beside its DISCRIMINATING PAIR (the same census minus one tree must read
    #     clean), because a leg that never fires is a shell and a leg that fires on
    #     everything is noise (rule 6/7).
    if (repo_root / "tests/test_hygiene_branch_occupancy.py").is_file():
        gates_to_run.append(
            [sys.executable, "-m", "pytest", "tests/test_hygiene_branch_occupancy.py"]
        )

    # 93. the factory-scope leg (#312). `session_to_role` read EVERY factory fragment and
    #     returned the first lane whose resolved session matched, as a bare role string, so
    #     membership (`actor` is a known role) and authorization both passed for a FOREIGN
    #     lane whose role name collided. Role names collide by design across this fleet: `hq`
    #     is declared by all six factories, `triage` by four, `worker` by three. Measured on
    #     the live fleet before the fix, 20 of the 33 resolvable sessions belonged to other
    #     factories and every one inherited a meta role.
    #
    #     The arm that makes this a GATE rather than a comment is its DISCRIMINATING PAIR:
    #     the same matches grant under an unplaceable tree and are refused under the real
    #     slug, so the SCOPING is what refuses -- a resolver that refused everything would
    #     pass every refusal arm without it. It also drives the issue's own reproduction end
    #     to end (a foreign session appending to a throwaway ledger must write ZERO bytes)
    #     beside a POSITIVE CONTROL (an own-factory lane on the same seam must still write),
    #     and asserts the resolver still CALLS the predicate, so a revert reds here.
    if (repo_root / "tests/test_ledger_factory_scope.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_ledger_factory_scope.py"])

    # 94. the duty-receipt exemption table's READER (#506). `docs/duty-receipt-exemptions.json`
    #     is the ONE lawful silence in the duty-receipt leg -- a cron job whose prompt carries
    #     no `receipt_subject:` is a PROBLEM since #506 unless the job is named here with a
    #     reason. The table is factory DATA: it ships empty and each factory fills its own, so
    #     it belongs to the class `tests/gate_registry.py` holds to two directions -- a table
    #     no gate declares is an ORPHAN (an exit whose reader is unregistered), and a gate
    #     that declares one must name it in its own source. This gate IS that registration.
    #
    #     It does not re-parse the store: `one field, one reader` (the skill's one-reader rule) means the tool's
    #     own `receipt_declaration_exemptions()` decides what the file MEANS, and the gate asks
    #     it -- then adds the strictness the reader deliberately does not carry, because the
    #     reader must tolerate a reason-less entry (a half-written store must excuse nothing
    #     rather than red the box) while an exemption nobody explained belongs to nobody.
    #     SIX probes carry the arms: absence is the empty state and NOT a defect, an
    #     unparseable store and a store with no `exempt` list and an entry naming no job are
    #     each a named problem, a well-formed entry IS honoured (the discriminating arm: a
    #     predicate that reds every store cannot pass it), and the reader's own tolerance is
    #     pinned so it cannot become policy by accident. The population prints in BOTH states,
    #     so a clean zero is never shaped like an unrun gate. Script-form, and it carries NO
    #     `registry/gates.json` budget entry -- a budget value is the process owner's (n=574
    #     PART 5), so it runs on the declared default and the audit prints that it did.
    if (repo_root / "tests/test_duty_receipt_exemptions.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_duty_receipt_exemptions.py"])

    # 95. the ledger REF-ROLE gate (#330, ruled at n=3362). `tools/ledger.py` validates a
    #     `row:` pointer for EXISTENCE only — numeric and at most the current max `n` — so a
    #     number composed from a stale read passes the write path while naming a DIFFERENT
    #     row, and a reader who follows it lands on another lane's event and reads a green.
    #     #330's own instance: the Triage 2026-10-05T12 patrol receipt carried eight refs six
    #     low, every one resolving to the Worker lane's close rows.
    #
    #     The predicate is the ROLE MATCH, chosen BY MEASUREMENT over two alternatives
    #     (ruling n=3362 section 2): "the ref's subject is claimed in the receipt's detail"
    #     passes all eight refs of the instance and would red 68 of 657 row-refs, while "the
    #     noun the detail asserts for a ref is that row's EVENT" bites the instance and its
    #     siblings at 12 of 288. So the leg judges `intake` / `dispatch` / `close` assertions
    #     and this gate is its arm set: the bite, the MATCHING silence that makes the bite
    #     discriminating, the compound label that asserts neither role (a measured false
    #     positive), the roles outside the ruling's declared scope, and the exemption store's
    #     three states — absent is the shipped empty state, declared prints its reason, and
    #     STALE is a problem, because a store that has rotted into a rubber stamp must be
    #     visible on the round it rots.
    #
    #     Script-form, and it carries NO `registry/gates.json` budget entry -- a budget value
    #     is the process owner's (n=574 PART 5), so it runs on the declared default and the
    #     audit prints that it did.
    if (repo_root / "tests/test_ledger_ref_roles.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_ledger_ref_roles.py"])

    # 97. the WAKE-DUTY gate (#612, ruled n=4743). `duty-receipt` judged only the rows THIS
    #     factory declares, so the 31 unattributed rows — every member factory's thin wake —
    #     were asked by nothing: `miidas-hq-daily-trigger` ran `success` at 2026-11-03
    #     09:00:31Z and its target factory appended NOTHING that day, and no leg read the
    #     difference. The leg now reads each thin wake's OWN declared store, and this gate
    #     proves it can tell the incident from a round that left work behind — the pair
    #     differs in ONE ledger row, so the verdict is a function of the store rather than of
    #     the fixture. Two mutant arms neuter the absence write and the three-bucket reader
    #     in turn, because a gate that cannot fail is decoration.
    #     PYTEST form, not script form: the file is written as pytest arms (module-level
    #     `test_*` functions, fixtures, `monkeypatch`), so `python3 <file>` would exit 0
    #     having asserted NOTHING -- a gate whose only exits are barred. The arms are the
    #     verdict, and pytest is what runs them.
    if (repo_root / "tests/test_patrol_wake_duty.py").is_file():
        gates_to_run.append(
            [sys.executable, "-m", "pytest", "-q", "tests/test_patrol_wake_duty.py"]
        )

    # 98. the DECLARED-MODE gate (#615, ruled n=4745). An entry that declares ITSELF bimodal
    #     in its own note must never be re-derived from a single sample of a mode that note
    #     does not name — the live `tests/test_ledger_no_shrink.py` entry said so in prose and
    #     the re-derivation leg could not read it (grep for `basis_note` in
    #     tools/gate_budget_rederive.py returned ZERO hits), so a warm sample collapsed
    #     550.91 -> 9.19 and killed every cold run with NO VERDICT. The gate drives a
    #     fixture manifest under a temp dir and a mutant arm reproduces that exact collapse,
    #     because a hold nobody can un-hold proves nothing. SCRIPT form: the file's arms run
    #     from `main()` and print their PASS lines. Its subject tool is live-only, so the
    #     test does not ship and this block is skipped in a bootstrapped factory.
    if (repo_root / "tests/test_gate_budget_declared_mode.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_gate_budget_declared_mode.py"])

    # 99. the RECOVERY-OBSERVATION gate (#617, filed by HQ on 2026-11-05). A row written to
    #     make an already-completed round VISIBLE to the duty-receipt leg was itself counted
    #     as a latency observation: `n=4781`'s own timestamp entered as 80.33 h, taking
    #     `factory-hq-pacemaker`'s measured max from 18.97 h to 80.33 h, its residual from
    #     75.87 h to 321.31 h, and — because that window then excused BOTH of the job's rounds
    #     — leaving the job with no round to judge at all. The two questions are different and
    #     only the second is this function's: the row must STILL pair its round, and must
    #     never enter the observations. The gate drives the leg's own injections, so both
    #     arms differ in ONE substring of ONE detail, and a mutant arm strips the exclusion
    #     to prove the incident's own figure returns — a gate that cannot fail is decoration.
    #     PYTEST form: the arms are module-level `test_*` functions, so `python3 <file>` would
    #     exit 0 having asserted NOTHING. Ships with its TEMPLATE pair.
    if (repo_root / "tests/test_duty_residual_recovery.py").is_file():
        gates_to_run.append(
            [sys.executable, "-m", "pytest", "-q", "tests/test_duty_residual_recovery.py"]
        )


    # 100. the DUTY-GOAL-STEM gate (#618, filed by HQ on 2026-11-05). A woken lane reads TWO
    #      texts: the job's `prompt` and, when `set_goal` is truthy, the goal rendered from
    #      `goal_template`. The duty stem is declared in the PROMPT, and NOTHING checked that
    #      it reached the goal text — so `factory-hq-pacemaker` declared `receipt_subject:
    #      hq-cycle` while its goal named `#253`; the goal is the text the lane steers by, the
    #      receipt went out under an identifier the stem predicate cannot pair, and the round
    #      read MISSING for a duty that HAD been done. The prompt half is TAUTOLOGICAL (the
    #      stem is read out of the prompt), so every finding arm removes the stem from the
    #      GOAL and leaves the prompt untouched, and the coverage prints
    #      `prompt_surface_tautological` so that half can never be read as diligence.
    #      PYTEST form: the arms are module-level `test_*` functions, so `python3 <file>`
    #      would exit 0 having asserted NOTHING. Ships with its TEMPLATE pair.
    if (repo_root / "tests/test_duty_goal_stem.py").is_file():
        gates_to_run.append(
            [sys.executable, "-m", "pytest", "-q", "tests/test_duty_goal_stem.py"]
        )

    # 101. the FIRE-PAIRING gate (#621, filed by HQ on 2026-11-06). `duty_residual_for` loops
    #      over FIRES but matched receipts at ROUND (`YYYY-MM-DD`) granularity, then took the
    #      round's NEWEST row as the answer to every fire that date. A stem+date subject is
    #      shared by every fire of the day, so the day's EARLIEST fire was charged with the
    #      day's LATEST receipt: measured on `factory-triage-patrol`, a fire at `00:00:35Z`
    #      that its own receipt answered in ten minutes was charged 22.60 h, which inflated
    #      the job's measured max and its derived residual (48.67 h -> 90.39 h) — a 1.86x
    #      magnitude error on a REAL alarm, not a manufactured one. #217's NEWEST-GOVERNS is
    #      not the rule here and is deliberately untouched: it decides the VERDICT in
    #      `duty_receipt_leg` (a round may fail at T and complete at T+n), and no supersession
    #      can move an instant that has already happened. The mutant arm restores the
    #      round-newest rule and the incident's own 22.60 h must reappear, so the green is
    #      attributable to the pairing and nothing else.
    #      PYTEST form: the arms are module-level `test_*` functions, so `python3 <file>`
    #      would exit 0 having asserted NOTHING. Ships with its TEMPLATE pair.
    if (repo_root / "tests/test_duty_fire_pairing.py").is_file():
        gates_to_run.append(
            [sys.executable, "-m", "pytest", "-q", "tests/test_duty_fire_pairing.py"]
        )

    # 96. the CRITERION-PATH EXEMPTION gate (#507). The `criterion-paths` leg resolves every
    #     path a board item's criteria NAME — in the issue BODY and in the RULING COMMENT —
    #     against the COMMITTED tree, and reds each name that resolves to nothing. It could
    #     not tell a MISSING file from a DELIBERATELY UNSHIPPED one, so a correct criterion
    #     naming `docs/hygiene-protected.json` — factory data that `skills/meta-factory/
    #     SKILL.md:414` says never ships — read as a defect. Ruling n=2693 had already
    #     returned that half of #422 as NOT UPHELD, which settled the declaration and left
    #     the predicate as the thing to repair; n=3539 fixed its shape.
    #
    #     THE ARMS, and why this one is a control problem rather than a happy-path test. The
    #     discriminating arm bites BOTH WAYS in a single run: an entry excuses its path and
    #     prints its authority, while a path absent because its work is BLOCKED
    #     (`TEMPLATE/tests/test_audit_cadence.py`, blocked on the owner design gate) STILL
    #     reds with the store in place — a gate that only proved the exempt case would pass
    #     on a leg that reports nothing at all. The store's three failure states are named
    #     (no `authority`, no `reason`, a duplicate), an entry matching NO live absence is an
    #     ERROR because retired debt must not sit here looking live, an unparseable store
    #     fails CLOSED, and an absent store is the shipped empty state of a new factory. The
    #     live arm reconciles this factory's own store against its own committed tree, so an
    #     entry that stops describing the tree reds the AUDIT and not only the patrol.
    #
    #     Script-form, and it carries NO `registry/gates.json` budget entry -- a budget value
    #     is the process owner's (n=574 PART 5), so it runs on the declared default and the
    #     audit prints that it did.
    if (repo_root / "tests/test_criterion_path_exemptions.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_criterion_path_exemptions.py"])

    # 97. the SCORE ARTIFACT CITATION gate (#566, ruled at n=4320). Every backticked hex
    #     token in an in-scope round artifact must name a commit REACHABLE FROM HEAD. The
    #     class is structural, not careless: an artifact is written BEFORE the push, and the
    #     catch-up rebase (`git rebase --committer-date-is-author-date origin/main`) rewrites
    #     every sha the round created, so a sha recorded at write time is dead by
    #     construction. It reproduced twice -- `ea7f357d` on one round, then `48244053` and
    #     `686aae47` on the next -- before anything asserted the property.
    #
    #     THE PREDICATE IS RESOLUTION, NEVER SHAPE, and the discriminator is a live
    #     near-miss: `48244053` is ALL DIGITS, so the obvious "skip all-digit tokens, they
    #     are not shas" filter discards the exact defect the gate exists to catch. A probe
    #     holds that arm open.
    #
    #     THE ESCAPES ARE DECLARED, NEVER INFERRED (n=4320). A foreign repository's commit, a
    #     pre-rebase name recorded as the withdrawn value, and a non-commit identifier are
    #     all, to a resolver, indistinguishable from a typo -- so a gate that guessed would
    #     either pass typos or red on correct artifacts, which is worse than no gate. The
    #     class is written on the citation (`foreign:<owner/repo>`, `pre-rebase:`,
    #     `non-commit:`) and the marker must sit on the token's OWN line, so one declaration
    #     cannot exempt a file's citations below it. Over-declaration is never a finding, the
    #     same one-directional rule the trigger map follows (#567, #568).
    #
    #     The boundary is FACTORY DATA in `docs/ledger-invariants.json`
    #     (`score_artifact_citations`), never a literal in the file: this gate is a declared
    #     byte pair, so a date typed here would ship to every member and be read against the
    #     MEMBER's scores directory. Pre-boundary artifacts print as `excused:` with their
    #     count on every run and are never backfilled.
    #
    #     PYTEST-form, because the file carries module-level `def test_*` probes: a
    #     script runner over a pytest-shaped target is the mismatch direction 5 of
    #     `tests/test_gate_registration.py` names, and the probes are meant to be collected
    #     one per arm rather than driven by a hand-rolled loop. It carries NO
    #     `registry/gates.json` budget entry -- a budget value is the process owner's
    #     (n=574 PART 5), so it runs on the declared default and the audit prints that it did.
    if (repo_root / "tests/test_score_artifact_citations.py").is_file():
        gates_to_run.append(
            [sys.executable, "-m", "pytest", "tests/test_score_artifact_citations.py"]
        )

    # tests/test_gate_direct_invocation.py -- issue #542, ruling n=4071. THE MECHANISM IT
    # GUARDS: `python3 tests/<name>.py` on a file with no `__main__` block imports the module
    # and runs NO test, reporting rc=0 with zero bytes of output -- a shape indistinguishable
    # from a pass to every reader, log and lane that pipes it. Measured at three wrong
    # diagnoses in one night on `tests/test_hygiene_placement.py`, which was RED and correct
    # on main while the script form reported it green three times.
    #
    #     It walks `tests/test_*.py` and parses each with `ast`, requiring a module-level
    #     `if __name__ == "__main__":` whose body CALLS something. Both halves are
    #     load-bearing: a substring check passes a COMMENTED-OUT trailer, and a body of `pass`
    #     satisfies "has a block" while executing nothing. Population: every root gate; the
    #     TEMPLATE twins are held byte-identical by tests/test_template_sync.py, so a drifted
    #     twin reds there rather than here.
    #
    #     Script-form, and it carries NO `registry/gates.json` budget entry -- a budget value
    #     is the measurement duty's under the one-writer rule in skills/meta-factory/state.md,
    #     so it
    #     runs on the declared default and the audit prints that it did.
    if (repo_root / "tests/test_gate_direct_invocation.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_gate_direct_invocation.py"])

    # tests/test_gate_entry_point_equivalence.py -- issue #492, ruling n=3426. THE MECHANISM IT
    # GUARDS: a gate module's SCRIPT invocation and the argv this audit appends for it must
    # agree on `rc` for the same tree. #475 found the instance -- `main()` reached 2 of 3 legs,
    # so `python3 tests/test_score_artifact_sections.py` read rc=0 over a population that
    # excluded `harness_binding_leg` while the registered form read rc=1 on the same bytes --
    # and closed it PER-MODULE; nothing detected the next module to grow the split.
    #
    #     An `rc` comparison alone is VACUOUS on a green tree (both forms return 0), so a
    #     STATIC leg runs first and reds on the #475 shape while every gate is green: a
    #     `pytest.main` carrying a selector, or direct calls to a STRICT subset of the module's
    #     tests, is a SUBSET and fails whether or not the two agree today. The residual
    #     `main()`-routed population is MEASURED under both invocations, and a form over budget
    #     is UNMEASURED rather than agreeing. The 56 script-mode modules are IDENTICAL-COMMAND
    #     (the registered argv IS the script command) and the 30 full-file ones run the same
    #     population by construction, so running their pairs would compare a command with
    #     itself; the population is PRINTED beside the verdict so a green reads as a scope.
    #
    #     Script-form, and it carries its OWN `registry/gates.json` budget entry (262.03 s at
    #     65.32 s measured): its runtime is far above the default's basis, so leaving it
    #     undeclared would drag the default's derivation up for every other fall-through gate.
    if (repo_root / "tests/test_gate_entry_point_equivalence.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_gate_entry_point_equivalence.py"])

    # 102. the AUDIT-SCOPE gate (#600, ruled n=4645 shape 2). THE MECHANISM IT GUARDS: the
    # per-run memory ceiling on an audit tree. `systemd-run --scope -p MemoryMax=` bounds ONE
    # tree's aggregate RSS; the ruling REFUSED a shared host lock (shape 1) and REFUTED raising
    # the ceiling, so the scope is the whole remedy. The defect it closes is not a missing
    # feature but DEAD CODE: `ensure_scoped` was defined and never called, so the ceiling
    # existed on paper while every tree ran unbounded -- one grep hit, its own `def`. A gate
    # that only asserts the constant exists would have been green through all of it, which is
    # why the load-bearing arm is a WIRING arm: `main()` must CALL it, and before
    # `acquire_run_lock` (a tree that takes the lock then refuses to start leaves the lock
    # held). Its MUTANT ARM deletes that call from a copy of the module and requires the arm
    # to red; its POSITIVE CONTROL runs a real single tree to completion under `--no-scope`,
    # so green is never a green over nothing (#116). `--no-scope` is a documented diagnostic
    # escape and must stay REGISTERED in the parser, or the control itself exits 2.
    #
    #     Script-form via `pytest`, and it is hermetic: every arm drives a synthetic argv and a
    #     temp module copy, so it reads no live box, no cgroup and no board.
    if (repo_root / "tests/test_audit_scope.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_audit_scope.py"])

    # 103. the WRITE-BOUNDARY gate (#561, ruled n=4279). THE MECHANISM IT GUARDS: ONE LANE,
    # ONE REPO. Every leg before it asked whether a DECLARED unit was moving -- claimed,
    # closed, stalled, woken -- and none asked WHO was writing this tree. Measured
    # 2026-10-26T01:15-01:22Z: a member factory's lane (InferHub Watch HQ, chat
    # -1004379632866 thread 2) issued `edit_file` against THIS repo's
    # `tools/patrol_host_state.py` and its test pair, for this factory's board item #550 --
    # which this factory had already dispatched to its own Worker lane. The only gate that
    # fired was a SKILL-LOADING check, and that check is satisfied by loading the skill: it
    # is blind to `bash`, which that session ran 177 times. The missing artifact was
    # OWNERSHIP, and the new leg reads it from the declaration that already exists (the
    # `lanes` block plus the fleet chat) rather than adding a second one.
    #     PYTEST form, not script form: the file is written as module-level `test_*` arms, so
    #     `python3 <file>` would exit 0 having asserted NOTHING. It is hermetic -- the event
    #     reader, the binding reader and the fragment reader are all INJECTED, so it reads no
    #     live daemon log, no live session store and no box-local fixture, and it passes in a
    #     bootstrapped factory exactly as it does here. Ships with its TEMPLATE pair.
    if (repo_root / "tests/test_patrol_write_boundary.py").is_file():
        gates_to_run.append(
            [sys.executable, "-m", "pytest", "-q", "tests/test_patrol_write_boundary.py"]
        )

    # Mechanical gate: board #640 -- the patrol fixture module built SEVEN directories at
    # import time with module-level mkdtemp() calls, one leaked copy per importing process,
    # permanent; the seventh used a BARE mkdtemp() with no prefix, so a prefix-keyed sweep
    # counted it as clean. The fixture module is now lazy (dirs are created on first
    # attribute read) and owned by TemporaryDirectory, and THIS gate is the contract: in a
    # private TMPDIR a child imports the module and counts what it created ALIVE, and the
    # parent counts what survives exit DEAD -- each half carried by a control or mutant that
    # can see its own failure class (a neutered cache, a no-op-cleanup temp). Counts are
    # taken while the child lives because its own finalizers clean at shutdown: an
    # after-exit-only count reads a clean module as leaking and a leaking one as clean.
    # Hermetic: no live log, no session store, no box-local fixture. Ships with its
    # TEMPLATE pair.
    if (repo_root / "tests/test_fixture_lifetime.py").is_file():
        gates_to_run.append(
            [sys.executable, "-m", "pytest", "-q", "tests/test_fixture_lifetime.py"]
        )

    # Mechanical gate: board #563 -- a residual bucket one factory cannot attribute was
    # printed as "unattributed", a BOX-WIDE claim, at three sites. The arms drive the
    # split and the sentence, and a control REDS on the old sentence at each site, so a
    # factory carrying the print sites cannot silently regain the claim.
    #     PYTEST form, not script form: module-level `test_*` arms, so `python3 <file>`
    #     would exit 0 having asserted NOTHING. Hermetic -- the owner resolver is injected,
    #     so no arm is decided by this box's live cron rows or registry manifest.
    if (repo_root / "tests/test_patrol_unattributed_scope.py").is_file():
        gates_to_run.append(
            [sys.executable, "-m", "pytest", "-q", "tests/test_patrol_unattributed_scope.py"]
        )

    # Mechanical gate: board #641 (ruling n=5018) -- a derived runner's no-verdict KILL
    # died in a /tmp log: no durable row, so a killed gate could never accumulate the
    # two-round streak --probe needs, and a kill was indistinguishable from silence. The
    # runner now records one subprocess-ledger row per KILL (cause as a countable field
    # from the runner's own vocabulary; refusals are not kills and record nothing), and
    # tools/gate_budget_rederive.py reads that store STRICTLY read-only -- a test-asserted
    # property, because the streak must stay fed only by the audit's own payload (n=5018).
    #     REPO-SIDE by construction: gate_budget_rederive.py is not kit-shipped, so the
    #     test has no TEMPLATE pair and this guard is what states the skip in a
    #     bootstrapped tree. PYTEST form -- module-level test_* arms.
    if (repo_root / "tests/test_gate_select_kill_rows.py").is_file():
        gates_to_run.append(
            [sys.executable, "-m", "pytest", "-q", "tests/test_gate_select_kill_rows.py"]
        )

    # Mechanical gate: board #324 (ruled n=5171/n=5172) -- `check_cadence_integrity` selected
    # the newest `run`/`score` row of ANY kind, so on 2026-11-18 a patrol-park row (n=5170,
    # 31.7 h) answered for a self-audit last stamped `2026-10-03T02:59:00Z` (n=2027, 46.23 d).
    # The verdict was RED either way; the FIGURE was the defect, because it described a
    # different process than the one it named. The leg now selects its own population and
    # PRINTS it (`examined of scanned`), so a zero-examined read cannot render as clean.
    #     SCRIPT form, not pytest: the probes are `probe_*` functions called from `main()`, and
    #     the file exits 1 on any failure -- `python3 <file>` runs them.
    #     Hermetic: synthetic ledgers under a temp directory, no live board, no fleet manifest,
    #     no box-local fixture. Ships with its TEMPLATE pair.
    if (repo_root / "tests/test_audit_cadence.py").is_file():
        gates_to_run.append([sys.executable, "tests/test_audit_cadence.py"])

    # tests/test_gate_child_budget.py -- issue #651, ruling this turn. THE MECHANISM IT
    # GUARDS: a gate's declared worst case must sit strictly inside its own wall --
    # `sum(child timeouts) < budget_sec`. The bound is the SUM and never a per-site value,
    # because the regime that produced the censored run is one where several children crawl
    # at once. tests/test_fixture_lifetime.py carried 1980.0 s of child timeouts against a
    # 249.99 s wall (7.9203x), so NO child timeout could fire before the wall censored the
    # gate: a hung child produced no verdict at all, and the gate's own comment claimed the
    # opposite. Every literal looked defensible on its own; nothing read their sum.
    #     PYTEST form, not script: the arms are `test_*` functions, so pytest collects them.
    #     Hermetic: a synthetic module under a temp directory plus the tree's own declared
    #     manifest -- no live board, no fleet manifest, no box-local fixture. Ships with its
    #     TEMPLATE pair.
    if (repo_root / "tests/test_gate_child_budget.py").is_file():
        gates_to_run.append([sys.executable, "-m", "pytest", "tests/test_gate_child_budget.py"])

    return gates_to_run


def execute_mechanical_gates(repo_root: Path) -> tuple[list[dict[str, Any]], GateBudgets]:
    """Execute all discovered mechanical gates, and return the budgets they resolved against.

    The budgets come back WITH the results because the manifest's declared revisions are
    swept as they are read (#125, ruling n=786), and that sweep's account has to reach a
    printer. Returning it here costs one tuple and keeps the read at ONE call site: a
    second `load_gate_budgets()` in `main()` would re-read a file that may have changed
    under it, so the caps and the sweep could describe two different manifests.
    """
    gates_to_run = registered_gates(repo_root)

    # The budgets are read ONCE for the whole suite and resolved PER GATE. A gate
    # with no manifest entry is NOT an error -- it runs on the declared default, and
    # `budget_source` is what lets the audit PRINT which gates used it: a declared
    # default with a printed population is not an exempt-by-silence surface, while
    # an unprinted fallback is (#94, ruling n=744). A manifest that EXISTS and
    # cannot be read does NOT fall back -- it raises, because defaulting over an
    # unreadable budget set would silently re-cap every gate in the tree.
    budgets = load_gate_budgets()

    results = []
    for cmd in gates_to_run:
        key = gate_key_for_cmd(cmd, repo_root)
        budget_sec, source = budgets.resolve(key)
        # WHAT THE CAP IS, in words, so it can be printed BESIDE a kill (#629 condition 2).
        # A reader who sees `killed at its budget` cannot tell whether that budget was
        # DECLARED for this gate or was the fleet default, and the two mean opposite things:
        # a declared wall is a measurement of this gate, a default is a cap nobody measured
        # for it. The origin is therefore stated at the point the cap is resolved and
        # travels with the record, instead of being INFERRED later from `exit 124` -- the
        # kill code says the gate was stopped, never why at that number.
        source_label = (
            f"declared for this gate in {gates_manifest_path()}"
            if source == "declared"
            else f"NOT declared for this gate — {budgets.default_source}"
        )
        result = run_gate(cmd, repo_root, budget_sec, source_label)
        result["gate_key"] = key
        result["budget_sec"] = budget_sec
        result["budget_source"] = source
        result["budget_source_label"] = source_label
        results.append(result)
    return results, budgets


def check_cadence_integrity(ledger_path: Path) -> dict[str, Any]:
    """Check whether the INTERNAL SELF-AUDIT ran according to its declared schedule.

    THE POPULATION WAS THE DEFECT (#324 Leg B). This used to take the newest `run`/`score`
    row of ANY kind, so a patrol or a survey stamped hours ago was read as this audit's own
    cadence: on 2026-11-18 it returned `hours_since_last_run 31.7` from a patrol-park row
    (n=5170) while the last real self-audit was n=2027 at 2026-10-03T02:59:00Z -- 46.23
    days earlier. The number was right and the process it described was the wrong one, so
    the verdict was red for a reason that was not the reason. It now selects on the
    self-audit SUBJECT through the one boundary-checked predicate, in both lawful forms.

    TWO COUNTS TRAVEL WITH THE VERDICT, because a zero must not pass as clean: `examined`
    (self-audit rows found) sits beside `population` (run/score rows scanned), and both are
    PRINTED by every surface that renders this. A ledger carrying no self-audit row is not
    "cadence held" -- it is the duty never having been stamped, which is precisely what
    this check exists to report, so it returns `cadence_held: False` with its reason named
    rather than the vacuous green it used to return.
    """
    if not ledger_path.is_file():
        return {
            "cadence_held": False,
            "hours_since_last_run": None,
            "last_run_ts": None,
            "examined": 0,
            "population": 0,
            "reason": f"no ledger at {ledger_path}",
        }

    now = datetime.datetime.now(datetime.timezone.utc)
    last_dt = None
    last_ts = None
    examined = 0
    population = 0
    with open(ledger_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                data = json.loads(line)
            except Exception:
                continue
            if data.get("event") not in ("run", "score"):
                continue
            population += 1
            if not self_audit_subject_matches(data.get("subject")):
                continue
            examined += 1
            ts = data.get("ts")
            if not ts:
                continue
            try:
                t_row = datetime.datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
            except Exception:
                continue
            # NEWEST BY PARSED INSTANT, never by file order or string compare: the ledger is
            # append-only, so file order happens to agree today, but a row stamped with a
            # different offset would sort wrongly as text. Parse first, compare second.
            if last_dt is None or t_row > last_dt:
                last_dt, last_ts = t_row, ts

    if last_dt is None:
        return {
            "cadence_held": False,
            "hours_since_last_run": None,
            "last_run_ts": None,
            "examined": examined,
            "population": population,
            "reason": (
                f"no internal self-audit row among {population} run/score row(s) scanned"
            ),
        }

    hours_diff = (now - last_dt).total_seconds() / 3600.0
    return {
        "cadence_held": hours_diff <= CADENCE_WINDOW_HOURS,
        "hours_since_last_run": round(hours_diff, 1),
        "last_run_ts": last_ts,
        "examined": examined,
        "population": population,
        "window_hours": CADENCE_WINDOW_HOURS,
    }


def format_cadence_population(cadence_stats: dict[str, Any]) -> str:
    """The cadence verdict's own population, so a clean read is never a read that found nothing.

    Clause 5's shape applied to this check (#324 Leg B): `examined=N of M run/score row(s)`
    travels with the verdict. A zero-examined population states its REASON rather than a
    bare `0 of 0`, because the two are different facts — one is a broken selector, the
    other is a duty never stamped — and neither may render as the same output.
    """
    examined = int(cadence_stats.get("examined") or 0)
    population = int(cadence_stats.get("population") or 0)
    reason = cadence_stats.get("reason")
    if examined:
        return f"self-audit rows: {examined} of {population} run/score row(s) scanned"
    if reason:
        return f"self-audit rows: 0 of {population} run/score row(s) scanned ({reason})"
    return f"self-audit rows: 0 of {population} run/score row(s) scanned"


def format_report_markdown(
    date_str: str,
    ledger_read_at: str,
    ledger_stats: dict[str, Any],
    rework_stats: dict[str, Any],
    cadence_stats: dict[str, Any],
    gate_results: list[dict[str, Any]],
    intake_stats: dict[str, Any] | None = None,
) -> str:
    """Format the full audit into markdown document.

    `intake_stats` is OPTIONAL and defaults to the NOT RUN shape, for two reasons. A caller
    that renders a report without having taken the measurement (the killed-gate probe in
    `tests/test_gate_registration.py` is one) must not be handed a fabricated `0 of 0`, which
    is a zero the reader cannot tell from a clean register; and a member tree that carries no
    register at all renders the SAME row with its reason, so the absence is visible in the
    artifact rather than silently dropped (#271, ruling 2026-10-02T18:21:56Z).
    """
    intake_stats = intake_stats or {}
    if intake_stats.get("status") == "measured":
        intake_cell = (
            f"`{intake_stats.get('declined', 0)} of {intake_stats.get('answered', 0)}`"
        )
        intake_note = (
            f"measured over a {intake_stats.get('window_days', 0):g}d window "
            f"({round(intake_stats.get('share', 0.0) * 100, 1)}%) — owner answers whose text "
            f"declines the question as internal; a mis-routed question inflates the "
            f"human-gate metric by exactly this volume (#271)"
        )
    else:
        intake_cell = f"`{intake_stats.get('status', 'not_run').upper()}`"
        intake_note = (
            f"NOT RUN is not a zero — "
            f"{intake_stats.get('reason', 'the measurement was not taken')} (#271)"
        )
    all_passed = all(g["passed"] for g in gate_results)
    verdict = "PASSED" if all_passed and cadence_stats.get("cadence_held", True) else "FAILED"

    rows_read = ledger_stats.get("total_events", 0)
    lines = [
        f"# Operational Process Self-Audit — {date_str}",
        "",
        f"> **Verdict:** `{verdict}` · Process 3 (Internal Self-Audit)",
        "",
        f"> **Ledger read at:** `{ledger_read_at}` ({rows_read} events) — this artifact "
        f"describes the ledger AS OF THAT INSTANT, before this run's own row was appended. "
        f"It is a START-OF-RUN SNAPSHOT, not the ledger's state when you read it: the run "
        f"row this audit writes lands after the read, and concurrent lanes append "
        f"throughout the gate window (#142, ruling n=919).",
        "",
        "---",
        "",
        "## 1. Process Health & Delivery Telemetry",
        "",
        "| Metric | Value | Reference / Derivation |",
        "|---|---|---|",
        f"| **Total Ledger Events** | `{ledger_stats.get('total_events', 0)}` | Continuous ledger sequence |",
        f"| **Closed Tasks** | `{ledger_stats.get('closed_tasks', 0)}` | Distinct closed subjects; `{ledger_stats.get('close_events', 0)}` close rows ({ledger_stats.get('close_events', 0) - ledger_stats.get('closed_tasks', 0)} re-close of a re-opened subject) |",
        f"| **First-Pass Yield** | `{format_yield_rate(ledger_stats)}` | {format_yield_note(ledger_stats)} |",
        f"| **Rework Entries** | `{rework_stats.get('total_entries', 0)}` | Defect count recorded in rework.md |",
        f"| **Rework Declarations** | `{ledger_stats.get('close_rows_declaring_rework', 0)}/{ledger_stats.get('close_events', 0)}` ({round(ledger_stats.get('rework_declaration_rate', 0.0) * 100, 1)}%) | Close rows declaring a `rework=#N` or `rework=none` disposition — {format_rework_declaration_note(ledger_stats)} |",
        f"| **Rework Share** | `{round(rework_stats.get('rework_share', 0.0) * 100, 1)}%` | {rework_stats.get('total_entries', 0)} rework entries ÷ ({rework_stats.get('closed_subjects', 0)} closed subjects + {rework_stats.get('total_entries', 0)} rework entries) |",
        f"| **Rework per Close** | `{round(rework_stats.get('rework_per_close', 0.0) * 100, 1)}%` | {rework_stats.get('total_entries', 0)} rework entries ÷ {rework_stats.get('closed_subjects', 0)} closed subjects |",
        f"| **Change Fail Rate** | `{round(rework_stats.get('change_fail_rate', 0.0) * 100, 1)}%` | {rework_stats.get('change_fail_rate_numerator', 0)} closes that produced a rework entry ÷ {rework_stats.get('change_fail_rate_denominator', 0)} closed work units — **linkage coverage `{rework_stats.get('subject_coverage_numerator', 0)}/{rework_stats.get('subject_coverage_denominator', 0)}`** entries carry a determinate Subject ({round(rework_stats.get('subject_coverage', 0.0) * 100, 1)}%); read the rate only against this coverage |",
        f"| **Intake Declines** | {intake_cell} | {intake_note} |",
        f"| **Avg Task Lead Time** | `{ledger_stats.get('avg_lead_time_sec', 0.0)}s` | Mean intake→close duration over {len(ledger_stats.get('lead_times_sec', []))} sampled subjects |",
        f"| **Total Inference Cost** | `${ledger_stats.get('total_cost_usd', 0.0):.4f}` | Tracked cost across ledger task telemetry — summed from each row's canonical TRAILER only, by position and across every event (issue #90) |",
        f"| **Telemetry Outside the Trailer** | `{ledger_stats.get('out_of_trailer_count', 0)}` row(s) | {format_out_of_trailer_note(ledger_stats)} |",
        f"| **Avg Cost / Closed Task** | `{format_cost_usd(ledger_stats.get('avg_cost_per_closed_task_usd'))}` | ${ledger_stats.get('total_cost_usd', 0.0):.4f} total cost ÷ {ledger_stats.get('closed_subjects', 0)} distinct closed subjects |",
        f"| **Cost / Successful Task** | `{format_cost_usd(ledger_stats.get('cost_per_successful_task_usd'))}` | {format_cost_note(ledger_stats)} |",
        f"| **Total Tokens (In/Out)** | `{ledger_stats.get('total_tokens_in', 0)} / {ledger_stats.get('total_tokens_out', 0)}` | Cumulative prompt and completion tokens |",
        f"| **Cadence Status** | `{'HELD' if cadence_stats.get('cadence_held') else 'MISSED'}` | Last run: {cadence_stats.get('hours_since_last_run')}h ago · {format_cadence_population(cadence_stats)} |",
        "",
        "---",
        "",
        "## 2. Mechanical Gate Verification",
        "",
        "| Gate / Command | Outcome | Duration | Notes |",
        "|---|---|---|---|",
    ]

    for g in gate_results:
        # The same three states as the stdout print, and for a sharper reason: this
        # report is COMMITTED to `evidence/`, so a `FAIL` written here for a gate
        # that merely ran out of budget would be a durable false verdict (#94).
        status = "UNKNOWN" if g.get("unknown") else ("PASS" if g["passed"] else "FAIL")
        # The cause is read through the SAME helper as the stdout report, so the two
        # surfaces cannot disagree about which line states it (one field, one predicate).
        note = (g.get("note") or "").replace("|", "/")
        # The basis join, on the same row (#231): the committed report carries the same
        # co-located fact the stdout line does, through the same attached field.
        stale_mark = format_stale_basis_mark(g).strip()
        if stale_mark:
            note = f"{note} {stale_mark}" if note else stale_mark
        # `>=` on a killed gate: the rendered number is what a reader copies into a
        # manifest, and a cap rendered as a measurement is how a lower bound is promoted
        # to a base (#226).
        dur = f">={g['duration_sec']}" if g.get("duration_is_lower_bound") else f"{g['duration_sec']}"
        lines.append(f"| `{g['cmd']}` | `{status}` | `{dur}s` | {note} |")

    lines.extend([
        "",
        "---",
        "",
        "## 3. Calibration Spot-Check (Sampled Task)",
        "",
    ])

    sc = ledger_stats.get("spot_check")
    if sc:
        seq_ok = sc.get("sequence_intact")
        lines.extend([
            f"- **Sampled Subject:** `{sc.get('subject')}`",
            f"- **Intake Recorded:** `{'YES' if sc.get('intake_verified') else 'NO'}`",
            f"- **Claim Lock Recorded:** `{'YES' if sc.get('claim_verified') else 'NO'}`",
            f"- **Close Verified:** `{'YES' if sc.get('close_verified') else 'NO'}`",
            f"- **Sequence Integrity:** `{'VERIFIED' if seq_ok else 'BROKEN'}`",
        ])
    else:
        lines.append("*No closed tasks available to spot-check.*")

    lines.append("")
    return "\n".join(lines)


def main() -> int:
    # The run's own clock, taken FIRST so `duration=` covers the whole run — the gate suite
    # included — rather than the stamp step alone. It is read once, at the stamp site, and
    # rendered by `format_elapsed_seconds`; no other site may invent a duration (#276).
    started = time.monotonic()
    parser = argparse.ArgumentParser(description="Operational process audit runner.")
    parser.add_argument("--json", action="store_true", help="Output JSON results to stdout")
    parser.add_argument("--report", action="store_true", help="Write the dated report in evidence/scores/ AND record its telemetry run row")
    parser.add_argument("--output", type=str, default="", help="Custom report output path; diagnostic only: records no run row and does not satisfy the report step")
    parser.add_argument("--stamp", action="store_true", help="Record a run row only (no artifact; does not satisfy the report step)")
    parser.add_argument("--actor", type=str, default="hq", help="Actor role for ledger stamp (default: hq)")
    parser.add_argument(
        "--no-gates",
        action="store_true",
        help="Emit metrics only, skipping the mechanical gate suite (used by tests/test_audit_rates.py to avoid gate recursion). The verdict fields report null, never a green.",
    )
    parser.add_argument(
        "--wait",
        action="store_true",
        help="Block on the run lock instead of refusing. The default is a non-blocking refuse (exit 3), because a blocked caller is what leaves an orphan when its turn dies.",
    )
    # `--no-scope` is read by `ensure_scoped` straight off argv, but it MUST be registered
    # here: an unregistered flag makes argparse exit 2, so the escape hatch for the ceiling
    # would be unreachable exactly when a diagnostic run needs it (#600).
    parser.add_argument(
        "--no-scope",
        action="store_true",
        help="Do NOT re-exec this run under the host-wide memory ceiling (#600). Diagnostic use only: the run is then UNBOUNDED and states that on stderr rather than running silently unbounded.",
    )
    parser.add_argument(
        "--lock-path",
        metavar="PATH",
        default=None,
        help=(
            "Take the whole-run lock at PATH instead of the repository-wide one "
            "(#639). PRIVATE, for a NESTED run that is legitimately not contending: "
            "tests/test_shipped_audit_runs.py drives this tool from inside a gate run, "
            "so the outer run already holds the repo lock and the nested run would "
            "refuse forever, measuring nothing. Default is unchanged: run_lock_path(), "
            "the git COMMON dir, shared by every worktree (#597)."
        ),
    )
    args = parser.parse_args()

    # THE HOST-WIDE CEILING (#600, owner ruling n=4645 shape (2)). Ordered AFTER
    # `parse_args` because it reads argv and `--no-scope` must parse; ordered BEFORE
    # `acquire_run_lock` because the scope wraps the WHOLE tree — the lock, the metrics
    # and every forked gate — and a ceiling applied after the lock would bound nothing
    # the lock guards.
    #
    # THE TWO RETURN TYPES ARE THE POINT: `None` means this process is the tree and must
    # carry on; an int means the scope already ran the tree and this process must return
    # that code WITHOUT running anything. Confusing the two would report a completed run
    # for a process that never started one.
    scope_exit = ensure_scoped(sys.argv[1:])
    if scope_exit is not None:
        return scope_exit

    # THE WHOLE-RUN IN-FLIGHT GUARD (issue #145, ruling n=940). Two runs contending for
    # one cgroup is the load this bounds: 17 cron jobs fired inside a 19-second window
    # after the 2026-09-22 scheduler starvation, and the runs piled up. The guard is
    # taken BEFORE any work — a refusal must cost nothing and write nothing.
    #
    # EXEMPT UNDER --no-gates, and the exemption is principled rather than a carve-out:
    # `--no-gates` spawns no gates and so contributes none of the load the guard bounds.
    # It is also what keeps the suite green — `tests/test_audit_rates.py` is a registered
    # gate that runs `audit.py --json --no-gates` and asserts rc==0, so a guard applied
    # there would make the outer run hold the lock while its own gate's nested run
    # refused, and the gate would red.
    #
    # The handle is held in a local for the rest of `main()`: it is released when this
    # function returns and the file object is collected, which is exactly whole-run
    # scope, and it is deliberately NOT a global that could outlive the run.
    run_lock = None
    if not args.no_gates:
        # A PRIVATE LOCK PATH IS FOR A NESTED RUN, NOT AN ESCAPE FROM THE GUARD (#639).
        # The guard's unit is the RUN and its boundary is the REPOSITORY, so the default
        # stays `run_lock_path()`. But a run spawned BY a gate is not contending with the
        # repository — it is contending with its own parent, which is a serialization of
        # one run against itself. Such a caller passes its own path and measures instead
        # of refusing; every other caller is unchanged, which is what keeps the guard.
        lock_path = Path(args.lock_path) if args.lock_path else None
        run_lock = acquire_run_lock(wait=args.wait, lock_path=lock_path)
        if run_lock is None:
            # Exit 3 is DISTINCT from the 1 a gate failure returns, in the same namespace
            # as the budget-manifest refusal's 2: "the audit did not run" is not "the
            # audit ran and a gate failed", and a consumer reading a bare 1 would record
            # a verdict nobody took.
            return LOCK_HELD_EXIT_CODE

    ledger_file = REPO_ROOT / "evidence/ledger.jsonl"
    rework_file = REPO_ROOT / "evidence/rework.md"

    # THE READ INSTANT (#142, ruling n=919). The ledger is appended DURING this run -- its
    # own run row lands after this parse, and concurrent lanes append throughout the gate
    # window -- so every figure below is a property of THIS instant, not of the revision.
    # Section 8 binds that such a measurement "must name the instant it read"; with no
    # instant recorded the artifact was NEITHER replayable from recorded inputs NOR
    # readable as fresh. The ORDER does not move (Q2): parse-before-append is the only
    # non-circular one, because the run row's own yield comes from this same parse and
    # stamping first would let the audit's own row join the population it grades.
    ledger_read_at = datetime.datetime.now(datetime.timezone.utc).strftime(READ_INSTANT_FORM)
    ledger_stats, closed_subject_set = parse_ledger(ledger_file)
    rework_stats = parse_rework(rework_file, closed_subject_set)
    # The register's intake metric, computed ONCE here beside the rework rates and printed
    # by every surface from this one value (#271). The store it reads is OUTSIDE the tree,
    # so the result carries its own status: `measured` where a register is readable, and
    # `not_run` with its reason where none is -- never a zero standing in for an absence.
    intake_stats = parse_intake_metric()
    cadence_stats = check_cadence_integrity(ledger_file)
    # A manifest that EXISTS and cannot be read is a DEFECT, never a fallback: defaulting
    # over an unreadable budget set would silently re-cap every gate in the tree (#94).
    # Caught HERE, at the one call site, so the operator gets one named line instead of a
    # traceback whose only readable line is its last. Exit 2 is DISTINCT from the 1 a gate
    # failure returns, because "the audit could not read its budgets" is not "the audit ran
    # and a gate failed" -- a consumer reading a bare 1 would record a verdict nobody took.
    # THE TREE CONDITION THIS RUN READ (#150, ruling n=1167). Read immediately BEFORE the
    # gate suite, because that is the tree the gates are pointed at -- the audit reads the
    # WORKING TREE, which it must, since that is the only tree a run has. Computed ONCE
    # here and printed FROM this value by both surfaces: a reader that recomputes the
    # condition can disagree with the run that experienced it.
    tree = tree_condition(REPO_ROOT)

    try:
        if args.no_gates:
            gate_results, gate_budgets = [], None
        else:
            gate_results, gate_budgets = execute_mechanical_gates(REPO_ROOT)
    except GateBudgetManifestError as exc:
        print(f"gate budgets: {exc}", file=sys.stderr)
        return 2

    cadence_ok = cadence_stats.get("cadence_held", True)
    gates_ran = not args.no_gates
    # THREE states, decided by a PURE function so the headline is testable without the
    # whole gate wall around it (#93 ruling n=574 PART 2). The skipped-suite case (#28)
    # is decided inside `judge_gates`, not here.
    verdict = judge_gates(gate_results, cadence_ok=cadence_ok, gates_ran=gates_ran)
    # `healthy` keeps its bool/None shape for its existing consumers: True ONLY for
    # GREEN, False for DEGRADED and for UNKNOWN -- a state that returned no verdict is
    # not a healthy one -- and None when the suite was skipped. `all_gates_pass` keeps
    # its name for the JSON consumers and is taken over the gates that RAN TO A
    # VERDICT, so an UNKNOWN is in no pass total.
    healthy = verdict.healthy
    all_gates_pass = verdict.all_known_pass

    today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")

    # THE CAUSE IS COMPUTED ONCE, for every surface (#158). It is attached here, before
    # the JSON emit and before both text renders, so the three cannot disagree about what
    # a failing gate said -- and so the JSON carries the COUNT a script-shaped gate prints
    # FIRST rather than leaving it to be dug out of the full stdout.
    attach_gate_causes(gate_results)
    # The join is computed ONCE here, before the JSON emit and before both text renders,
    # so the three surfaces cannot disagree about a gate's basis (#231).
    attach_gate_staleness(gate_results, gate_budgets.stale if gate_budgets is not None else ())

    if args.json:
        payload = {
            "date": today,
            "ledger_read_at": ledger_read_at,
            "tree": tree,
            "healthy": healthy,
            "status": verdict.status,
            "all_gates_pass": all_gates_pass,
            "gates_skipped": not gates_ran,
            # WHICH MANIFEST SIZED THIS RUN (#629 condition 1), carried IN the payload.
            #
            # The text render prints it below, but a `--json` consumer returns from this
            # block before ever reaching that print -- so a machine-readable run named no
            # manifest at all, and the shipped audit (which invokes exactly that way) could
            # not report one. Printing the path a caller HOPED to hand in is not the same
            # fact: it says what was asked for, never what was READ. This field is what the
            # reader resolved, so a caller can compare the two and a probe can fail on the
            # difference -- which is the whole point of naming it.
            "gate_budget_manifest": (
                gate_budgets.default_source if gate_budgets is not None else None
            ),
            "unknown_gates": len(verdict.unknown),
            "cadence": cadence_stats,
            "delivery": ledger_stats,
            "rework": rework_stats,
            "intake": intake_stats,
            "gates": gate_results,
        }
        print(json.dumps(payload, indent=2))
        return 0 if (healthy is None or healthy) else 1

    # Text summary output
    print(f"=== Factory Operational Self-Audit ({today}) ===")
    print(render_status_line(verdict))
    print(render_tree_line(tree))
    print(f"  - First-Pass Yield: {format_yield_text(ledger_stats)}")
    print(f"  - Cost / Successful Task: {format_cost_per_success_text(ledger_stats)}")
    print(f"  - Telemetry Outside the Trailer: {ledger_stats.get('out_of_trailer_count', 0)} row(s) — {format_out_of_trailer_note(ledger_stats)}")
    print(f"  - Undeclared Outcomes: {format_undeclared_text(ledger_stats)}")
    print(f"  - Closed Subjects: {ledger_stats.get('closed_tasks', 0)} (close rows: {ledger_stats.get('close_events', 0)}) | Intake Subjects: {ledger_stats.get('intake_tasks', 0)}")
    print(f"  - Rework Entries: {rework_stats.get('total_entries', 0)} (share: {round(rework_stats.get('rework_share', 0.0) * 100, 1)}% = {rework_stats.get('total_entries', 0)} ÷ ({rework_stats.get('closed_subjects', 0)} + {rework_stats.get('total_entries', 0)}) | per close: {round(rework_stats.get('rework_per_close', 0.0) * 100, 1)}% = {rework_stats.get('total_entries', 0)} ÷ {rework_stats.get('closed_subjects', 0)})")
    print(f"  - Rework Declarations: {ledger_stats.get('close_rows_declaring_rework', 0)}/{ledger_stats.get('close_events', 0)} close rows declare a disposition ({round(ledger_stats.get('rework_declaration_rate', 0.0) * 100, 1)}%) — {format_rework_declaration_note(ledger_stats)}")
    print(f"  - Change Fail Rate: {round(rework_stats.get('change_fail_rate', 0.0) * 100, 1)}% = {rework_stats.get('change_fail_rate_numerator', 0)} ÷ {rework_stats.get('change_fail_rate_denominator', 0)} closed work units (linkage coverage: {rework_stats.get('subject_coverage_numerator', 0)}/{rework_stats.get('subject_coverage_denominator', 0)} entries carry a determinate Subject — a bare rate is never read alone)")
    # THE HUMAN-GATE LEAK, PRINTED (#271). The law declares the open-question count the
    # human-gate metric; a question that was internal all along inflates it by exactly the
    # mis-routed volume, and nothing measured that until this line. Printed, never gated:
    # the predicate is a pattern set over free text. NOT RUN carries its reason, because an
    # absent register and a register with no declines must not read alike.
    print(f"  - {_intake_line(intake_stats, intake_stats.get('reason', ''))}" if _intake_line else f"  - declined-as-internal: NOT RUN — {intake_stats.get('reason', '')}")
    print(f"  - Cadence: {'HELD' if cadence_ok else 'MISSED'} (last run: {cadence_stats.get('hours_since_last_run')}h ago · {format_cadence_population(cadence_stats)})")
    print(f"\nMechanical Gates ({len(gate_results)}):")
    for g in gate_results:
        print(render_gate_line(g))

    # THE JOIN'S POPULATION, PRINTED (#231). A kill under a stale basis and a kill under a
    # sound one read as the same UNKNOWN, so the count is stated -- at zero too, because an
    # empty population must be visibly empty rather than indistinguishable from a print
    # that never ran. The sweep's own account rides beside it, so the two questions the
    # reader must keep apart are answered on one line: whether the cap is a valid LOAD
    # bound (#226) and whether the basis describes a DIFFERENT test (#231).
    stale_killed = stale_killed_gates(gate_results)
    print(
        f"\nGate basis staleness: {len(stale_killed)} killed/UNKNOWN gate(s) under a stale "
        f"basis — {gate_budgets.stale_note if gate_budgets is not None else 'the sweep did not run'}"
    )
    for g in stale_killed:
        print(f"  [STALE-KILL] {g.get('gate_key')} —{format_stale_basis_mark(g)}")

    # THE DEFAULT POPULATION, PRINTED (#94 consequence 1). A gate with no manifest
    # entry is legitimate -- a factory that has not measured it yet runs on the
    # declared default -- but an UNPRINTED fallback is an exempt-by-silence surface,
    # so the count examined is stated and every fallthrough gate is NAMED. The count
    # is stated even when it is zero, so an empty population is visibly empty rather
    # than indistinguishable from a print that never ran.
    default_gates = [g for g in gate_results if g.get("budget_source") == "default"]
    # WHICH MANIFEST WAS READ (#629 condition 1). The per-gate source is printed below for
    # every gate that fell through, but the MANIFEST ITSELF was never named -- so an audit
    # run whose `cwd` put it in a tree with no `registry/gates.json`, or one carrying
    # `OC_GATES_MANIFEST`, read a different file and said nothing about it. Handing a
    # manifest in without printing which one was read moves the silence, it does not
    # remove it: the caps in a payload are uninterpretable until the reader knows whose.
    if gate_budgets is None:
        print("\nGate-budget manifest: NOT READ — no caps were resolved this run")
    else:
        print(f"\nGate-budget manifest: {gate_budgets.default_source}")
        override = os.environ.get(GATES_MANIFEST_ENV)
        if override:
            print(f"  {GATES_MANIFEST_ENV}={override} — the environment override is in force")
    print(
        f"\nGate budgets: {len(gate_results)} gate(s) run — "
        f"{len(gate_results) - len(default_gates)} declared, "
        f"{len(default_gates)} fell through to default.budget_sec"
    )
    for g in default_gates:
        print(f"  [DEFAULT] {g.get('gate_key') or '(no file argument resolved)'} — {g['cmd']}")

    # THE LOAD POPULATION, PRINTED (#226). A cap exceeded at load 13 and a cap exceeded on
    # an idle box are the SAME NUMBER and DIFFERENT FACTS, so a reader meeting a kill can
    # only tell a busy box from a hung gate where the base states the load it was measured
    # at. This run's own load is printed beside the declared one, because the comparison IS
    # the datum -- and where no entry states a load, the line says so rather than leaving
    # the reader to infer it from a missing field.
    try:
        now_load: float | None = os.getloadavg()[0]
    except OSError:  # pragma: no cover - load average is unavailable on some hosts
        now_load = None
    if gate_budgets is None:
        print(
            "\nLoad population: the budget manifest could not be read, so no declared load "
            "is reported this run"
        )
    else:
        print(f"\n{gate_budgets.load_note}")
        if now_load is not None:
            print(f"  this run is at load {now_load:.2f}")
        for key in gate_budgets.load_declared:
            print(
                f"  [LOAD] {key} — measured_sec taken at load {gate_budgets.loads[key]:.2f}"
            )

    # THE DECLARED REVISIONS, SWEPT AND PRINTED (#125, ruling n=786). A basis that no
    # longer describes the command it was taken on is INVISIBLE in the caps themselves --
    # `budget_sec`, `measured_sec` and `margin_x` still satisfy the margin law, so every
    # existing check reads the entry as sound while the wall it describes has moved. The
    # sweep therefore prints its own account and names every entry it found, on the same
    # reasoning as the default population above: a check whose population is unprinted is
    # an exempt-by-silence surface, and the count is stated even at zero so an empty
    # population is visibly empty rather than indistinguishable from a print that never ran.
    #
    # IT REPORTS AND NEVER GATES. The values are the process owner's and never the
    # implementing lane's (n=574 PART 5), so a stale basis whose gate still runs inside its
    # cap is a fact about the manifest, not a failing gate -- and `test_template_sync.py`
    # is the live proof, having moved its bytes and got FASTER. Both legs are stated per
    # entry because they mean different things: moved BYTES say the basis describes a
    # different TEST, moved RUNNER FORM says it describes a different COMMAND.
    if gate_budgets is not None:
        print(f"\nGate budget staleness: {gate_budgets.stale_note}")
        for stale in gate_budgets.stale:
            print(f"  [STALE:{'+'.join(stale.legs)}] {stale.key} — {stale.detail}")

    if args.report or args.output:
        report_md = format_report_markdown(
            today,
            ledger_read_at,
            ledger_stats,
            rework_stats,
            cadence_stats,
            gate_results,
            intake_stats,
        )
        out_path = Path(args.output) if args.output else (REPO_ROOT / f"evidence/scores/{today}-self-audit.md")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(report_md, encoding="utf-8")
        print(f"\nAudit report written to: {out_path}")

    if args.stamp or args.report:
        outcome = "accepted" if (healthy is None or healthy) else "failed"
        # THREE tokens, matching the three states: an UNKNOWN run is neither `all-pass`
        # (no verdict was taken) nor `gate-failure` (no gate failed), and recording it as
        # either is exactly the collapse PART 2 forbids. Additive: no consumer enumerates
        # this vocabulary -- `gate=` appears in fixtures as a literal and in nothing that
        # validates its domain.
        gate_summary = (
            "skipped"
            if not gates_ran
            else (
                "all-pass"
                if verdict.status == "GREEN"
                else ("gate-unknown" if verdict.status == "UNKNOWN" else "gate-failure")
            )
        )
        elapsed_secs = time.monotonic() - started
        detail = format_run_row_detail(ledger_stats, outcome, gate_summary, elapsed_secs)
        # THE SUBJECT CARRIES THE RUN'S OWN DATE (#324 Leg A). The bare stem was ambiguous:
        # a reader could not tell WHICH round a row recorded, so the cadence check could not
        # select self-audit rows at all and settled for the newest `run`/`score` row of any
        # kind -- a patrol row stamped hours ago read as this audit's cadence. The date is
        # `today`, the same value the artifact is named from, so the row and the report it
        # describes cannot disagree about which day they belong to.
        stamp_cmd = [
            sys.executable,
            "tools/ledger.py",
            "append",
            "--event",
            "run",
            "--actor",
            args.actor,
            "--subject",
            f"{SELF_AUDIT_SUBJECT_STEM}-{today}",
            "--detail",
            detail,
        ]
        res = subprocess.run(stamp_cmd, cwd=REPO_ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if res.returncode == 0:
            print(f"Ledger telemetry stamped: {detail}")
        else:
            print(f"Failed to stamp ledger: {res.stderr.strip()}", file=sys.stderr)

    return 0 if (healthy is None or healthy) else 1


if __name__ == "__main__":
    sys.exit(main())
