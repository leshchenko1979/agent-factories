#!/usr/bin/env python3
"""Gate registry: which files declare themselves gates, and are they actually run?

This module is a PURE predicate over a tree, so a synthetic tree can probe it: a rule
that has only ever seen good input has not been shown to reject bad input.

Five directions, because any one alone leaves a hole
----------------------------------------------------
**declared -> registered.** A file that declares itself a gate must actually be run. An
earlier probe protected only the gate that carried it — a file asserting its own name
appears in `tools/audit.py`. That closes one instance and not the class: a new gate file
is unregistered by default, and `tests/test_gate_fixtures_closure.py` was born
unregistered *during* the very window that probe was written (issue #59).

**registered -> declared.** The reverse. A file the audit RUNS as a gate but which never
says so is invisible to the first direction, which only ever consults files that declare
themselves. Measured live, that cell is not empty: `tests/test_session_bindings.py` is
registered in both audit copies and its opening docstring contains no word "gate" at all,
so a declared->registered-only predicate stays GREEN if it is unregistered tomorrow —
#62's family one level deeper (HQ ruling n=376).

**required -> present.** The two directions above ask whether the gates a tree HAS are
wired up. Neither asks whether the gates it SHOULD have are there at all, and that is the
hole issue #68 measured: `tools/audit.py` registers every gate behind an `is_file()` guard,
so a factory that never adopted a gate file runs a shorter suite and still prints HEALTHY.
A gate that is absent is not a gate that passes, and nothing asserted the difference — the
printed count was the only signal and no gate read it. So a DECLARED manifest names the
gates every bootstrapped factory must carry, and each absent one FAILS naming it. The
manifest is DERIVED from what the template ships (HQ ruling n=432, Part 1): the template is
the artifact every factory inherits, so what it ships every factory must carry. The
coupling leg asserts manifest and template cannot drift — a leg only the meta-factory can
carry, because a bootstrapped factory has no `TEMPLATE/` to compare against.

**law -> registered.** The three directions above read the TREE: what it declares, what the
audit runs, what the template ships. None reads a RECORDED LAW, and a law that names a
mechanism which is not wired up is the same dead text P29 forbids, one step further out.
The sources are the two this factory already keeps: the rework log's `Prevented by` column
(section 11 makes that log a law surface, and its `Prevented by` is the load-bearing column)
and the skill's own sentences. A `tests/test_*.py` either source names must be REGISTERED.
SCOPE BOUND, carried in the predicate: this covers mechanisms a RECORDED LAW names; the
GENERAL case — a test file that should be a gate and is named nowhere — is issue #48,
already open, and this direction must NOT swallow it.

**registered -> CAN RUN.** Every direction above asks WHAT is registered and never HOW.
`registration_entries` reads the append's argv, which carries two facts — the target and
the runner — and the first reader kept only the target and DISCARDED the runner, so a
registration that cannot run its target read exactly like one that runs it (HQ ruling
n=639 Part 2(d)). The consequence is a gate that reports PASS while testing nothing: a
pytest-style target (`def test_*` at module level, no `__main__`) invoked as
`[sys.executable, "tests/X.py"]` runs no test at all and exits 0. Measured live during
#107(a), which is how the class was found:

    python3 tests/test_registry_render.py        → rc=0, 0 bytes of output
    python3 -m pytest tests/test_registry_render.py -q → 29 passed in 0.63s

ONE-WAY BY DESIGN: only a pytest-style target under a script runner is reported. A
script-style target under the pytest runner is collectible, so it is NOT a defect, and
this direction answers one question — can this registration run its target — rather than
classifying shapes, which is direction 1's job and stays declaration-only.

Why LOOSE-then-STRICT rather than a strict match alone
------------------------------------------------------
The obvious predicate — "a file whose docstring opens with Gate" — under-covers, because
a predicate that only recognises the convention cannot see a departure from it. Three live
gates declared themselves differently and were invisible to it:

  tests/test_law_coverage.py   `Tests for Best Practice Law-to-Gate Coverage (P29).`
  tests/test_law_structure.py  `Law structure gate: numbered sections in a law file`
  tests/test_ontology.py       `Vocabulary gate for the agent-factories repo.`

So the predicate runs in two passes, the #62 shape:

  1. LOOSE  — every `tests/test_*.py` whose opening docstring's FIRST line contains the
              word "gate" (case-insensitive). A gate that describes itself in words is
              found whatever form it uses.
  2. STRICT — each of those must ALSO open with the canonical `Gate` form.

Loose finds the file; strict makes a departure LOUD rather than silent.

Registration is an APPEND, not a mention
----------------------------------------
A path sitting only in the surrounding `is_file()` guard is NOT a registration: a guard
whose body appends nothing would otherwise read as registered, and the bite proof found
exactly that hole by un-registering a live gate and watching this gate stay green. So the
predicate reads the argv of each `gates_to_run.append(...)`.

Two scope statements the predicate carries, because it is wrong without them
----------------------------------------------------------------------------
(i)  **A `tests/`-scoped parse does not cover the whole run list.** Three entries are TOOL
     invocations (`tools/ledger.py verify`, `tools/hygiene.py --audit --namespace
     hygiene_namespace(repo_root)`, `tools/roadmap.py --audit`) that no test-file predicate
     can see. They are counted and named in the report so the coverage gap is stated, never
     implied away.

(ii) **The OPENER is matched, never the whole file.** A whole-file search for "gate" picks
     up `tests/test_review.py` (a comment) and `tests/test_telemetry.py` (a data field) —
     two false positives, neither a gate. Matching the opening docstring's first line is
     what keeps the predicate about declarations.

Shape is deliberately NOT the discriminator. This tree runs both script-style gates
(`def main() -> int` + `__main__`) and pytest-style gates (`def test_*()`), and three
canonical gates have no `def main()`. A shape predicate would under-cover differently.
Only the declaration discriminates.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

# The rework log's entries table is parsed by ONE module, shared with tests/test_rework.py:
# a second parser is the defect this repo names as "one field, one predicate", and it fails
# SILENTLY — two parsers agree until a cell count or a column order changes, and then one
# returns another column's values under the name it asked for. Imported, never re-derived.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import rework_table as rt  # noqa: E402 — the path above is set deliberately before this line

# The canonical declaration: the opening docstring's first line begins with this.
CANONICAL_OPENER = "Gate"

# The loose declaration: the opening docstring's first line contains this word.
DECLARATION_WORD = "gate"

# A test file's opening docstring first line, allowing a shebang, a leading space, and any
# legal string prefix. The prefix is not cosmetic: `r"""` is required whenever the docstring
# quotes a regex, and a parser demanding a bare `"""` reads such a file as having NO
# docstring at all — which is exactly how tests/test_law_coverage.py stopped declaring
# itself the moment #62 gave it an r-prefixed opener. A missed declaration is not a
# near-miss: the file is neither declared nor non-canonical, it is INVISIBLE, and the
# reverse direction then reports it as a registered gate that stays silent.
_OPENING = re.compile(r'^\s*(?:#!.*\n)?\s*(?:[rR][bB]?|[bB][rR]?|[uU])?"""(?P<first>[^\n]*)')

# The append's argv runs to the paren that BALANCES its own opening `(`. The old
# `[^)]*` stopped at the FIRST `)`, and a nested call is not hypothetical: the hygiene
# gate's append carries `hygiene_namespace(repo_root)` inside its argv list, so the scan
# handed the projection `tools/hygiene.py --audit --namespace` -- a truncated argv that
# reads as a complete, runnable invocation. That is the whole of #436 clause 3: a
# registration that cannot run its target must not read like one that runs it.
# Measured 2026-10-07 over tools/audit.py: 90 append sites, exactly ONE nested (depth 1,
# `hygiene_namespace(repo_root)`); the multi-line sites are paren-flat, so ONE level of
# nesting closes the gap. `(?:[^()]|\([^()]*\))*` spans newlines and tolerates that level.
#
# THE TRUNCATION HAD TWO CUTS, AND THE REGEX WAS ONLY THE FIRST. Reaching the closing paren
# is necessary and NOT sufficient: the projection then took `" ".join(quoted_literals)`, and
# a COMPUTED argument carries no quotes, so `hygiene_namespace(repo_root)` was dropped a
# SECOND time and the very same `tools/hygiene.py --audit --namespace` came back. A wider
# scan cannot repair a lossy join, so the argv is now rendered from the list literal's own
# ELEMENTS (`_argv_tokens`): string literals bare, and everything else — `sys.executable`,
# `hygiene_namespace(repo_root)` — as an explicit placeholder `<expr>`. The placeholder is
# the point: this projection is a DECLARED FORM for the report and the budget sweep, never
# a runnable command line, and the command that RUNS is the audit's own live list.
_APPEND = re.compile(r"gates_to_run\.append\((?P<argv>(?:[^()]|\([^()]*\))*)\)")
_QUOTED = re.compile(r'"([^"]+)"')

PREDICATE = (
    "a tests/test_*.py whose opening docstring's FIRST line contains 'gate' "
    "(case-insensitive) is a declared gate; each must be REGISTERED (its path appears "
    "quoted in a gates_to_run.append(...) in tools/audit.py) and CANONICAL (that first "
    "line starts with 'Gate'). The REVERSE also holds: every tests/ path in the run list "
    "must DECLARE itself, so a gate the audit runs is never silent about being one."
)

TOOL_INVOCATION_NOTE = (
    "a tests/-scoped parse covers the tests/ entries of the run list only; tool "
    "invocations (tools/*.py) are outside any test-file predicate and are named in the "
    "report so the gap is stated — and each is rendered as a DECLARED FORM, a computed "
    "argument appearing as the placeholder `<expr>` rather than as text that reads like a "
    "command anyone could run"
)

OPENER_ONLY_NOTE = (
    "the OPENER is matched, never the whole file — a whole-file search for 'gate' picks "
    "up a comment and a data field, neither of them a gate"
)

LAW_COVERAGE_PREDICATE = (
    "a tests/test_*.py that a RECORDED LAW names as an upholding mechanism must be "
    "REGISTERED. The law sources are the rework log's `Prevented by` column — section 11 "
    "makes that log a law surface — and the skill's own sentences. A mechanism named and "
    "not registered FAILS, NAMING it. A name the tree no longer carries FAILS as a dead "
    "reference UNLESS the store `docs/mechanism-splits.json` declares it SPLIT — and then "
    "EVERY successor must EXIST and be REGISTERED, because the law's claim is that the "
    "probes it cites still run; the retired file must be GONE, and a one-successor entry "
    "is a RENAME rather than a split and is refused. SCOPE BOUND: this covers mechanisms "
    "a recorded law names; the GENERAL case (a test file that should be a gate and is "
    "named nowhere) is #48, already open, and this direction must NOT swallow it. The "
    "report PRINTS the entries parsed, the mechanisms named, the split store and the "
    "files it read on every run — an unprinted population is the exempt-by-silence "
    "surface ruled at n=571."
)

# A `tests/test_*.py` NAMED as a token. The token form is what makes the scan safe on
# prose: a naive whole-file search for the word "gate" picks up test_review.py and
# test_telemetry.py, but neither file is NAMED as a `test_*.py` in either law source
# (measured 2026-09-19: 11 named in the skill, 29 in the rework log, 0 false positives),
# so no exemption is needed and none is granted.
_FILE_TOKEN = re.compile(r"\btest_[A-Za-z0-9_]+\.py\b")

# The rework log's `Prevented by` column, by the header cell that names it. The exact
# header text: matching is case-insensitive, but the column reader builds its failure
# reason from this string, so the casing is what a reader of that reason sees.
_PREVENTED_BY_HEADER = "Prevented by"

# Where a factory DECLARES that one mechanism a law names was SPLIT into several. Absent
# is the empty state — a factory that has split nothing carries no store — so absence is
# a skip, never a failure.
MECHANISM_SPLITS_PATH = "docs/mechanism-splits.json"

# A BARE `test_*.py` file name, matched whole. `_FILE_TOKEN` above finds that shape
# inside prose; a store entry IS the name, so a partial match there would accept a
# sentence and quietly resolve nothing.
_SPLIT_FILE = re.compile(r"^test_[A-Za-z0-9_]+\.py$")

# The two runner forms an append can use, and the two shapes a target can have. The RUNNER
# is read from the append's argv; the SHAPE is read from the target's own text.
PYTEST_RUNNER = "pytest"
SCRIPT_RUNNER = "script"

# A pytest-style target: module-level `def test_*` and NO `__main__` guard.
#
# Shape is read ONLY to answer whether a given registration CAN run its target. It never
# becomes a general shape classifier — the declaration question keeps its own
# declaration-only predicate (direction 1, and the "Shape is deliberately NOT the
# discriminator" note above), and this direction answers one narrower question.
_TEST_FUNC = re.compile(r"^def test_[A-Za-z0-9_]*\(", re.M)
_MAIN_GUARD = re.compile(r"^if __name__ == ['\"]__main__['\"]:", re.M)

RUNNER_FORM_PREDICATE = (
    "a registered gate whose target is pytest-style (module-level `def test_*`, no "
    "`__main__` guard) must be registered under the pytest runner. The runner is read "
    "from the append's argv and the shape from the target's own text; a pytest-style "
    "target invoked as a script runs NOTHING and exits 0, so every `def test_*` in it is "
    "dead. A file carrying BOTH a `def test_*` and a `__main__` guard is therefore "
    "PYTEST-form: runs under either runner is true of the FILE and false of each "
    "RUNNER, and this direction answers the latter. Measured 2026-09-20 (#124): six "
    "registered files carried 99 dead legs between them while the audit printed PASS "
    "for every one. ONE-WAY BY DESIGN: a target carrying NO module-level `def test_*` "
    "under the pytest runner is NOT reported — pytest collects nothing and exits 5, so "
    "that direction is LOUD rather than silent, and this direction answers only whether "
    "a given registration CAN run its target."
)

def first_docstring_line(text: str) -> str | None:
    """The opening docstring's first line, or None when the file has no docstring."""
    match = _OPENING.match(text)
    return match.group("first").strip() if match else None

def reads_a_docstring(text: str) -> bool:
    """True when the file's opening docstring is RECOGNISED at all.

    This is the distinction a prefix bug erases. A file the parser cannot open is not a
    near-miss and not a malformed declaration — it is invisible, so every downstream
    direction is silent about it. #62 put an r-prefix on a live gate and this is what
    went quiet.
    """
    return _OPENING.match(text) is not None

def declared_gates(tests_dir: Path) -> list[tuple[Path, str]]:
    """Every `test_*.py` under `tests_dir` that declares itself a gate (loose pass)."""
    found: list[tuple[Path, str]] = []
    for path in sorted(tests_dir.glob("test_*.py")):
        first = first_docstring_line(path.read_text(encoding="utf-8"))
        if first is not None and DECLARATION_WORD in first.lower():
            found.append((path, first))
    return found

def _argv_tokens(argv_source: str) -> list[str]:
    """The append's argv as a DECLARED FORM: literals bare, everything else a placeholder.

    Two facts must hold at once, and `" ".join(quoted_literals)` held only one:

      * downstream consumers SPLIT this value back into argv tokens
        (`gate_budget.gate_key_for_cmd(argv.split(), ...)`), so it has to stay a
        whitespace-separated token list with the quotes REMOVED; and
      * an element that is NOT a string literal carries no quotes, so a literals-only join
        DROPS it, and `tools/hygiene.py --audit --namespace` came back reading like a
        complete, runnable command line while being a truncation of one — a registration
        that cannot run its target must not read like one that runs it.

    So the list literal is split at its own TOP-LEVEL commas and each element is rendered
    as the value it denotes, with a DELIBERATE asymmetry between the two kinds:

      * a string LITERAL renders BARE — it is exactly what runs; and
      * anything else renders as an explicit PLACEHOLDER, `<expr>`, because its value is
        computed at run time and no text can state it.

    The asymmetry IS the contract: this is a DECLARED FORM, never a runnable command. Paste
    `<sys.executable> tools/hygiene.py --audit --namespace <hygiene_namespace(repo_root)>`
    into a shell and the `<` is a literal token, not a redirect — an error, which is the
    honest reading. The command that RUNS is the audit's own live list
    (`tools/audit.py::registered_gates`); this projection exists for the report and the
    budget sweep. `gate_key_for_cmd` skips a placeholder for the same reason it skips
    `sys.executable`: it does not resolve to a file under the root.

    BOUND: the carrier is a space-joined string, so an element whose own text contains
    whitespace could not round-trip through `split()`. No registration in this tree has one
    (measured 2026-10-07 over all 90 append sites: 0), and the token count is what the
    consumers read.
    """
    text = argv_source.strip()
    if text.startswith("["):
        text = text[1:]
    if text.endswith("]"):
        text = text[:-1]
    elements: list[str] = []
    depth = 0
    quote = ""
    current = ""
    for ch in text:
        if quote:
            current += ch
            if ch == quote:
                quote = ""
            continue
        if ch in "\"'":
            quote = ch
            current += ch
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        if ch == "," and depth == 0:
            elements.append(current)
            current = ""
            continue
        current += ch
    elements.append(current)

    tokens: list[str] = []
    for element in elements:
        token = " ".join(element.split())
        if not token:
            continue
        if len(token) >= 2 and token[0] == token[-1] and token[0] in "\"'":
            tokens.append(token[1:-1])
        else:
            tokens.append(f"<{token}>")
    return tokens

def registration_entries(audit_text: str) -> list[dict]:
    """Every `gates_to_run.append(...)`, with ALL projections read from ONE scan.

    An append's argv carries three facts: the TARGET it registers, the RUNNER it
    registers it under, and the ARGUMENTS it passes. `registered_entries` kept only the
    first and DISCARDED the second, so a registration that cannot run its target read
    exactly like one that runs it — the reason direction 4 exists (#107(d), HQ ruling
    n=639 Part 2). The third was dropped by the argv's own projection, which is #436
    clause 3. Every projection comes from this single scan: a second `_APPEND` scan would
    be the same defect one level down.
    """
    entries: list[dict] = []
    for match in _APPEND.finditer(audit_text):
        argv = match.group("argv")
        quoted = _QUOTED.findall(argv)
        target = next((q for q in quoted if q.startswith(("tests/", "tools/"))), None)
        if target is None:
            continue
        entries.append(
            {
                "target": target,
                "name": Path(target).name,
                "kind": "tests" if target.startswith("tests/") else "tool",
                "runner": _runner_of(quoted),
                "argv": " ".join(_argv_tokens(argv)),
            }
        )
    return entries

def _runner_of(quoted: list[str]) -> str:
    """The runner an append's argv invokes, read from its ARGUMENT STRUCTURE.

    NOT a substring test over the whole argv: a target named `tests/test_pytest_form.py`
    contains the word "pytest" and would be misread as a pytest invocation, hiding a real
    mismatch behind its own filename. Measured — this predicate's own probe caught exactly
    that on its first run. The runner is recognised only by a token that can BE the runner:
    the `-m pytest` pair (the module form this audit uses) or `pytest` as the argv's own
    executable.
    """
    for i, token in enumerate(quoted):
        if token == "pytest" and (i == 0 or quoted[i - 1] == "-m"):
            return PYTEST_RUNNER
    return SCRIPT_RUNNER

def registered_entries(audit_text: str) -> tuple[list[str], list[str]]:
    """Return (tests/ file names, tool invocation argv) read from the audit's run list.

    A PROJECTION of `registration_entries`, never a second parse — one append scan, two
    readers, so the target set and the runner set can never disagree about what the audit
    contains.
    """
    tests_entries: list[str] = []
    tool_entries: list[str] = []
    for entry in registration_entries(audit_text):
        if entry["kind"] == "tests":
            tests_entries.append(entry["name"])
        else:
            tool_entries.append(entry["argv"])
    return tests_entries, tool_entries

def gate_registration_problems(tests_dir: Path, audit_path: Path) -> tuple[list[str], dict]:
    """Return (problems, report) for one tree.

    `report` carries the scan's coverage — modules scanned, both directions' findings, and
    the tool invocations outside the predicate's reach — so a caller states the scan's
    extent rather than only its verdict. A count travels with its predicate, never alone.
    """
    problems: list[str] = []
    audit_text = audit_path.read_text(encoding="utf-8") if audit_path.is_file() else ""
    tests_entries, tool_entries = registered_entries(audit_text)
    registered = set(tests_entries)

    declared = declared_gates(tests_dir)
    declared_names = [p.name for p, _ in declared]

    declared_unregistered: list[str] = []
    registered_undeclared: list[str] = []
    non_canonical: list[str] = []

    # direction 1: declared -> registered, and declared -> canonical
    for path, first in declared:
        if path.name not in registered:
            declared_unregistered.append(path.name)
            problems.append(
                f"tests/{path.name} declares itself a gate but is never registered in "
                f"{audit_path.name} — an unregistered gate never runs (P29)"
            )
        if not first.startswith(CANONICAL_OPENER):
            non_canonical.append(path.name)
            problems.append(
                f"tests/{path.name} declares a gate without the canonical "
                f"'{CANONICAL_OPENER}' opener: {first[:60]!r}"
            )

    # direction 2: registered -> declared
    for name in sorted(registered):
        if name in declared_names or not (tests_dir / name).is_file():
            continue
        registered_undeclared.append(name)
        problems.append(
            f"tests/{name} is run as a gate by {audit_path.name} but does not declare "
            f"itself one — a registered gate that stays silent is invisible to the "
            f"declared->registered direction (P29)"
        )

    report = {
        "modules_scanned": len(list(tests_dir.glob("test_*.py"))),
        "declared": declared_names,
        "registered_tests": sorted(registered),
        "tool_invocations": tool_entries,
        "declared_unregistered": declared_unregistered,
        "registered_undeclared": registered_undeclared,
        "non_canonical": non_canonical,
    }
    return problems, report

# --- direction 3: required -> present ------------------------------------------------

# The DECLARED manifest: the gates every bootstrapped factory must carry.
#
# DERIVED from the template (HQ ruling n=432 Part 1), never hand-invented — the template is
# the artifact every factory inherits, so what it ships every factory must carry, and what
# it does not ship is that factory's own. `manifest_drift_problems` asserts the two cannot
# drift apart, so this list is a transcription that is CHECKED rather than trusted.
#
# Scoped to DECLARED GATES, never raw files. Triage's reconciliation of #68 measured why:
# `TEMPLATE/tests/test_review.py` is a raw file that is NOT a gate — this module's own scope
# statement names it as a false positive, and neither audit copy registers it. A manifest
# defined by file-shipping would demand it, and could then never equal the registered set.
# Part 1's derivation and Part 3's equality leg meet only at the declared-gate grain.
REQUIRED_GATES: tuple[str, ...] = (
    "test_publish.py",
    # Added with its registration (issue #146, ruling n=1168). REQUIRED is the correct
    # grain: the gate drives SYNTHETIC repositories under a temp directory, so it reads no
    # live board, no fleet manifest and no box-local fixture and passes in a bootstrapped
    # factory exactly as it does here. It is byte-paired with a TEMPLATE copy, so the
    # manifest grain is what keeps a factory from dropping the runner and keeping the file.
    # The mechanism it guards is the one surface with NO other observer: the pusher runs
    # from a clock, so a pusher that stopped working is visible here and nowhere else.
    "test_audit_rates.py",
    # Added with its registration (board #600, ruled n=4645 shape 2). REQUIRED is the correct
    # grain: every arm drives a synthetic argv and a temp copy of the module, so it reads no
    # live cgroup, no box state and no board, and it passes in a bootstrapped factory exactly
    # as it does here. THE MECHANISM IT GUARDS is a ceiling that existed as dead code --
    # `ensure_scoped` defined and never called -- so the load-bearing arm is a WIRING arm
    # (`main()` must CALL it, before `acquire_run_lock`), not an existence check. Its MUTANT
    # ARM deletes that call from a copy and requires the arm to red; its POSITIVE CONTROL runs
    # a real single tree to completion under `--no-scope`, so a green is never a green over
    # nothing (#116).
    "test_audit_scope.py",
    # Added with its registration (board #150, ruling n=919). REQUIRED is the correct grain
    # and OPTIONAL is not: its seven probes drive a synthetic dirty repo and a synthetic
    # unreadable one, so it reads no live board, no fleet manifest and no box-local fixture,
    # and it passes in a bootstrapped factory exactly as it does here. It is byte-paired with
    # a TEMPLATE copy, so the manifest grain is what keeps a factory from dropping the runner
    # and keeping the file. THE MECHANISM IT GUARDS: the audit's own verdict carried no record
    # of the tree it read, so a peer lane's half-written file read as a repository defect, and
    # attributing it was manual work done by the run rather than by the tool.
    "test_audit_tree_condition.py",
    # Added with its registration (issue #145, ruling n=940). REQUIRED is the correct grain
    # and OPTIONAL is not: the gate drives the tool's own mechanism against a THROWAWAY copy
    # of its tree — it reads no live board, no fleet manifest and no box-local fixture — so it
    # passes in a bootstrapped factory exactly as it does here. Its one live-tree dependency
    # is the ledger, and that is handled by SKIPPING WITH ITS REASON rather than asserting it
    # (`TEMPLATE/` ships no `evidence/`; `BOOTSTRAP.md` creates it), which is the discipline
    # `tests/ledger_boundary.py` exists to enforce after #76/#78. It is byte-paired with a
    # TEMPLATE copy, so the manifest grain is what keeps a factory from dropping the runner
    # and keeping the file. THE LOAD-BEARING HALF is that `tests/test_audit_rates.py` — an
    # entry already in this tuple — is a registered gate that runs `audit.py --json --no-gates`
    # and asserts rc==0, so the two gates constrain each other: this one proves the exemption
    # that keeps that one green.
    "test_audit_inflight_guard.py",
    # Added with its registration (issue #74, ruling n=485). REQUIRED is the correct grain and
    # OPTIONAL is not: the gate is PURE over two paired artifacts — the harness binding's own
    # variable table and the tool that must honour each name in it — so it passes in a
    # bootstrapped factory exactly as it does here, with no box-local fixture and no TEMPLATE
    # comparison to make it red. A factory that dropped the runner while keeping the file would
    # keep a binding that promises an isolation seam nothing proves exists, and the harm that
    # promise prevents is UNRECOVERABLE rather than merely unrecorded: a probe that ignores the
    # seam appends to LIVE state, so the rows it leaves are indistinguishable from real
    # transitions and no later gate can separate them. It is byte-paired with a TEMPLATE copy,
    # so the manifest grain is what keeps a factory from dropping the runner and keeping the file.
    "test_binding_mechanism_exists.py",
    "test_board_intake_recorded.py",
    # Added with its registration (no board issue: it ships under the standing-reading
    # obligation `docs/measurement-procedure.md` §5 already declares). REQUIRED is the correct
    # grain and OPTIONAL is not, for the reason that decides the entries around it: the gate
    # is PURE AND FIXTURE-DRIVEN over the instrument's own arithmetic — it reads no live
    # database, opens no socket and shells out to nothing — so it passes in a bootstrapped
    # factory exactly as it does here, with no box-local fixture and no TEMPLATE comparison to
    # make it red. It is byte-paired with a TEMPLATE copy, so the manifest grain is what keeps
    # a factory from dropping the runner and keeping the file; and the file it guards is the
    # ONLY mechanism behind a standing reading the law already tells every factory to owe, so
    # a factory that dropped the runner would carry a declared reading with nothing measuring
    # it — dead text, which is the failure P29 names.
    "test_brain_metrics.py",
    # Added with its registration (board #149, ruling n=1158). REQUIRED is the correct grain
    # and OPTIONAL is not, for the reason that decides the entries around it: the gate drives
    # synthetic rubrics and synthetic manifests under a TEMP DIRECTORY — no live fleet, no
    # board, no box-local fixture — so it passes in a bootstrapped factory exactly as it does
    # here, and it is byte-paired with a TEMPLATE copy so the manifest grain is what keeps a
    # factory from dropping the runner and keeping the file. What it guards is the instrument
    # behind a DECLARED anchor: the rubric's D1 criterion stopped resolving against the path
    # `docs/subject/` and started resolving against a declared accepted set, and the ruling's
    # done criterion 4 — the measurement run prints WHICH artefact resolved per factory — is
    # the half that stops a floor reading the same as a missing file. A factory that dropped
    # the runner would carry the declaration with nothing measuring it, which is the dead text
    # P29 names. Its live reading is REPORTED, never asserted, because every figure it prints
    # is a property of an INSTANT: a factory's tree moves, and a criterion pinned to one of
    # those numbers would fail a CORRECT instrument.
    "test_subject_anchor.py",
    "test_close_board_recorded.py",
    "test_close_row_revision.py",
    # Added with its registration (issue #130). REQUIRED is the correct grain and OPTIONAL
    # is not, for the same deciding fact as the gate below: its boundary is FORWARD-ONLY.
    # The rule governs close rows written at or after the instant a factory declares, and
    # nothing is ever backfilled, so a factory that ships the gate OPTIONAL and omits it
    # writes its first close row with no provenance and can never repair that — the
    # evidence a later gate would need is the evidence it did not take. The
    # counter-argument, that a factory whose close rows all predate its declaration
    # carries a gate that only ever skips, describes every gate whose population is an
    # event: it skips with a STATED reason, and no boundary key means no declaration
    # rather than a silent pass. It is byte-paired with a TEMPLATE copy, so the manifest
    # grain is what keeps a factory from dropping the runner and keeping the file.
    "test_close_telemetry_provenance.py",
    # Added with its registration (issue #112, ruling n=657; amended under issue #115, ruling
    # n=687). REQUIRED is the correct grain and OPTIONAL is not, and the deciding fact is
    # that its boundary is FORWARD-ONLY: the rule governs rows written at or after the
    # instant a factory declares, and nothing is ever backfilled, so a factory that ships the
    # gate OPTIONAL and omits it writes its first reconstruction ungoverned and can never
    # repair that — the record a later gate would need is the one it did not take. The
    # counter-argument, that a factory which never reconstructs carries a gate that always
    # skips, describes every gate whose population is an event: it skips with a STATED reason
    # and no boundary key means no declaration rather than a silent pass, which is the same
    # shape `test_subject_form.py` and `test_close_row_revision.py` already carry in this
    # tuple. It is also byte-paired with a TEMPLATE copy, so the manifest grain is what keeps
    # a factory from dropping the runner and keeping the file (the `test_registry_render.py`
    # reasoning above). RENAMED from `test_claim_gap_declared.py` by #115: the gate no longer
    # judges the `claim_gap` token, so the old name described a predicate it no longer
    # implements — a name that lies about its predicate is worse than a rename.
    "test_reconstructed_claim_declared.py",
    "test_commit_pair_hook.py",
    # Added with its registration (issue #138, ruling n=928; plan 2646d31a step 6).
    # REQUIRED is the correct grain and OPTIONAL is not, for the same deciding fact as
    # the three commit-hook entries around it: the mechanism it pins is a HOOK, and a
    # factory that drops the runner and keeps the hook has an unpinned hook. It drives
    # the hook directly with a synthetic message and a synthetic session -- no live
    # board, no fleet manifest, no box-local fixture -- so it passes in a bootstrapped
    # factory exactly as it does here. It is byte-paired with a TEMPLATE copy, so the
    # manifest grain is what keeps a factory from dropping the runner.
    "test_commit_session_trailer.py",
    # Added with its registration (issue #138, ruling n=928; plan 2646d31a step 8).
    # REQUIRED is the correct grain and OPTIONAL is not, for the same deciding fact as the
    # three entries above it: its boundary is FORWARD-ONLY in effect, because the write path
    # is what it pins and a factory that ships the tool without the pin can write an
    # unauthorized row and never learn of it. It SKIPS WITH A STATED REASON when the lane
    # resolver cannot be read (a bootstrapped factory has no fleet manifest), which is the
    # same shape the registry gates use -- never a silent pass, and never another factory's
    # data. It is byte-paired with a TEMPLATE copy.
    "test_ledger_identity.py",
    "test_commit_pathspec_law.py",
    "test_criteria_count.py",
    # Added with its registration (board #507, ruled n=3539). REQUIRED is the correct grain:
    # the gate drives SYNTHETIC issues and a THROWAWAY git repository under a temp directory
    # — no live board, no fleet manifest, no box-local fixture — so it passes in a
    # bootstrapped factory exactly as it does here, and its live arm tolerates the absent
    # store that a member factory ships (the `.example.json` skeleton is the shipped shape).
    # It is byte-paired with a TEMPLATE copy, so the manifest grain is what keeps a factory
    # from dropping the runner and keeping the file. THE LEG IT GUARDS is the ABSENT-BY-LAW
    # half of the `criterion-paths` leg: a criterion naming `docs/hygiene-protected.json` is
    # correct because the law forbids that file from shipping, and the leg red it as a
    # defect — while a path absent because its work is BLOCKED must STILL red, which is the
    # arm that makes this gate discriminating rather than decorative.
    "test_criterion_path_exemptions.py",
    # Added with its registration (issue #54, P7 + P28). REQUIRED is the correct grain and
    # OPTIONAL is not: the predicate is PURE over a LIST of cron rows and reads no live
    # table, so it passes in a bootstrapped factory exactly as it does here — there is no
    # `TEMPLATE` comparison or box-local fixture that would make it red. It is byte-paired
    # with a TEMPLATE copy, so the manifest grain is what keeps a factory from dropping the
    # runner and keeping the file.
    "test_cron_thinness.py",
    # Added with its registration (board #485, ruled n=3307, dispatched n=3308). REQUIRED is
    # the correct grain and OPTIONAL is not: the predicate is PURE over a LIST of cron rows
    # and reads no live `cron_jobs` table, so it passes in a bootstrapped factory exactly as
    # it does here — there is no box-local fixture that would make it red. It is byte-paired
    # with a TEMPLATE copy, so the manifest grain is what keeps a factory from dropping the
    # runner and keeping the file. THE MECHANISM IT GUARDS: an envelope that declares a
    # `receipt_subject:` promises a receipt row, and four such envelopes in three days named
    # no route to LAND it (#474, #479, #480, #481) with no gate able to see any of them. The
    # census predicate that found them is a PRESENCE test, so it passes the shape that
    # survived the repair — a route that is NAMED and points at the pre-#445 pusher in the
    # shared tree. This gate's second leg (the target RESOLVES at `origin/main`) is the
    # discriminating one, and its live arm reconciles against `docs/landing-route-debt.json`
    # so an undeclared instance REDs and a repaired-but-still-declared one REDs as stale.
    "test_cron_landing_route.py",
    # Added with its registration (board #313, ruling n=3360). REQUIRED is the correct grain
    # and OPTIONAL is not: the predicate reads SOURCE in both trees and never `evidence/`, so
    # it examines a bootstrapped factory's own law surfaces exactly as it examines this
    # tree's, and it passes there on the same rule. It is byte-paired with a TEMPLATE copy, so
    # the manifest grain is what keeps a factory from dropping the runner and keeping the
    # file. THE MECHANISM IT GUARDS: two COMMITTED homes declare the same surfaces -- the law
    # table in `SKILL.md` (A) and the `surface` tables across `docs/instruments/*.md` (B) --
    # and the pre-existing single-writer gate parses A ALONE, so a surface declared in B and
    # never mirrored into A reads clean. This one asserts the one-directional `B ⊆ A` and
    # PRINTS its population, so an empty run is distinguishable from a clean one.
    "test_declaration_drift.py",
    # Added with its registration (board #431, ruling n=2799, dispatched n=2793). REQUIRED is
    # the correct grain and OPTIONAL is not: the predicate reads SOURCE and never `evidence/`,
    # so it examines a bootstrapped factory's own modules exactly as it examines this tree's,
    # and it passes there on the same rule -- which is also why its population rule is not a
    # bare `twin.exists()`. It is byte-paired with a TEMPLATE copy, so the manifest grain is
    # what keeps a factory from dropping the runner and keeping the file. THE MECHANISM IT
    # GUARDS is the one that let six hardcoded boundaries hide in five gates and a seventh be
    # written while the fix for them was open: a census that enumerates its population by the
    # MARKER it is hunting sees only the spellings it already knows. This one enumerates by
    # what a module READS.
    "test_declared_boundary_census.py",
    "test_docs_sync.py",
    # Added with its registration (board #48, ruling 2026-09-26). REQUIRED is the correct
    # grain: the gate drives SYNTHETIC git repositories under a temp directory — the
    # negative is proven there and never on this tree — so it reads no live board and no
    # box-local fixture and passes in a bootstrapped factory exactly as it does here. It is
    # byte-paired with a TEMPLATE copy, so the manifest grain is what keeps a factory from
    # dropping the runner and keeping the file.
    "test_law_mechanism_same_commit.py",
    "test_duplicate_prose.py",
    "test_gate_fixtures_closure.py",
    "test_gate_registration.py",
    # Added with its registration (board #294, ruling n=2106). REQUIRED is the correct
    # grain and OPTIONAL is not, and the deciding fact is the same one the map's own
    # default-deny states: a factory that ships the SELECTOR and the HOOK leg but drops this
    # gate has a derivation nobody checks — the map could lose a gate, or the default-deny
    # branch could be gutted, and every surface would still read green. It resolves the map
    # through the SELECTOR's own loader (live, then the shipped example), so it passes in a
    # bootstrapped factory that has copied the example exactly as it does here, and it FAILS
    # with the copy command rather than silently where no map resolves at all. It is
    # byte-paired with a TEMPLATE copy, so the manifest grain is what keeps a factory from
    # dropping the runner and keeping the file.
    "test_gate_triggers.py",
    # Added with its registration (board #195, ruling n=1340). REQUIRED is the correct
    # grain: the gate's population is the audit's OWN call sites and a synthetic pair, so it
    # needs no live board, no fleet manifest and no box-local fixture — it passes in a
    # bootstrapped factory exactly as it does here, and it SKIPS with a stated reason where
    # the declaration map is absent. It is byte-paired with a TEMPLATE copy, so the manifest
    # grain is what keeps a factory from dropping the runner and keeping the file.
    "test_gate_invocation_mode.py",
    "test_hq_delegation.py",
    "test_hygiene_inflight.py",
    "test_hygiene_namespace.py",
    # Added with plan 2646d31a task 8 (2026-09-25). This is the MEMBER-side half of drift:
    # `test_kit_manifest.py` measures what every member has ported (ours), while this one
    # lets a factory judge ITSELF against the pin IT vendored — so a member's verdict moves
    # only when its own tree diverges from its own declaration, never when we move.
    # REQUIRED, and the deciding fact is the one that put its siblings here: the gate is
    # byte-paired into TEMPLATE, so a manifest that omitted it would let a factory drop the
    # runner and keep the file (issue #107, ruling n=639).
    # Building it exposed a defect in the predicate it calls: `undeclared_divergence`
    # compared `seed`-class paths byte-for-byte while the class doc says such a file "is
    # never compared byte-for-byte, because the factory's copy legitimately differs". The
    # consequence was not theoretical — `TEMPLATE/README.md` maps to `README.md`, so EVERY
    # factory would have been reported as diverging on its own README. Both were fixed in the
    # change that shipped this gate.
    "test_kit_pin.py",
    # Added with its registration (board #254, ruling n=1810). REQUIRED is the correct grain
    # and OPTIONAL is not: the predicate is PURE over the tree -- it reads law files and its
    # own exemption table, with no live board, no fleet manifest and no box-local fixture --
    # so it passes in a bootstrapped factory exactly as it does here. It is byte-paired with
    # a TEMPLATE copy, so the manifest grain is what keeps a factory from dropping the
    # runner and keeping the file. Its PARAMETERS are factory data in
    # `docs/law-uuid-exemptions.json`, never inline, precisely because the file is paired:
    # a factory's declared debt must not ship to every other factory.
    "test_law_no_raw_session_uuid.py",
    "test_law_structure.py",
    "test_ledger.py",
    "test_ledger_close_preflight.py",
    # Added with its registration (board #137 half 2). REQUIRED is the correct grain: the
    # gate drives THROWAWAY ledgers under a temp directory through `OC_LEDGER_PATH` — no
    # live ledger, no fleet manifest, no box-local fixture — so it passes in a bootstrapped
    # factory exactly as it does here. It is byte-paired with a TEMPLATE copy, so the
    # manifest grain is what keeps a factory from dropping the runner and keeping the file.
    # The leg it guards is the CLAIM half of the pre-flight: a claim whose subject has no
    # intake anywhere was invisible to a close-keyed reading until the close failed.
    "test_ledger_claim_preflight.py",
    "test_ledger_commit_cites_no_rows.py",
    "test_commit_subject_issue_refs.py",
    # Added with its registration (#611). REQUIRED is the correct grain: the gate drives the
    # writer's three verdicts through INJECTION (no board, no network, no clock) and neuters
    # each mechanism on a COPY of the writer in a temp dir, so it passes in a bootstrapped
    # factory exactly as it does here — the copy's `PATROL_TOOL` is re-anchored to the tree
    # it is run from. What it guards is the close boundary: a ruling posted with `gh issue
    # comment` and never paired with a `ruling` row is the omission behind every entry in
    # `docs/ruling-board-exemptions.json`, and the writer now refuses the close that would
    # end the item with that divergence in place.
    "test_close_ruling_paired.py",
    # Added with its registration (board #137). REQUIRED is the correct grain: the gate
    # parses the ledger header's own declaration and compares it to the file's ACTUAL
    # intra-repo imports, driving four constructed sources so it bites for each reason it
    # names — no live board, no fleet manifest, no box-local fixture — so it passes in a
    # bootstrapped factory exactly as it does here. It is byte-paired with a TEMPLATE copy,
    # so the manifest grain is what keeps a factory from dropping the runner and keeping the
    # file. The claim it guards is the one a factory READS BEFORE COPYING: a header saying
    # "byte-identical" about a file that needs three siblings is the defect it was filed for.
    # (#312, 2026-10-17): the resolver is SCOPED to this factory's own fragment. It read
    # EVERY factory fragment and returned the first matching lane as a bare role string, so a
    # foreign lane whose role name collided (`hq` is declared by all six factories, `triage` by
    # four, `worker` by three) passed membership AND authorization here. Measured on the live
    # fleet before the fix: 20 of 33 resolvable sessions belonged to other factories. REQUIRED,
    # not OPTIONAL, because the predicate is pure over its arguments and the live legs read only
    # the fleet manifest and the tool itself; it SKIPS with a stated reason where no manifest
    # exists, which is what a bootstrapped factory looks like.
    "test_ledger_factory_scope.py",
    "test_ledger_header_closure.py",
    # Added with its registration (board #192). REQUIRED is the correct grain: the gate
    # drives the index's OWN SELFTEST against a THROWAWAY ledger under a temp directory —
    # no live ledger, no fleet manifest, no box-local fixture — so it passes in a
    # bootstrapped factory exactly as it does here. It is byte-paired with a TEMPLATE copy,
    # so the manifest grain is what keeps a factory from dropping the runner and keeping the
    # file.
    "test_ledger_index.py",
    "test_ledger_no_shrink.py",
    # Added with its registration (board #232). REQUIRED is the correct grain: the gate
    # drives a THROWAWAY ledger AND a THROWAWAY kind declaration under a temp directory
    # through the `OC_LEDGER_PATH` / `OC_REFS_KINDS_PATH` seams — no live ledger, no fleet
    # manifest, no box-local fixture — so it passes in a bootstrapped factory exactly as it
    # does here. It is byte-paired with a TEMPLATE copy, so the manifest grain is what keeps
    # a factory from dropping the runner and keeping the file. The leg it guards is the
    # REF-KIND half of the pre-flight: an undeclared `--ref` kind was accepted at `append`
    # and refused only at `verify`, on a row that was already written and pushed.
    "test_ledger_refs_preflight.py",
    "test_ledger_schema.py",
    "test_ontology.py",
    "test_duty_receipt_exemptions.py",
    # Added with its registration (board #330, ruled n=3362). REQUIRED is the correct
    # grain: the gate drives SYNTHETIC ledger rows and SYNTHETIC stores under a temp
    # directory — no live board, no fleet manifest, no box-local fixture — so it passes in
    # a bootstrapped factory exactly as it does here. It is byte-paired with a TEMPLATE
    # copy, so the manifest grain is what keeps a factory from dropping the runner and
    # keeping the file. THE LEG IT GUARDS is the ROLE half of a `row:` pointer: the write
    # path checks EXISTENCE only, so a receipt asserting `intake row n=X` for a row that is
    # a CLOSE passes the write and misleads every reader who follows it.
    "test_ledger_ref_roles.py",
    # Added with its registration (board #612, ruled n=4743). REQUIRED is the correct grain:
    # the gate drives SYNTHETIC cron rows and SYNTHETIC stores under a temp directory with
    # every reader INJECTED — no live box table, no fleet manifest on disk, no live ledger —
    # so it passes in a bootstrapped factory exactly as it does here, and the leg it guards
    # ships with the pair below. It is byte-paired with a TEMPLATE copy, so the manifest
    # grain is what keeps a factory from dropping the runner and keeping the file. THE LEG
    # IT GUARDS answers the question `duty-receipt` could never ask: a cron `success` is a
    # DELIVERY receipt, and 31 unattributed rows — every member factory's thin wake — were
    # judged by nothing, so `miidas-hq-daily-trigger` went green on 2026-11-03 while its
    # target factory appended no row at all that day.
    "test_patrol_wake_duty.py",
    "test_duty_residual_recovery.py",
    # #618: the GOAL surface of a cron job. `duty-receipt` hunts the declared stem in the
    # TARGET's ledger and `duty-receipt-prose` censuses how receipts are written, but
    # nothing asked whether the job's own GOAL text carries the stem its prompt declares —
    # so `factory-hq-pacemaker` steered by `#253` while declaring `hq-cycle` and its round
    # read MISSING for a duty that had been done. REQUIRED is the correct grain: every
    # reader is INJECTED, the arms drive synthetic cron rows, and no verdict depends on a
    # live table or a live goal template — it passes in a bootstrapped factory exactly as
    # it does here. Byte-paired with its TEMPLATE copy.
    "test_duty_goal_stem.py",
    "test_duty_fire_pairing.py",
    "test_patrol_criterion.py",
    "test_patrol_ruling.py",
    "test_patrol_tree_instants.py",
    "test_patrol_worktree.py",
    "test_patrol_publish.py",
    "test_patrol_workspace.py",
    "test_patrol_round_receipts.py",
    "test_patrol_cron_duty.py",
    "test_patrol_render.py",
    "test_patrol_census.py",
    # Added with its registration (board #625). REQUIRED is the correct grain: the gate
    # drives the leg over SYNTHETIC board items and ledger rows — a claim row, a close row,
    # a threshold — so it reads no live board, no ledger and no box-local fixture, and it
    # passes in a bootstrapped factory exactly as it does here. It is byte-paired with a
    # TEMPLATE copy, so the manifest grain is what keeps a factory from dropping the runner
    # and keeping the file. THE MECHANISM IT GUARDS is the class no adjacent leg could see:
    # a unit CLAIMED, still OPEN, and never CLOSED. Every neighbouring leg excludes it by
    # its own definition (stall-census wants UNCLAIMED, driverless-lane wants an unclaimed
    # backlog, board-closed reads CLOSED items), so a green over all three was
    # indistinguishable from a leg that examined the class — and 13 units stood in it, the
    # oldest 37.04 d. The gate's MUTANT ARM disarms the age comparison over an otherwise
    # identical fixture and requires the reddening to stop while the population stays
    # populated, which is what proves the comparison is what bites.
    "test_claim_standing.py",
    # Added with its registration (board #561, ruled n=4279). REQUIRED is the correct grain:
    # the gate drives the leg over SYNTHETIC daemon log lines and INJECTED readers — the
    # event reader, the binding reader and the fragment reader are all passed in — so it
    # reads no live daemon log, no live session store and no box-local fixture, and it
    # passes in a bootstrapped factory exactly as it does here. It is byte-paired with a
    # TEMPLATE copy, so the manifest grain is what keeps a factory from dropping the leg and
    # keeping the file. THE MECHANISM IT GUARDS is the class no adjacent leg could see: ONE
    # LANE, ONE REPO. Every other leg asks whether a declared unit is moving; none asked
    # WHO was writing this tree, so a peer factory's lane edited our tool for our own board
    # item and every leg stayed green. The gate's MUTANT ARM removes the lane check over an
    # otherwise identical fixture and requires the peer arm to go clean, which is what
    # proves the lane check is what bites.
    "test_patrol_write_boundary.py",
    # Added with its registration (board #640). REQUIRED is the correct grain: the gate
    # is hermetic -- it measures the fixture module's own lifetime contract in a private
    # TMPDIR, ALIVE counts inside the child, DEAD counts in the parent -- so it passes in
    # a bootstrapped factory exactly as it does here. THE MECHANISM IT GUARDS is the
    # silent-absence class: a module-level mkdtemp() leaks one directory per importing
    # process FOREVER, and no other gate imports-and-counts, so its absence reads as a
    # clean tree while /tmp fills. The bare-prefixed seventh leak (_DUTY_TREE) is why the
    # gate counts UNPREFIXED entries too, not just its own family's prefixes.
    "test_fixture_lifetime.py",
    # Added with its registration (board #563). REQUIRED is the correct grain: the gate
    # drives the split through `unattributed_split`'s INJECTED owner reader and the leg's
    # own predicate stub, so it reads no live cron table and passes in a bootstrapped
    # factory exactly as it does here (the shipped tree's fleet manifest declares no
    # prefixes, which is why the fixture injects the table rather than assuming this box's).
    # THE MECHANISM IT GUARDS is the class no count can see: a single-factory prefix test
    # printed as a box-wide claim at three sites, where 23 of 31 residual rows carried a
    # PEER's declared prefix. Its CONTROL runs the OLD sentence through the same predicate
    # and requires it to be rejected.
    "test_patrol_unattributed_scope.py",
    "test_patrol_board.py",
    "test_patrol_preamble.py",
    "test_citation_clause_titles.py",
    # Added with its registration (board #441, ruled n=2907, dispatched n=2909). REQUIRED is
    # the correct grain: the gate drives SYNTHETIC repositories under a temp directory — a
    # bare remote, a work repo, a tracking ref — so it reads no live board, no fleet
    # manifest and no box-local fixture, and it passes in a bootstrapped factory exactly as
    # it does here. It is byte-paired with a TEMPLATE copy, so the manifest grain is what
    # keeps a factory from dropping the runner and keeping the file. THE MECHANISM IT
    # GUARDS is the ORDERING of the ruling act: the writer stamps a `ruling` row and posts
    # the paired board comment in one invocation, so the comment is public while the row it
    # names is still in the working tree — and the pusher's 900s window means it stays so.
    # A factory that dropped this runner would publish citations to rows no reader can
    # reach, which is exactly the state this gate makes loud.
    "test_citation_published.py",
    # Added with its registration (board #184, ruling n=1231). REQUIRED is the correct
    # grain: the gate's live leg reads a TREE and its seven probes drive synthetic text,
    # so it needs no live board, no fleet manifest and no box-local fixture, and it passes
    # in a bootstrapped factory exactly as it does here. It is byte-paired with a TEMPLATE
    # copy, so the manifest grain is what keeps a factory from dropping the runner and
    # keeping the file.
    "test_self_audit_instant.py",
    # Added with its registration (board #142, ruling n=919). REQUIRED: its live leg reads
    # this tree's own `evidence/scores/`, and its six probes drive synthetic text, so it
    # needs no live board, no fleet manifest and no box-local fixture. Its coupling probe
    # asserts `docs/processes.md` states the requirement, which is a repo file this factory
    # carries — a factory that has not adopted that row yet reports the coupling leg by
    # name rather than passing silently.
    "test_questions.py",
    # Added with its registration (board #182 item 2). REQUIRED is the correct grain and
    # OPTIONAL is not, for the reason that decides every entry around it: the gate drives the
    # instrument's OWN SELFTEST, which builds a THROWAWAY register under a temp directory —
    # no live register, no fleet manifest, no box-local fixture — so it passes in a
    # bootstrapped factory exactly as it does here. It is byte-paired with a TEMPLATE copy,
    # so the manifest grain is what keeps a factory from dropping the runner and keeping the
    # file. THE MECHANISM IT GUARDS is one nothing else observed: the instrument shipped a
    # selftest that NO gate invoked, so a green selftest proved nothing about any tree until
    # this gate asked it to run.
    "test_rework.py",
    # Added with its registration (issue #110, ruling n=642). REQUIRED is the correct
    # grain and OPTIONAL is not: the declaration it checks rides on the SAME close row
    # the sibling rework gates already govern, so a factory carrying the log and the
    # entry gate but not this one can still declare an entry that never landed — the leg
    # is a property of the close row, never an optional extra. Its population is the
    # whole history, so it loud-fails on an empty read rather than skipping.
    "test_rework_declared_landed.py",
    "test_rework_relative_revision.py",
    "test_registry.py",
    # Added with plan 2646d31a task 5 (2026-09-25). `tools/registry_attest.py` ships in the kit and
    # is installed by BOOTSTRAP step 4d, while NO gate named it and NO gate imported it — measured
    # 0 and 0 at n=1130. That is the decorative-instrument hole this project exists to close: file
    # presence reads as adoption. REQUIRED because the gate is byte-paired into TEMPLATE, so a
    # manifest that omitted it would let a factory drop the runner and keep the file
    # (issue #107, ruling n=639).
    "test_registry_attest.py",
    # Added with its registration (issue #107, ruling n=639). It was ALREADY shipped by
    # the template — byte-paired at `tests/test_template_sync.py` — while no runner ran it
    # and no manifest named it, so every factory carried the file and none executed it.
    # REQUIRED is the correct grain and OPTIONAL is not: a manifest that omitted a paired
    # gate would let a factory drop the runner and keep the file.
    "test_registry_render.py",
    "test_roadmap_transition.py",
    # Added with its registration (board #430, ruling n=2777). REQUIRED is the correct grain
    # and OPTIONAL is not: its requirement is declared by `docs/measurement-procedure.md`,
    # which the kit ships, and its LIVE population is this factory's `evidence/scores/` -- a
    # bootstrapped factory has none, so it checks nothing and SAYS SO rather than reding, and
    # its procedure-coupling leg asserts `docs/measurement-procedure.md` §5.3's own clause markers wherever the procedure is
    # present. Its predicate and its probes are pure over synthetic text. It is byte-paired
    # with a TEMPLATE copy, so the manifest grain is what keeps a factory from dropping the
    # runner and keeping the file. THE MECHANISM IT GUARDS: `docs/measurement-procedure.md` §5.3's mandatory measurable-count
    # disclosure landed with NO gate reading it -- the sibling `test_score_artifact_sections.py`
    # asserts the family view's PRESENCE and cannot read its arithmetic -- so a mean computed
    # over a reduced population was indistinguishable from one computed over the whole family.
    "test_score_artifact_measurable.py",
    # Added with its registration (#566, ruled at n=4320, dispatched at n=4328). REQUIRED is
    # the correct grain and OPTIONAL is not: every probe drives a SYNTHETIC repository the
    # fixture BUILDS (three commits, the third orphaned by a hard reset), so it reads no live
    # board, no fleet manifest and no box-local fixture, and it passes in a bootstrapped
    # factory exactly as it does here. Its ONE live-tree dependency is the scores directory
    # and the boundary declaration, and both are handled the way `tests/ledger_boundary.py`
    # exists to enforce -- an ABSENT declaration SKIPS with its reason, a MALFORMED one
    # FAILS, and a tree with no scores artifact to judge skips rather than passing vacuously.
    # It is byte-paired with a TEMPLATE copy, so the manifest grain is what keeps a factory
    # from dropping the runner and keeping the file. THE MECHANISM IT GUARDS: a round
    # artifact is written before the push and the catch-up rebase rewrites every sha it
    # created, so a citation recorded at write time is dead BY CONSTRUCTION -- it happened
    # twice (`ea7f357d`, then `48244053` and `686aae47`) and nothing asserted the property.
    # THE NEAR-MISS IT HOLDS OPEN: `48244053` is ALL DIGITS, so the obvious "skip all-digit
    # tokens" filter drops the exact defect the gate exists to catch.
    "test_score_artifact_citations.py",
    "test_score_artifact_sections.py",
    "test_score_gate_recorded.py",
    "test_single_writer.py",
    # Added with its registration (issue #71, ruling n=455 clause 3). REQUIRED is the correct
    # grain and OPTIONAL is not, and the deciding fact is the same one that put
    # `test_reconstructed_claim_declared.py` in this tuple: its boundary is FORWARD-ONLY. The rule
    # governs commits at or after the instant a factory declares, nothing is ever backfilled,
    # and a commit is immutable — so a factory that ships the gate OPTIONAL and omits it
    # writes its next law change ungoverned and can never repair that, because the record a
    # later gate would need is the commit it did not check. The counter-argument, that a
    # factory which keeps its version line honest carries a gate that always skips, describes
    # every gate whose population is an event: it skips with a STATED reason, and a missing
    # boundary key means no declaration rather than a silent pass. It is byte-paired with a
    # TEMPLATE copy, so the manifest grain is what keeps a factory from dropping the runner
    # and keeping the file.
    "test_skill_version_contract.py",
    "test_subject_form.py",
    "test_telemetry_reader_registry.py",
    # Added with its registration (board #488, ruled n=3332). REQUIRED is the correct grain:
    # the CLASS it guards is a property of the KIT, not of this factory — a factory that adds
    # a gate under `TEMPLATE/` inherits exactly the obligation this tree has, and the gate
    # proves it by RUNNING the candidate with `cwd=TEMPLATE` rather than inspecting it. It
    # reads no live board, no fleet manifest and no box-local fixture: its subject is the
    # staged index plus the shipped tree's own audit and skip surfaces, so it passes in a
    # bootstrapped factory exactly as it does here. Byte-paired with a TEMPLATE copy, so the
    # manifest grain is what keeps a factory from dropping the instrument and keeping the
    # shipped gates it was supposed to watch.
    "test_template_gate_pairing.py",
    "test_template_integrity.py",
    # Added with its registration (board #235). REQUIRED is the correct grain: the gate scans
    # `tools/*.py`, which every factory has, so it passes in a bootstrapped factory exactly
    # as it does here, and it reads no live board, fleet manifest or box-local fixture. It is
    # byte-paired with a TEMPLATE copy, so the manifest grain is what keeps a factory from
    # dropping the gate and keeping the tool it guards.
    "test_audit_undefined_names.py",
    # Added with its registration (G3 in the surface inventory; q15 ruled 2026-09-30).
    # REQUIRED is the correct grain and OPTIONAL is not, for the deciding fact the entries
    # around it state: the gate drives the leg against THROWAWAY directories under a temp
    # root, so it reads no live board, no fleet manifest and no box-local fixture, and it
    # passes in a bootstrapped factory exactly as it does here. It is byte-paired with a
    # TEMPLATE copy, so the manifest grain is what keeps a factory from dropping the runner
    # and keeping the file. THE MECHANISM IT GUARDS: the build residue pytest and ruff
    # create is SELF-IGNORING — each writes a `.gitignore` of `*` into its own cache — so it
    # is absent from `git status`, excluded from the manifest as transient and outside the
    # scratch glob, and NO leg of `tools/hygiene.py` could see it. The owner ruled the class
    # DECLARED OUT rather than reaped, so the remedy is a printed population on every run:
    # without this gate a factory would carry that declaration with nothing measuring it,
    # which is the dead text P29 names.
    "test_hygiene_build_residue.py",
    # G2 (q13, 2026-10-02): the declaration cross-sweep. The `docs/*.json` files are the
    # factory's debt register, and a stale exemption reads as a live grant while granting
    # nothing -- so an entry whose target no longer exists must be REPORTED. Report-only
    # (`removes: no`), asserted structurally; each surface's own tool keeps its write path.
    "test_hygiene_declaration_sweep.py",
    # G5 (q13, 2026-10-02): the placement map. `ONTOLOGY.md` states the naming half only
    # as patterns; nothing answered "is this file in the folder its content belongs to",
    # so a misplaced file read clean everywhere. Report-only (`removes: no`), asserted
    # structurally; the map is checked against the TREE, so an undeclared directory is
    # reported rather than absorbed.
    "test_hygiene_placement.py",
    # G6 (q13, 2026-10-02): stale directories outside the namespace. The reaper's glob is
    # the whole of its vision, so a worktree this factory created at any other path is
    # invisible to it -- `git worktree add` names the path, so `/tmp/af-223` and
    # `/tmp/af-225/wt` are both ours and neither matches. Report-only (`removes: no`),
    # asserted structurally; the census is git's own and the population is shown to move.
    "test_hygiene_stale_dirs.py",
    # G7 (q13, 2026-10-02): evidence supersession. `evidence/` is append-only history, so
    # which snapshot governs is stated in PROSE -- and measured 2026-10-02 there is not one
    # mechanical `superseded_by` marker in the tree. The leg reads the declared naming
    # convention AND a prose successor notice, both failing differently; a tie at the newest
    # date is a set of CURRENT siblings, not a supersession. Report-only (`removes: no`),
    # asserted structurally; a marker naming nothing is its own debt, reported separately.
    "test_hygiene_evidence_supersession.py",
    # G8 (#504, 2026-10-17): branch occupancy. The worktree census has always parsed each
    # tree's `branch` and NO leg read it, so two trees on one branch was invisible to every
    # leg -- while it silently corrupts the tree the whole factory reads: when the second
    # tree commits, the branch ref moves and the SHARED tree's HEAD re-points under its own
    # index, rendering a published ledger row as a staged deletion in a tree that lost
    # nothing. Report-only (`removes: no`), asserted structurally (no subprocess, no write);
    # the leg is shown to FIRE on a contended census and to read clean on the same census
    # minus one tree, so a predicate that flags everything cannot pass.
    "test_hygiene_branch_occupancy.py",
    # Added with its registration (board #270, ruled n=1925, dispatched n=1927). REQUIRED is
    # the correct grain and OPTIONAL is not, for the deciding fact the entries around it
    # state: the gate reads `evidence/ledger.jsonl` plus kit files loaded BY PATH -- the
    # predicate module and the live leg's own `resolve_ruling_issue`, both pure over their
    # arguments -- so it reads no live board, no fleet manifest and no box-local fixture, and
    # it passes in a bootstrapped factory exactly as it does here. Its writer probe runs
    # `tools/rule.py --dry-run`, which is HERMETIC by construction: it resolves no `gh` and
    # no `git remote`, so the probe cannot fail for a network reason. It is byte-paired with
    # a TEMPLATE copy, so the manifest grain is what keeps a factory from dropping the runner
    # and keeping the file. THE MECHANISM IT GUARDS: a ruling is two acts in two surfaces --
    # a board comment and a ledger `ruling` row -- and until #270 nothing bound them, so they
    # diverged 11 times, then 13 while the board-ruling leg watched. A reader does not
    # prevent; this gate is the ROW side of the pairing that `tools/rule.py` writes.
    "test_ruling_row_recorded.py",
    # Added with its registration (board #262, ruled n=2246, dispatched n=2247). REQUIRED is
    # the correct grain and OPTIONAL is not, for the deciding fact the entries around it
    # state: the predicate is PURE over a tree -- it reads `evidence/ledger.jsonl`, the
    # boundary declaration and `tools/field_predicate.py`, with no live board, no fleet
    # manifest and no box-local fixture -- and every probe drives a synthetic tree under a
    # temp directory, so it passes in a bootstrapped factory exactly as it does here. Its
    # live leg SKIPS with a stated reason where the factory has declared no boundary, which
    # is the state a factory that has not adopted the invariant is legitimately in. It is
    # byte-paired with a TEMPLATE copy, so the manifest grain is what keeps a factory from
    # dropping the runner and keeping the file. THE MECHANISM IT GUARDS: the ledger is the
    # one surface whose rows cite by section number and are never re-read out of tree, so a
    # bare number in a row resolves against no document at all -- measured when the item was
    # filed, 149 of 219 citations (68%) named nothing, and one of them asserted a remedy
    # against a section of a document that holds no such thing (#184). The shipped
    # citation gate keeps ONE population and ONE predicate and its `SCOPE_DIRS` is
    # UNCHANGED: the ledger sits outside it by a DIRECTORY BOUNDARY, so it gets its own
    # leg with the ledger's own gate set (`docs/instruments/ledger.md` section 5).
    "test_ledger_citation_declared.py",
    # Added with its registration (board #454, ruling n=3024, intake n=3023). REQUIRED is the
    # correct grain and OPTIONAL is not, for the deciding fact the entries around it state:
    # the gate is PURE over the tree -- it reads the declared routing surfaces and drives
    # SYNTHETIC claim units in its probes, with no live board, no fleet manifest and no
    # box-local fixture -- so it passes in a bootstrapped factory exactly as it does here.
    # It is byte-paired with a TEMPLATE copy, so the manifest grain is what keeps a factory
    # from dropping the runner and keeping the file. THE MECHANISM IT GUARDS: the owner
    # order of 2026-10-09 retired the issue-routing discriminator -- EVERY OpenCrabs binary
    # issue goes to the fork board, upstream `opencrabs/opencrabs` receives PULL REQUESTS
    # ONLY -- and four live surfaces went on restating the RETIRED routing (binary defects
    # upstream), because the class had NO observer: the rework log's #305 entry states the
    # bound, "no gate compares these prose surfaces". A restatement that no gate reads is
    # law drift with no failing signal, which is why this gate's population is DECLARED and
    # its probes are the defect's own pre-fix bytes -- a gate that never looked cannot pass.
    "test_issue_routing_surfaces.py",
    # Added with its registration (issue #79, ruling n=531, dispatch n=532). REQUIRED is the
    # correct grain and OPTIONAL is not, for the deciding fact the entries around it state:
    # the gate is PURE over the tree -- it DISCOVERS the law files the tree ships with a
    # filesystem walk and drives SYNTHETIC trees in its probes, with no live board, no fleet
    # manifest and no box-local fixture -- so it passes in a bootstrapped factory exactly as
    # it does here. Its profile leg reads a surface OUTSIDE the tree, and that is handled by
    # SKIPPING WITH ITS STATED REASON unless a profile root is supplied (the discipline
    # `tests/ledger_boundary.py` exists to enforce after #76/#78), so the live binding is
    # upheld by a patrol rather than asserted by a gate that cannot reach it. It is
    # byte-paired with a TEMPLATE copy, so the manifest grain is what keeps a factory from
    # dropping the runner and keeping the file. THE MECHANISM IT GUARDS: the template
    # PRESCRIBES a profile skill symlink (`BOOTSTRAP.md`, the harness-link step) and shipped
    # NO mechanism anywhere that verified it, so a factory could bootstrap, pass every gate,
    # and have its law never load at runtime -- a codified law with no active process and no
    # deterministic gate upholding it, which is the failure P29 names. The surface is a
    # DECLARED manifest (`docs/harness-bindings.json`), never a derivation over the repo's
    # own `skills/` directory: a derivation sees only what EXISTS, and the property under
    # test is that a load path is OWED -- the repo directory is empty exactly when the
    # factory has not yet created one, so a gate keyed on it returns the empty set and passes
    # on the one case that motivated the finding.
    "test_harness_bindings.py",
    # Added with its registration (issue #271, ruled by HQ 2026-10-02T18:21:56Z). REQUIRED is
    # the correct grain and OPTIONAL is not, for the deciding fact the entries above state:
    # the gate is PURE over the tree -- it reads the instrument's law and the SKILL.md §State — every surface has one writer pointer,
    # drives its metric probes on a FIXTURE store, and SKIPS its SKILL.md §State — every surface has one writer leg by name where the
    # root-only `skills/meta-factory/SKILL.md` is absent -- so it passes in a bootstrapped
    # factory exactly as it does here. Its only outside-tree read is the LIVE store, and that
    # lives in `tools/intake_metric.py`, which returns NOT RUN with its reason rather than
    # failing, the discipline #68 established for a reader whose store a member tree has no
    # reason to carry. THE MECHANISM IT GUARDS: nothing separated an OWNER decision from an
    # INTERNAL one before it reached the register, so four of the five answers in the measured
    # burst (q21, q23, q24, q26) had to decline the question as internal -- and SKILL.md §State — every surface has one writer defines
    # the OPEN-QUESTION COUNT as the human-gate metric, so each mis-routed question inflated
    # the owner's queue by exactly its own volume with nothing measuring the leak.
    "test_question_intake.py",
    # Added with its registration (board #503, ordered by the ruling on #502). REQUIRED is
    # the correct grain: the gate probes a PURE predicate over a synthetic FACTS dict and
    # builds its one real repository under a temp directory, so it reads no live board, no
    # fleet manifest and no box-local fixture, and passes in a bootstrapped factory exactly
    # as it does here -- including a factory that has declared no binding at all, where the
    # tool prints NOT RUN with its reason rather than a clean verdict. It is byte-paired with
    # a TEMPLATE copy, so the manifest grain is what keeps a factory from dropping the
    # instrument and keeping the gate that would judge nothing. THE MECHANISM IT GUARDS: the
    # tree serving a profile's law binding is a shared working tree that nothing fetches into,
    # so its currency was owned by nobody and two crons computed against a ledger 812 rows
    # behind; the tool that repairs it may move ONLY by `--ff-only`, and this gate proves the
    # refusal fires before it proves the move works.
    "test_binding_sync.py",
    # Added with its registration (#526, ruled at ledger n=3908). REQUIRED is the correct
    # grain: the gate drives a HERMETIC fixture pair under a temp directory — a declaration
    # naming only the eight instrument lanes must exit 1, the same fixture widened by the six
    # core claim lanes must clear, an empty declaration must skip with its reason printed — so
    # it reads no live board, no fleet manifest and no box-local fixture, and passes in a
    # bootstrapped factory exactly as it does here. It reads THIS tree's declared vocabulary
    # only to print its population; a factory that has declared no event skips, stated. It is
    # byte-paired with a TEMPLATE copy, so the manifest grain is what keeps a factory from
    # dropping the detector and keeping the vocabulary it would have judged. THE MECHANISM IT
    # GUARDS: a DECLARED event has no core matrix row, so its `by_event` entry is its ENTIRE
    # population — and the vacuity pin beside it can see an event that authorizes NOBODY,
    # never one that authorizes 8 of 14. Measured twice (#462 conversion, #461 release), both
    # by measurement and neither by a gate.
    "test_declared_event_population.py",
    # Added with its registration (issue #542, ruling n=4071). REQUIRED is the correct grain
    # and OPTIONAL is not: the gate walks `tests/test_*.py` and parses them with `ast`, so it
    # reads no live board, no fleet manifest and no box-local fixture, and it passes in a
    # bootstrapped factory exactly as it does here -- a factory needs it MORE, because it
    # inherits the pytest-family gates whose documented invocation executes nothing. It is
    # byte-paired with a TEMPLATE copy, so the manifest grain is what keeps a factory from
    # dropping the detector and keeping the files it was meant to police. THE MECHANISM IT
    # GUARDS: `python3 tests/<name>.py` on a file with no `__main__` block imports the module
    # and runs NO test, reporting rc=0 with zero bytes of output -- indistinguishable from a
    # pass to every reader, log and lane that pipes it. Measured at three wrong diagnoses in
    # one night on `tests/test_hygiene_placement.py`, which was RED and correct on main while
    # the script form reported it green three times.
    "test_gate_direct_invocation.py",
    # Added with its registration (issue #324, ruled n=5171/n=5172). REQUIRED is the correct
    # grain: the gate drives SYNTHETIC ledgers under a temp directory -- no live board, no
    # fleet manifest, no box-local fixture -- so it passes in a bootstrapped factory exactly
    # as it does here, and its one live reading is REPORTED, never asserted, because the
    # figure is a property of an instant. It is byte-paired with a TEMPLATE copy, so the
    # manifest grain is what keeps a factory from dropping the runner and keeping the file.
    # THE MECHANISM IT GUARDS: `check_cadence_integrity` took the newest `run`/`score` row of
    # ANY kind, so a patrol-park row (n=5170, 31.7 h) answered for a self-audit last stamped
    # 46.23 days earlier (n=2027). The audit was RED, and the figure it printed described a
    # different process than the one it named -- a number travelling with the wrong predicate,
    # which reads as a measurement of the duty while measuring its neighbours.
    "test_audit_cadence.py",
    # Added with its registration (#651, ruled this turn). REQUIRED is the correct grain: the
    # gate drives a SYNTHETIC module under a temp directory plus the tree's own declared
    # manifest, reads no live board, no fleet manifest and no box-local fixture, and its one
    # live reading is the tree's registered population, so it passes in a bootstrapped factory
    # exactly as it does here. It is byte-paired with a TEMPLATE copy, so the manifest grain is
    # what keeps a factory from dropping the runner and keeping the file.
    # THE MECHANISM IT GUARDS: a gate's declared worst case must sit strictly inside its own
    # wall -- `sum(child timeouts) < budget_sec`. Without an observer the sum drifts upward one
    # literal at a time: tests/test_fixture_lifetime.py reached 1980.0 s against a 249.99 s wall
    # (7.9203x) while every individual site looked defensible, so NO child timeout could fire
    # before the wall censored the gate and a hung child produced no verdict at all. The sum is
    # the bound, never the per-site value: the regime that produced the censored run is one
    # where several children crawl at once.
    "test_gate_child_budget.py",
)

# Gates the template does NOT ship, each with the reason it is not required. Stated rather
# than merely omitted — the discipline `TOOL_INVOCATION_NOTE` already applies, so the
# optional set is PRINTED WITH ITS REASON and an omission is never implied away (Part 4).
#
# `test_close_row_revision.py` and `test_score_gate_recorded.py` were the first two entries
# here, held against n=432 Part 5's propagation order. That order is now EXECUTED: ruled at
# n=515 clause 4 in its DECLARED-factory-parameter form, both files moved into
# REQUIRED_GATES and gained their TEMPLATE copys in one change (issue #78). Nothing is
# held here any more, so every entry below is a settled classification.
#
# `test_registry.py` was held here for the same reason and has now moved the same way: the
# fleet it hardcoded is a DECLARED manifest (`registry/fleet.json`) rather than six dicts in
# the tool, so it passes in a bootstrapped factory that has declared its own fleet and
# enrolled its own fragment. It moved into REQUIRED_GATES in the change that shipped
# `TEMPLATE/registry/`, which is the condition its own entry named.
OPTIONAL_GATES: dict[str, str] = {
    "test_shipped_mechanism_law.py": (
        "REPO-SIDE BY CONSTRUCTION (board #170). It asserts a property of the tree the deliver "
        "HANDS OUT — that the shipped law STATES the preconditions of the mechanisms the kit "
        "ships — so it reads TEMPLATE/SKILL.md.tmpl and TEMPLATE/tools/*, and a bootstrapped "
        "factory has neither. It is therefore not a PAIRS entry, not in registry/kit.json, and "
        "NOT REQUIRED: a member inherits the CORRECT law from the template, so the harm is "
        "created here and is caught here. The class it guards had no observer at all — the "
        "template carried the patrol's receipt legs with 0 of their five precondition clauses "
        "stated, measured 2026-09-28, against 1/1/1/2 in the live law — because the two law "
        "files are deliberately not byte-paired and test_template_sync is clean over them BY "
        "CONSTRUCTION."
    ),
    "test_shipped_audit_runs.py": (
        "REPO-SIDE BY CONSTRUCTION (board #199). It runs the SHIPPED tree's own audit, so it "
        "cannot live in that tree — there is no nested TEMPLATE for it to run. It is therefore "
        "not a PAIRS entry, not in registry/kit.json, and NOT REQUIRED: a bootstrapped factory "
        "has no shipped tree, and the gate states that skip rather than reding. The class it "
        "guards is the one nothing else could see — the 65 gate registrations in "
        "TEMPLATE/tools/audit.py that nothing executed, five of which were found red by hand "
        "in a single day."
    ),
    "test_gate_select_kill_rows.py": (
        "REPO-SIDE BY CONSTRUCTION (board #641, ruling n=5018). It drives the derived "
        "runner's kill rows end to end: a real budget kill, the durable subprocess-ledger "
        "row it must leave, and tools/gate_budget_rederive.py's READ-ONLY contract over "
        "that store. gate_budget_rederive.py is deliberately NOT kit-shipped (it reads the "
        "factory's own evidence/subprocesses/ store), so the test has no TEMPLATE twin and "
        "is NOT REQUIRED — a member tree has neither the tool nor the store, and the audit "
        "is_file-guard states that skip rather than reding."
    ),
    "test_law_coverage.py": (
        "PARAMETERIZE FIRST (n=432 Part 5) — hardcodes skills/meta-factory/SKILL.md and "
        "would RED in a bootstrapped factory."
    ),
    "test_session_bindings.py": (
        "PARAMETERIZE FIRST (n=432 Part 5) — hardcodes skills/meta-factory/SKILL.md, and "
        "additionally requires >=4 lane rows the template's SKILL.md.tmpl does not carry."
    ),
    "test_synthesize_interface.py": (
        "meta-factory-only (n=432 Part 5) — its subject tool tools/synthesize_insights.py "
        "is live-only and does not ship."
    ),
    "test_synthesize_insights.py": (
        "meta-factory-only — its subject tool tools/synthesize_insights.py is live-only and "
        "does not ship, the same reason its sibling test_synthesize_interface.py is OPTIONAL. "
        "It carries the fixture-driven non-vacuity proofs for #166 and #168, so it is "
        "DECLARED rather than left to a by-hand run: a probe the audit never executes is "
        "dead text."
    ),
    "test_gate_budget_declared_mode.py": (
        "meta-factory-only — its subject tool tools/gate_budget_rederive.py is live-only and "
        "does not ship (it is absent from registry/kit.json's file set, so a bootstrapped "
        "factory has no re-derivation leg to guard). It carries the #615 invariant: an entry "
        "whose OWN declaration names more than one basis mode can never be re-derived from a "
        "single sample of a mode its note does not name. Before it, the live entry for "
        "tests/test_ledger_no_shrink.py declared itself bimodal in prose — 'a warm sample ... "
        "kills every cold run with NO VERDICT' — and the one consumer that would act on that "
        "declaration could not read it: grep for basis_note in the tool returned ZERO hits, "
        "and the entry was re-derived 550.91 -> 9.19 on a warm sample. The gate is DECLARED "
        "rather than left to a by-hand run because its arms are the only proof the hold "
        "fires, and one mutant arm reproduces the exact collapse to keep that true."
    ),
    "test_insights_author.py": (
        "meta-factory-only (owner order 2026-09-28) — its subject tool tools/insights.py is "
        "live-only and does not ship, the same reason both synthesizer siblings above are "
        "OPTIONAL. It carries the probes for the AUTHOR field's three failure modes: an "
        "append that accepts a blank, a verify that passes one, and a derivation that "
        "defaults instead of refusing. Every probe is fixture-driven, because the live "
        "register IS the artifact under measurement."
    ),
    "test_insights_audience.py": (
        "meta-factory-only (owner order 2026-09-28) — its subject tool tools/insights.py is "
        "live-only and does not ship, the same reason its author sibling above is OPTIONAL. "
        "It carries the probes for the AUDIENCE field — the reader a claim has outside this "
        "factory, which is what routes it to a publishing surface — and for the RETIREMENT of "
        "the `class` axis that field replaced (kept as history, validated against nothing). "
        "Three failure modes: an append that accepts a missing audience, an append that "
        "accepts an unknown one, and a verify that passes a stored blank while still "
        "accepting a legacy key-less row. It also guards the `set_audience` backfill's "
        "additive contract, which is what makes the 33-row migration a migration and not a "
        "rewrite. Every probe is fixture-driven, because the live register IS the artifact "
        "under measurement."
    ),
    "test_insights_status.py": (
        "meta-factory-only (owner order 2026-09-28) — its subject tool tools/insights.py is "
        "live-only and does not ship, the same reason its author and audience siblings above "
        "are OPTIONAL. It carries the probes for the STATUS field, the WORKFLOW axis: that a "
        "new entry OPENS at `pending` and is stamped, that a blank or unknown status is "
        "refused at the append, that `status_at` travels WITH the status, that verify rejects "
        "a stored blank or an unstamped status while still accepting a legacy key-less row, "
        "that a transition rewrites the label and NOTHING else, that the routing group and "
        "the status stay orthogonal, and the two laws that bind them together — a publishing "
        "row names its `surface` and no other row does, and a publishing row is `public` "
        "while an HQ row is `process: yes`. Every probe is fixture-driven, because the live "
        "register IS the artifact under measurement."
    ),
    "test_insights_gate_recorded.py": (
        "meta-factory-only (OWNER ORDER 2026-09-28: 'this insights tool should not be a part of "
        "the kit — it's the meta factory's subject matter only'). It was REQUIRED and shipped "
        "as the one insights surface in the kit; that is now withdrawn. The register is this "
        "factory's own subject matter, so a bootstrapped factory has no such artifact to "
        "govern — the template's own doctrine already says so (`TEMPLATE/docs/addons/domain/"
        "stories.md` classes `tools/insights.py` and `evidence/insights.jsonl` as 'the factory "
        "creates it'), and this gate joining the kit contradicted it. Its subject is "
        "`evidence/insights.jsonl`, which never shipped, so the member inherited a boundary "
        "parameter it had no artifact to apply. It stays REGISTERED and GREEN here, by the "
        "same presence-guard idiom every factory-local gate uses, and its reason for the "
        "move is the owner's — not the 'parameterize first' class the two entries above carry."
    ),
    "test_template_sync.py": (
        "meta-factory-only (n=432 Part 5), self-documented — a copy of a pair-guard would "
        "need its own pair-guard."
    ),
    "test_kit_manifest.py": (
        "meta-factory-only (plan 2646d31a step 9) — its POPULATION is `TEMPLATE/`, the "
        "reference manifest of the shipped kit. A bootstrapped factory has no TEMPLATE/ "
        "tree, so there is no manifest for it to agree with; it is this factory's own "
        "instrument for measuring what every member has ported, and it skips with that "
        "reason rather than passing silently."
    ),
    "test_kit_deliver.py": (
        "meta-factory-only (plan 2646d31a step 7) — its subject tool tools/kit_deliver.py "
        "is the TRANSPORT that hands a member an update, and it does not ship: a member "
        "delivers to nobody, so a member running this gate would be exercising a tool it "
        "is not supposed to carry. Same grain as test_kit_manifest.py, and declared here "
        "rather than left to a by-hand run so its twelve arms actually execute."
    ),
    "test_kit_names.py": (
        "meta-factory-only (plan 2646d31a step 10) — its POPULATION is the other trees, read "
        "through `registry/fleet.json`. A member does not sweep the fleet, so it has neither "
        "the tool (`tools/kit_names.py`, repo-side and unshipped) nor the population. It is "
        "this factory's instrument for measuring naming criterion 2 (non-conflicting) against "
        "the fleet rather than against this repo alone, which is the only way a name meaning "
        "two different instruments in two trees can be seen at all."
    ),
    "test_kit_census.py": (
        "meta-factory-only (plan 2646d31a step 9) — its POPULATION is the five MEMBER "
        "repositories, read through `registry/fleet.json`. A member does not sweep the "
        "fleet, so it has neither the tool (`tools/kit_census.py`, repo-side and unshipped) "
        "nor the population; it is this factory's instrument for publishing what every "
        "member has adopted, and the artifact is what a plan is corrected against. Its "
        "verdict is a REFUSAL when the leg reached no member, so an absent fleet fails "
        "loudly rather than publishing an empty census that reads as a clean one."
    ),
    "test_kit_surfaces.py": (
        "meta-factory-only (issue #214) — its POPULATION is `TEMPLATE/tools/`, and the tool "
        "it judges (`tools/kit_surfaces.py`) is one of the five root-side executables that "
        "do not ship (docs/instruments/kit.md section 2.1): the manifest is 100% "
        "TEMPLATE-rooted, so a member has neither the tool nor the tree it sweeps. It is "
        "this factory's own gate for the surface census, and it exists because that census "
        "was run by NOTHING until #214 — an instrument whose verdict reaches no consumer is "
        "indistinguishable from one that passes, which is how an S1 predicate that could "
        "never match a hyphenated tool survived as its own headline red."
    ),
    "test_kit_questions_homes.py": (
        "meta-factory-only (issue #188 step 2) — its POPULATION is the copy of the "
        "questions register an owner's tap EXECUTES, which `/opt/questions/backend.py` "
        "resolves through `tools/kit_census.py`, repo-side and unshipped. A member has no "
        "such copy, so it has neither the tool nor the population. It was this factory's "
        "gate for the RETURN leg nothing owned: a fix landed on "
        "`TEMPLATE/tools/questions` alone while a second, per-profile copy kept the "
        "pre-fix refusal for two days (#183 -> #188). Since 2026-12-31 the register has ONE "
        "home: the store moved to `~/oc-questions/state` (ONE_HOME_STORE), opencrabs-dev "
        "was de-vendored (#460) and `/root/opencrabs-skill` does not exist, so the copy the "
        "tap executes IS `TEMPLATE/tools/questions`. Its two-home line-by-line diff is "
        "therefore retired and the gate asserts the ONE-HOME IDENTITY instead: exactly one "
        "candidate, that candidate IS the template home and lies UNDER `TEMPLATE/tools`, "
        "and it is an executable regular file — a path outside that directory is a RED "
        "naming the path, which is what catches a second home coming back."
    ),
}

REQUIRED_PREDICATE = (
    "every gate in REQUIRED_GATES — the manifest derived from what the template ships as a "
    "declared gate — must be PRESENT as a file in the tree, and each absent one FAILS naming "
    "it. The manifest must also EQUAL the template's declared-gate inventory, so the two "
    "cannot drift; that leg is meta-factory-only and skips where no TEMPLATE/ tree exists."
)

def required_gate_problems(
    tests_dir: Path, required: tuple[str, ...] = REQUIRED_GATES
) -> tuple[list[str], dict]:
    """Direction 3: every gate in the manifest must be PRESENT in this tree.

    The audit is fail-soft by construction — it registers a gate only when its file exists,
    so an absent gate is invisible to it and the run reads HEALTHY over a shrunken suite
    (issue #68; measured at /root/inferhub-watch, where 2 gates ran and the verdict was
    still `rc=0 HEALTHY`). This predicate makes the absence LOUD, and it fails NAMING the
    file so the reader does not have to diff two inventories to find it.
    """
    problems: list[str] = []
    present: list[str] = []
    absent: list[str] = []
    for name in required:
        if (tests_dir / name).is_file():
            present.append(name)
        else:
            absent.append(name)
            problems.append(
                f"required gate tests/{name} is ABSENT — the template ships it, so every "
                f"bootstrapped factory must carry it, and an absent gate is not a passing "
                f"gate (P29, issue #68)"
            )
    report = {"required": list(required), "present": present, "absent": absent}
    return problems, report

def manifest_drift_problems(
    template_tests_dir: Path, required: tuple[str, ...] = REQUIRED_GATES
) -> tuple[list[str], dict]:
    """The coupling leg: the manifest must EQUAL the template's declared-gate inventory.

    META-FACTORY ONLY, and SKIPPED rather than failed when there is no template tree to
    compare against — a bootstrapped factory has no `TEMPLATE/`, which is exactly why
    n=432 Part 3 makes this leg the meta-factory's. The TEMPLATE copy of this module
    resolves its own repo root to `TEMPLATE/`, so the path it would look for does not exist
    there and the leg skips itself without special-casing.
    """
    if not template_tests_dir.is_dir():
        return [], {
            "skipped": True,
            "reason": "no TEMPLATE tree — this leg is meta-factory-only (n=432 Part 3)",
            "manifest": sorted(required),
        }
    shipped = sorted(path.name for path, _ in declared_gates(template_tests_dir))
    manifest = sorted(required)
    problems: list[str] = []
    for name in sorted(set(shipped) - set(manifest)):
        problems.append(
            f"the template ships tests/{name} as a declared gate but the manifest omits it "
            f"— every factory inherits it, so derivation makes it required (n=432 Part 1)"
        )
    for name in sorted(set(manifest) - set(shipped)):
        problems.append(
            f"the manifest requires tests/{name} but the template does not ship it as a "
            f"declared gate — a required gate the template omits is unadoptable (P29)"
        )
    report = {
        "skipped": False,
        "manifest": manifest,
        "template_shipped": shipped,
    }
    return problems, report

def optional_gate_lines() -> list[str]:
    """The optional set with its reasons, ready to print (n=432 Part 4)."""
    return [
        f"not required: tests/{name} — {reason}"
        for name, reason in sorted(OPTIONAL_GATES.items())
    ]

def declared_splits(path: Path) -> tuple[dict[str, list[str]], list[str], bool]:
    """(splits, problems, read) — retired mechanism name -> the files now carrying it.

    A SPLIT is the one event that retires a FILE NAME without retiring the MECHANISM: a
    gate too large to measure was divided into leg-scoped gates, and every row of law
    that named the undivided file is still TRUE — the probes those rows cite still run,
    in the successors. Rewriting the rows would be a fabrication twice over: they record
    what prevented the defect at the time, and which leg now carries which probe is not
    derivable from a row whose cell names no function. Matching the retired name by a
    GLOB is worse — a pattern that resolves to nothing still passes, which is the
    exempt-by-silence class ruled at n=571.

    So the division is DECLARED here and VALIDATED: every successor must EXIST under
    `tests/` and be REGISTERED (asserted by the caller, which owns the run list), and the
    retired file must be GONE. Three shapes are refused as problems rather than resolved:

      * a retired file still present — the entry claims a division that has not happened,
        so the store is stale debt sitting there looking live;
      * fewer than two successors — that is a RENAME wearing the word split, and a rename
        is followed in the law, never laundered through a store;
      * an entry missing `issue` or `date` — an entry nobody can check is forgiveness.

    An ABSENT file is the empty state, not a failure: a bootstrapped factory carries no
    such store until it splits something, and `read=False` says so rather than letting a
    skipped read look like a clean one.
    """
    if not path.is_file():
        return {}, [], False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {}, [f"mechanism-splits store is unreadable: {exc}"], True
    if not isinstance(data, dict) or not isinstance(data.get("splits"), list):
        return {}, ["mechanism-splits store carries no `splits` list"], True

    splits: dict[str, list[str]] = {}
    problems: list[str] = []
    for index, entry in enumerate(data["splits"], 1):
        where = f"mechanism-splits entry {index}"
        if not isinstance(entry, dict):
            problems.append(f"{where} is not an object")
            continue
        retired = entry.get("retired")
        if not isinstance(retired, str) or not _SPLIT_FILE.match(retired):
            problems.append(f"{where} carries no `retired` file name")
            continue
        where = f"mechanism-splits entry {index} ({retired})"
        if retired in splits:
            problems.append(f"{where} is declared twice")
            continue
        successors = entry.get("successors")
        if (
            not isinstance(successors, list)
            or len(successors) < 2
            or not all(
                isinstance(s, str) and _SPLIT_FILE.match(s) for s in successors
            )
        ):
            problems.append(
                f"{where} needs `successors` — at least TWO file names, because a "
                "one-successor entry is a rename and a rename is followed, not declared"
            )
            continue
        missing = [
            key
            for key in ("issue", "date")
            if entry.get(key) in (None, "", [])
        ]
        if missing:
            problems.append(
                f"{where} is missing "
                + ", ".join(f"`{key}`" for key in missing)
                + " — an entry nobody can check is forgiveness"
            )
            continue
        splits[retired] = list(successors)
    return splits, problems, True

def law_named_mechanisms(
    rework_path: Path, skill_path: Path | None
) -> tuple[dict[str, list[str]], dict]:
    """(mechanisms, report) — every `test_*.py` a RECORDED LAW names, with provenance.

    `mechanisms` maps a file NAME to the provenance strings that named it, so a failure
    says WHERE the law named it rather than only that something did. The report states
    what was read and what was skipped: a source silently absent would shrink the
    population without saying so, and an unprinted population is the exempt-by-silence
    surface ruled at n=571.

    The two sources are the rework log's `Prevented by` column — section 11 makes that
    log a law surface, and `Prevented by` is its load-bearing column — and the skill's
    own sentences. The column is read through `rt.column_cells`, so a reordered table
    yields a REPORTED reason rather than another column's values.
    """
    mechanisms: dict[str, list[str]] = {}
    report: dict = {
        "rework_read": False,
        "rework_rows": 0,
        "rework_reason": None,
        "skill_read": False,
        "skill_lines": 0,
    }

    if rework_path.is_file():
        report["rework_read"] = True
        rows, reason = rt.column_cells(
            rework_path.read_text(encoding="utf-8"), "Entries", _PREVENTED_BY_HEADER
        )
        report["rework_rows"] = len(rows)
        report["rework_reason"] = reason
        for n, cell in rows:
            for name in _FILE_TOKEN.findall(cell):
                mechanisms.setdefault(name, []).append(f"rework log, Entries row {n}")

    if skill_path is not None and skill_path.is_file():
        text = skill_path.read_text(encoding="utf-8")
        report["skill_read"] = True
        report["skill_lines"] = len(text.splitlines())
        for n, line in enumerate(text.splitlines(), 1):
            for name in _FILE_TOKEN.findall(line):
                mechanisms.setdefault(name, []).append(f"skill line {n}")

    return mechanisms, report

def law_coverage_problems(
    tests_dir: Path,
    audit_path: Path,
    rework_path: Path,
    skill_path: Path | None = None,
    splits_path: Path | None = None,
) -> tuple[list[str], dict]:
    """Direction 4: a mechanism a RECORDED LAW names must be REGISTERED.

    The three directions above read the TREE — what it declares, what the audit runs,
    what the template ships. This one reads the LAW, because a law naming a mechanism
    that is not wired up is the dead text P29 forbids, one step further out.

    Three failure legs, reported DISTINCTLY so a reader can tell them apart:

      (a) named, the file exists, and it is not registered in `tools/audit.py` — the
          mechanism the law relies on does not run.
      (b) named and no such file exists under `tests/` — a DEAD REFERENCE: the law cites
          a mechanism this tree does not carry at all.
      (c) named, gone, and the store `docs/mechanism-splits.json` declares it SPLIT into
          successors that do not all run — a split is only a resolution when EVERY
          successor exists AND is registered, because the law's claim is that the probes
          it cites still run.

    A declared split whose successors all run RESOLVES leg (b) and is printed with the
    successors it resolved to, so the resolution is visible rather than assumed. The store
    is validated in its own right too: an entry whose retired file is still present is
    stale, and a one-successor entry is a rename rather than a split.

    SCOPE BOUND, carried in `LAW_COVERAGE_PREDICATE`: this covers mechanisms a recorded
    law NAMES. The GENERAL case — a test file that should be a gate and is named nowhere
    — is #48, already open, and this direction must not swallow it.
    """
    audit_text = audit_path.read_text(encoding="utf-8") if audit_path.is_file() else ""
    tests_entries, _ = registered_entries(audit_text)
    registered = set(tests_entries)

    mechanisms, report = law_named_mechanisms(rework_path, skill_path)

    problems: list[str] = []

    # The split store sits BESIDE `tests/`, so a caller that hands over a synthetic tests
    # directory gets that tree's own store — and a tree with none simply declares none.
    splits, split_problems, splits_read = declared_splits(
        splits_path
        if splits_path is not None
        else tests_dir.parent / MECHANISM_SPLITS_PATH
    )
    problems += split_problems

    # A law source that EXISTS and cannot be read is not an absent one. Passing here would
    # be the vacuous-green class this repo names: an empty result from an unparsed region
    # is indistinguishable from a region with nothing in it, and only the reason
    # distinguishes them. An ABSENT source is a skip (a bootstrapped factory has no rework
    # log until it writes one) and is reported as "not read", never as a clean read.
    if report["rework_read"] and report["rework_reason"] is not None:
        problems.append(
            "law source unreadable — the rework log is present but its "
            f"`Prevented by` column could not be read: {report['rework_reason']}"
        )

    unregistered: list[str] = []
    dead_reference: list[str] = []
    split_resolved: list[str] = []
    split_broken: list[str] = []
    for name in sorted(mechanisms):
        if name in registered:
            continue
        where = "; ".join(mechanisms[name])
        if (tests_dir / name).is_file():
            unregistered.append(f"{name} — named by {where}")
        elif name in splits:
            # A declared split is a RESOLUTION only when the mechanism the law names is
            # actually running: every successor present AND registered. A split that
            # resolves to a file the audit never runs is a dead reference with extra
            # paperwork, so it fails naming the successor that broke.
            absent = [s for s in splits[name] if not (tests_dir / s).is_file()]
            unrunnable = [
                s
                for s in splits[name]
                if (tests_dir / s).is_file() and s not in registered
            ]
            if absent or unrunnable:
                broken: list[str] = []
                if absent:
                    broken.append(f"absent under tests/: {', '.join(absent)}")
                if unrunnable:
                    broken.append(
                        f"not registered in tools/audit.py: {', '.join(unrunnable)}"
                    )
                split_broken.append(
                    f"{name} — declared split into {', '.join(splits[name])}, but "
                    f"{'; '.join(broken)} — named by {where}"
                )
            else:
                split_resolved.append(f"{name} -> {', '.join(splits[name])}")
        else:
            dead_reference.append(f"{name} — named by {where}, no such file under tests/")

    # The store's own claim is about the TREE, so staleness is judged over EVERY entry,
    # not only over the names a law happens to cite: an entry whose retired file is still
    # present declares a division that has not happened.
    stale_splits = [
        f"{retired} — declared split, but the retired file is STILL present under tests/"
        for retired in sorted(splits)
        if (tests_dir / retired).is_file()
    ]

    problems += [
        f"law-named mechanism not registered in tools/audit.py: {item}"
        for item in unregistered
    ] + [
        f"law-named mechanism's declared split does not resolve: {item}"
        for item in split_broken
    ] + [
        f"mechanism-splits store is stale: {item}" for item in stale_splits
    ] + [
        f"law-named mechanism is a dead reference: {item}" for item in dead_reference
    ]

    report.update(
        {
            "audit_read": audit_path.is_file(),
            "registered": len(registered),
            "named": len(mechanisms),
            "unregistered": unregistered,
            "dead_reference": dead_reference,
            "split_resolved": split_resolved,
            "split_broken": split_broken,
            "stale_splits": stale_splits,
            "law_sources": [
                f"rework log: {report['rework_rows']} row(s) read, reason={report['rework_reason']}",
                (
                    f"skill: {report['skill_lines']} line(s) read"
                    if report["skill_read"]
                    else "skill: NOT READ"
                ),
                (
                    f"mechanism-splits store: {len(splits)} split(s) declared"
                    if splits_read
                    else "mechanism-splits store: NOT READ"
                ),
            ],
        }
    )
    return problems, report

def target_form(text: str) -> str:
    """'pytest' when the file is pytest-style, else 'script'.

    pytest-style is a module-level `def test_*` with NO `__main__` guard. A file carrying
    NEITHER is script-form by the same rule, and that is deliberate: this predicate
    answers what the registration MUST use, not what the file is, and it does not invent
    a third answer it cannot act on.

    A file carrying BOTH is PYTEST-form (#124). The earlier reading — that a both-file
    "runs under either runner", so flagging it would be a false red — was measured FALSE.
    Under the script runner pytest never collects the file, so its module-level
    `def test_*` legs never execute: six registered files carried 99 such legs, every one
    of them dead, and a script runner exits 0 having run nothing, which is
    indistinguishable from passing.
    """
    if _TEST_FUNC.search(text):
        return PYTEST_RUNNER
    return SCRIPT_RUNNER

def runner_form_problems(tests_dir: Path, audit_path: Path) -> tuple[list[str], dict]:
    """Direction 5: a registration must be able to RUN its target.

    A registration the audit cannot actually run is not a gate. The runner comes from the
    append's argv; the target's shape comes from its own text. When the target is
    pytest-style and the registration is script form, the append invokes the file as a
    script, pytest never collects it, and every `def test_*` inside is DEAD — the file
    exits 0 having run nothing, which is indistinguishable from passing.

    ONE-WAY BY DESIGN, and the reason is the COST ASYMMETRY rather than taste: a both-file
    registered under pytest loses only its `main()` — pytest runs the module-level legs
    and never executes the `__main__` guard — and `main()` in these files is a GENERIC
    runner that calls every `test_*` and prints, which is exactly what pytest does. So
    that direction loses no assertion and is deliberately NOT reported. Script
    registration loses EVERY leg; pytest registration loses a printer.

    The bound is stated so it is not mistaken for coverage: this direction reports the
    SCRIPT-registration direction only. A target carrying NO module-level `def test_*`
    under the pytest runner is not silent either — pytest collects nothing and exits 5.

    A target that is ABSENT is skipped here and named in the report: presence is direction
    3's leg, and a second direction reporting absence would double-report one defect.
    """
    audit_text = audit_path.read_text(encoding="utf-8") if audit_path.is_file() else ""
    entries = registration_entries(audit_text)

    forms: list[str] = []
    mismatches: list[str] = []
    for entry in entries:
        if entry["kind"] != "tests":
            forms.append(f"{entry['argv']} — tool invocation, no target shape to read")
            continue
        path = tests_dir / entry["name"]
        if not path.is_file():
            forms.append(
                f"{entry['argv']} — runner={entry['runner']}, target absent "
                f"(presence is direction 3's leg)"
            )
            continue
        text = path.read_text(encoding="utf-8")
        form = target_form(text)
        forms.append(f"{entry['argv']} — runner={entry['runner']}, target form={form}")
        if form == PYTEST_RUNNER and entry["runner"] == SCRIPT_RUNNER:
            mismatches.append(
                f"{entry['name']} carries module-level `def test_*` but is registered "
                f"as a script ({entry['argv']}) — invoked as a script pytest never "
                f"collects it, so every test leg is DEAD"
            )

    problems = [
        f"runner form cannot run its target: {item}" for item in mismatches
    ]
    report = {
        "audit_read": audit_path.is_file(),
        "registrations": len(entries),
        "forms": forms,
        "mismatches": mismatches,
    }
    return problems, report

# --- direction 6: exit -> declared (#295) --------------------------------------------

# The vocabulary. Every class names the LAWFUL PATH from a red on an ALREADY-EXISTING
# violation back to green, which is the question the "stop with no andon cord" law
# asks and which nothing asked at registration before this direction existed. The set
# is closed on purpose: a class
# outside it is an ERROR rather than a new word, because a vocabulary that grows one
# ad-hoc token at a time is the same silent-absence defect one level up.
EXIT_CLASSES = (
    "write-path-refusal",
    "exemption-table",
    "repair-verb",
    "always-satisfiable",
    "exit-owed",
)

# Per class, the fields the declaration must carry and the kind each one is read as.
# `path` resolves in the tree; `int` is a positive integer; `text` is a non-empty
# command string that must name a tool the tree actually ships.
EXIT_FIELDS: dict[str, tuple[tuple[str, str], ...]] = {
    "write-path-refusal": (("refuser", "path"),),
    "exemption-table": (("table", "path"),),
    "repair-verb": (("command", "text"),),
    "always-satisfiable": (),
    "exit-owed": (("board", "int"),),
}

EXIT_MANIFEST_KEY = "exits"

# The glob the orphan leg reads: a factory-data exemption table in docs/. The `.example`
# siblings are the SHIPPED SKELETONS and are excluded -- they are the shape a member
# copies, not a table this box reads.
EXEMPTION_TABLE_GLOB = "docs/*exemptions*.json"
EXEMPTION_EXAMPLE_MARKER = ".example"


def invoked_gates(audit_path: Path) -> list[str]:
    """Every gate the audit INVOKES, as repo-relative paths, from ONE append scan.

    Never a file glob: a `tests/test_*.py` that exists but is never appended to the run
    list is direction 1's finding, and a population keyed on the glob would demand an
    exit declaration for a gate that does not run — inflating the population and hiding
    the real count behind files that are not gates. This is the SAME scan the runner and
    target projections use (`registration_entries`), so the three directions can never
    disagree about what the audit contains.
    """
    text = audit_path.read_text(encoding="utf-8") if audit_path.is_file() else ""
    keys: list[str] = []
    for entry in registration_entries(text):
        prefix = "tests" if entry["kind"] == "tests" else "tools"
        keys.append(f"{prefix}/{entry['name']}")
    return sorted(set(keys))

def invoked_gate_modes(audit_path: Path) -> dict[str, str]:
    """Every gate the audit INVOKES, mapped to the convention its CALL SITE uses.

    A PROJECTION of `registration_entries`, never a second parse: the append scan already
    reads the RUNNER (#107(d)), and the invocation mode IS that runner -- `script` where the
    file's own `__main__` owns the verdict, `pytest` where `-m pytest` collects it. One
    field, one predicate, two readers (#296, HQ ruling n=2123): a private mode-map parse
    beside this one is the same defect one level down.

    The population is the CALL SITES, not a file glob and not the budget manifest -- a gate
    that ships but is never appended owes no mode, and 18 invoked gates carry no budget
    entry, so a manifest-keyed population would declare a mode for 46 of 64 and read green
    over the other 28 percent.

    A path appended under BOTH forms is kept as `script+pytest` rather than resolved to one
    of them: picking a winner would silently settle the ambiguity this declaration exists to
    make loud. The pair is emitted only when the two forms genuinely DIFFER, so a same-form
    double append is not reported as an ambiguity that does not exist.

    Measured at d7e00677 against the AST reader it replaces: both scans returned 133 paths
    with zero population and zero mode disagreement -- this projection changes the parse,
    not the answer.
    """
    text = audit_path.read_text(encoding="utf-8") if audit_path.is_file() else ""
    modes: dict[str, str] = {}
    for entry in registration_entries(text):
        path = entry["target"]
        mode = entry["runner"]
        prior = modes.get(path)
        if prior is None:
            modes[path] = mode
        elif prior != mode:
            modes[path] = f"{prior}+{mode}"
    return modes


# The two invocation conventions, and ONLY these two: a third would be a call-site form
# nobody declared, which is the class #296 exists to make loud rather than silently unjudged.
GATE_MODES = (SCRIPT_RUNNER, PYTEST_RUNNER)


class GateModesUnreadable(Exception):
    """A manifest that exists and cannot yield a mode map -- a FAILURE, never a skip.

    The two are the same output to a caller that only sees a verdict, and one of them hides a
    broken declaration. An ABSENT manifest is a legitimate state (a factory that has not
    adopted the declaration yet); an unreadable one is not.
    """


def declared_gate_modes(manifest_path: Path) -> tuple[dict[str, str], str]:
    """`(modes, note)` from a budget manifest's `modes` object, or raises.

    `FileNotFoundError` when the manifest is ABSENT -- the caller's stated skip. Every other
    unreadable state raises `GateModesUnreadable`, because a map that exists and cannot be
    read is a failure and the caller must not be able to mistake it for the skip.
    """
    if not manifest_path.is_file():
        raise FileNotFoundError(manifest_path)
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise GateModesUnreadable(
            f"{manifest_path}: cannot be read as JSON -- {exc}"
        ) from exc
    if not isinstance(data, dict):
        raise GateModesUnreadable(f"{manifest_path}: the manifest must be a JSON object")
    modes = data.get("modes")
    if not isinstance(modes, dict):
        raise GateModesUnreadable(
            f"{manifest_path}: no `modes` object -- the invocation convention is undeclared, "
            f"which is the state #195 exists to end (a consumer cannot compute their CI's "
            f"population from it)"
        )
    for key, value in modes.items():
        if value not in GATE_MODES:
            raise GateModesUnreadable(
                f"{manifest_path}: modes[{key!r}] = {value!r} is not one of "
                f"{'/'.join(GATE_MODES)}"
            )
    return modes, f"{manifest_path.name}: {len(modes)} declared mode(s)"


def gate_mode_problems(invoked: dict[str, str], declared: dict[str, str]) -> list[str]:
    """Every mismatch between the call sites and the declaration, as named findings.

    THE ONE PREDICATE for #296, and the reason it lives here rather than in either gate:
    `tests/test_gate_invocation_mode.py` reports the drift and
    `tests/test_gate_registration.py` guards it, and two implementations would agree until a
    message or a column changed and then disagree about what a mismatch IS. Both import
    this, so the reporter and the guard cannot drift.

    Four findings, in the order a reader should act on them: a path invoked under BOTH forms
    (no single declared mode can be right), a path with NO declaration, a declaration that
    CONTRADICTS its call site, and a declaration about a gate the audit does not run.
    """
    out: list[str] = []
    for path in sorted(invoked):
        form = invoked[path]
        if "+" in form:
            forms = sorted(set(form.split("+")))
            out.append(
                f"{path}: invoked under BOTH forms ({', '.join(forms)}) -- the call site's "
                f"form is ambiguous, so no single declared mode can be right"
            )
            continue
        want = declared.get(path)
        if want is None:
            out.append(
                f"{path}: invoked as `{form}` by the audit and carries NO declared mode -- a "
                f"consumer cannot tell whether a pytest-based CI reaches it"
            )
        elif want != form:
            out.append(
                f"{path}: declared `{want}` but the audit invokes it as `{form}` -- a "
                f"declaration that can drift from its call site is one field read two ways"
            )
    for path in sorted(set(declared) - set(invoked)):
        out.append(
            f"{path}: declared `{declared[path]}` and NOT invoked by the audit -- a "
            f"declaration about a gate that does not run is a claim nobody can check"
        )
    return out


def exit_declaration_problems(
    invoked: list[str], exits: dict, repo_root: Path
) -> tuple[list[str], dict]:
    """Direction 6: every invoked gate DECLARES the exit its red has (#295).

    Three legs, and the first is the acceptance one:

      (a) COMPLETENESS. A gate the audit invokes that carries no declaration is REFUSED
          BY NAME. This is the leg that would have made all eight exemption tables
          unnecessary: each was added when a gate was DISCOVERED to have no lawful exit,
          one gate at a time, each costing a RED origin/main plus a full cycle (#295).
      (b) RESOLUTION. A declared exemption table, refuser or repair command must resolve
          in THIS TREE. `always-satisfiable` carries nothing to resolve, which is the
          point of it — its claim is about the artifact, not about a surface that exists.
          An exemption table resolves against the file OR its shipped `.example.json`
          sibling, because a table whose entries are legitimately zero ships as a skeleton
          and its absence means "no exemptions", not "no surface" (the #112 shape).
      (c) DRIFT. A declared key that is no longer invoked is an ERROR, not a harmless
          leftover — it is a declaration for a gate that does not run. A declared
          exemption table must be NAMED in the gate's own source, so the declaration and
          the gate cannot disagree about which table it reads. And the INVERSE: a factory
          exemption table in docs/ that NO declaration names is REPORTED, because that is
          an exit whose reader is unregistered — measured on this tree, where
          `docs/ruling-board-exemptions.json` is read by the patrol runner's board-ruling
          leg and by no invoked gate directly.

    WHAT THIS DOES NOT DECIDE, stated so a green is not read as more than it is: the CLASS
    is a declaration by the registering lane. Nothing here can mechanically settle whether
    a repair verb REACHES a given predicate, which is exactly why #317 and #320 stood
    unseen. What the direction removes is the silent ABSENCE, and what it makes checkable
    is every declared exit, in one file, on every run.
    """
    problems: list[str] = []
    invoked_set = set(invoked)

    missing = [k for k in invoked if k not in exits]
    for key in missing:
        problems.append(
            f"{key} is invoked by the audit and declares NO exit — a gate whose only "
            f"exits are barred is a stop with no andon cord, so declare its class in "
            f"registry/gates.json `{EXIT_MANIFEST_KEY}` (or refuse the registration)"
        )

    stale = sorted(k for k in exits if k not in invoked_set)
    for key in stale:
        problems.append(
            f"{key} declares an exit but is NOT invoked by the audit — a declaration for "
            f"a gate that does not run is drift; remove it or register the gate"
        )

    unresolved: list[str] = []
    drift: list[str] = []
    for key in sorted(exits):
        entry = exits[key]
        if not isinstance(entry, dict):
            problems.append(f"{key} declares {entry!r} — an exit declaration is an object")
            continue
        cls = entry.get("class")
        if cls not in EXIT_CLASSES:
            problems.append(
                f"{key} declares the class {cls!r}, which is outside the vocabulary "
                f"({', '.join(EXIT_CLASSES)})"
            )
            continue
        for field, kind in EXIT_FIELDS[cls]:
            value = entry.get(field)
            if kind == "int":
                if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
                    problems.append(
                        f"{key} is `{cls}` and declares {field}={value!r} — the debt must "
                        f"name the board item that carries it"
                    )
                continue
            if kind == "text":
                if not isinstance(value, str) or not value.strip():
                    problems.append(f"{key} is `{cls}` and declares no {field}")
                continue
            if not isinstance(value, str) or not value.strip():
                problems.append(f"{key} is `{cls}` and declares no {field}")
                continue
            target = repo_root / value
            resolves = target.is_file() or _example_sibling(target).is_file()
            if not resolves:
                unresolved.append(f"{key}: {field} {value} does not resolve in this tree")
                problems.append(
                    f"{key} is `{cls}` and its {field} {value!r} does not resolve — the "
                    f"declared surface is not in this tree"
                )
                continue
            if cls == "exemption-table" and field == "table":
                source = _gate_source(key, repo_root)
                if source is not None and Path(value).name not in source:
                    drift.append(f"{key} does not name {Path(value).name} in its own source")
                    problems.append(
                        f"{key} declares the exemption table {value} but its own source "
                        f"never names {Path(value).name} — the declaration and the gate "
                        f"disagree about which table it reads"
                    )

    orphans = _unnamed_exemption_tables(exits, repo_root)
    for table in orphans:
        problems.append(
            f"{table} is a factory exemption table that NO declaration names — an exit "
            f"whose reader is unregistered; declare the gate that reads it, or remove "
            f"the table"
        )

    counts: dict[str, int] = {}
    for entry in exits.values():
        if isinstance(entry, dict) and isinstance(entry.get("class"), str):
            counts[entry["class"]] = counts.get(entry["class"], 0) + 1

    report = {
        "invoked": len(invoked),
        "declared": len(exits),
        "classes": counts,
        "missing": missing,
        "stale": stale,
        "unresolved": unresolved,
        "drift": drift,
        "orphan_tables": orphans,
    }
    return problems, report


def _example_sibling(path: Path) -> Path:
    """`docs/x-exemptions.json` -> `docs/x-exemptions.example.json`, its shipped skeleton.

    The marker carries no trailing dot: the stem is joined to `.example` and the SUFFIX
    supplies the dot, so `stem + ".example." + ".json"` would read
    `x-exemptions.example..json` and never resolve -- which is exactly what this
    direction's first live run reported, on a tree whose skeleton was sitting there.
    """
    return path.with_name(path.stem + EXEMPTION_EXAMPLE_MARKER + path.suffix)


def _gate_source(key: str, repo_root: Path) -> str | None:
    """The gate's own text, or None when the file is absent.

    A None is NOT an error here: presence is direction 3's leg, and a second direction
    reporting absence would double-report one defect. The drift check simply has nothing
    to read, and says so by returning None rather than by inventing a pass.
    """
    path = repo_root / key
    if not path.is_file():
        return None
    return path.read_text(encoding="utf-8", errors="replace")


def _unnamed_exemption_tables(exits: dict, repo_root: Path) -> list[str]:
    """Factory exemption tables in docs/ that no declaration names, as repo-relative paths.

    The INVERSE of the drift leg, and the direction that found this tree's own instance:
    `docs/ruling-board-exemptions.json` is read by `tools/patrol_host_state.py`'s
    board-ruling leg, and the patrol runner is not itself an invoked gate, so a
    declaration keyed only on invoked gates could not name it at all. Reporting the
    orphan is what keeps that fact visible instead of implied away.
    """
    named = {
        Path(entry["table"]).name
        for entry in exits.values()
        if isinstance(entry, dict) and isinstance(entry.get("table"), str)
    }
    orphans: list[str] = []
    for path in sorted(repo_root.glob(EXEMPTION_TABLE_GLOB)):
        if EXEMPTION_EXAMPLE_MARKER in path.name:
            continue
        if path.name not in named:
            orphans.append(str(path.relative_to(repo_root)))
    return orphans
