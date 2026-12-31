#!/usr/bin/env python3
"""Gate: the register has ONE home -- the copy an owner's tap executes IS the template.

THE TWO HOMES THIS GATE WAS BUILT FOR ARE GONE (2026-12-31). It was written for a register
that had TWO homes: `TEMPLATE/tools/questions` here, and a SECOND copy in a SECOND
repository (`leshchenko1979/opencrabs-skill`) that answered the owner's tap, resolved at
call time by `/opt/questions/backend.py`'s `CLI_ROOT` glob. The two were adopted apart and
nothing owned the return leg, so a fix landed on the template alone while the executing
copy kept the pre-fix refusal for two days (#183 -> #188) -- this gate was the comparison
that caught that class, and it compared the two files LINE BY LINE against a declared
layer (`PARAMETER_LAYER`, `LOCAL_FIXES`, `LOCAL_BLOCKS`).

THAT SECOND HOME NO LONGER EXISTS. opencrabs-dev was de-vendored (its own #460) and the
register's store moved to ONE box-wide home (`~/oc-questions/state`, `ONE_HOME_STORE`), so
the answer backend runs `OQ_CLI=/root/agent-factories/TEMPLATE/tools/questions` outright
and the copy every tap executes IS this repo's `TEMPLATE/tools/questions`.
`/root/opencrabs-skill` does not exist on this box (measured 2026-12-31, `ls` -> ENOENT;
the old per-profile tree has no `*/oc-questions` either), and
`tools/kit_census.answering_path()` resolves ONE candidate: that same file.

SO THE COMPARISON IS REPLACED BY AN IDENTITY. Diffing a file against itself is vacuously
green -- the exact failure mode this gate exists to prevent one level down, and the reason
NOTHING here is allowed to be a bare `return 0` -- so the verdict is read from facts that
CAN change and would RED:

  1. `answering_path()` resolves EXACTLY ONE candidate (`measured=True`,
     `ambiguous=False`): the answer backend wants exactly one and exits 127 on any other
     count, so a second copy reappearing is the thing to see;
  2. that candidate IS `TEMPLATE/tools/questions` (one home, by construction);
  3. it sits UNDER `TEMPLATE/tools` -- the DURABLE leg: any path an owner's tap resolves
     to outside that directory is a RED that names the path;
  4. it is a regular file and executable -- the backend's own predicate.

Each of those arms has a CONTROL in `one_home_controls()` proving it BITES on the fact it
guards (a two-candidate result, a path outside `TEMPLATE/tools`, a non-file in place of the
copy), so a clean verdict is never the verdict of a predicate that cannot fail.

WHAT THIS GATE NO LONGER DOES, said out loud rather than dropped silently: it cannot
compare two homes, because there is one. The declared layer it ran on -- the parameter
layer, the named local fixes and the ten block declarations that bounded the #520/#183/#188
divergences between the two copies -- is RETIRED and kept VERBATIM below as `RETIRED_*`,
because it is the only written record of those divergences. Nothing reads it and it bounds
nothing; reviving the two-home comparison means restoring the names and the diff, not
re-deriving the record.

The #627 uncommitted-fix check is gone with it, for the same reason: it asked whether the
EXECUTING home's worktree diverged from its HEAD, and with one home the executing copy IS
this repo's own worktree -- where an uncommitted edit is what a working lane looks like,
not a fix that exists in no commit.

A member factory, which has no such tree, still reads `NOT RUN` with its reason and exits
0: it never reports the verdict of a leg that examined nothing.

NOTE ON THE OUTPUT SHAPE: the `template home / executing home / population / OK:` lines are
kept because `tools/patrol_host_state.py` parses THIS gate's stdout to classify it, and an
output carrying neither an `OK:` nor a `NOT RUN` marker is UNREADABLE there rather than
clean. The one-home verdict is printed alongside them as its own `one home:` line.

Run:  python3 tests/test_kit_questions_homes.py
Exit: 0 the one home holds (or NOT RUN on a host with no answering copy), 1 a failed
      one-home arm or a failed control.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))

TEMPLATE_HOME = REPO / "TEMPLATE" / "tools" / "questions"
TEMPLATE_TOOLS = TEMPLATE_HOME.parent  # the ONE directory the tap must resolve under

# ===========================================================================
# RETIRED 2026-12-31 -- THE DECLARATIONS THE TWO-HOME DIFF RAN ON. NOTHING READS THEM.
#
# Kept verbatim, not deleted. These ten blocks plus the parameter layer are the only
# written record of the #520 / #183 / #188 divergences between the two homes, and of the
# #627, #271 and T-2 parameters the comparison had to allow. They bound NOTHING now: the
# second home was de-vendored (opencrabs-dev-factory#460), the store moved to ONE box-wide
# home (`~/oc-questions/state`, `ONE_HOME_STORE`), and `/root/opencrabs-skill` does not
# exist on this box (measured 2026-12-31), so no second home can diverge.
#
# To revive the two-home comparison, restore the live names (RETIRED_* -> live) and the
# diff machinery; the declarations below are the record and are unchanged.
# ===========================================================================
# ---------------------------------------------------------------------------
# THE DECLARED PARAMETER LAYER -- lines each home is ENTITLED to spell its own way.
# Every entry is (regex, label); a differing line matching NONE of these is DRIFT.
# ---------------------------------------------------------------------------
RETIRED_PARAMETER_LAYER: tuple[tuple[str, str], ...] = (
    (r"^PROG\s*=", "PROG -- the program's own name"),
    (
        r'^\s*(?:PROG \+ )?"[A-Za-z0-9_.-]*render\.mjs"\)$',
        "RENDER_SRC continuation -- the renderer beside the CLI",
    ),
    (r"^USAGE\s*=", "USAGE -- the usage string, which embeds PROG"),
    (r"^FORK_REPO\s*=", "FORK_REPO -- the tracker this copy points at"),
    (
        r"^\s+# -- 8[f-z]\. #627: the closing blob is the TITLE ONLY",
        "#627's selftest heading NUMBER -- both homes carry the three arms, but the "
        "executing copy already uses `8f` for its own #59 board-provenance arm, so it "
        "numbers the #627 block `8g`. A shared heading number is impossible without "
        "renumbering a home's existing battery, and the number is a label, not the test.",
    ),
    (
        r"^\s+# `--subject` is CREATION-ONLY \(:\d+\) and an uncorrectable field turns",
        "#627's predicate rationale citing ITS OWN home's `--subject` refusal line "
        "(:1505 template / :1516 executing). The two homes differ in length, so a "
        "shared literal would be WRONG in one of them; each cites where the refusal "
        "actually is in the file it sits in.",
    ),
    (
        r'^\s+#\s+\* entry\["subject"\] is CREATION-ONLY \(:\d+\): an immutable, set-level',
        "#627's second rationale line, same per-home line reference as the entry above.",
    ),
    (
        r'^\s+"tool": (?:PROG|LOG_TOOL),$',
        "the unified-log `tool` KEY -- the template logs its literal PROG; the executing "
        "copy logs LOG_TOOL, the register key that must not follow argv[0] (T-2). The "
        "VALUE is a per-home parameter; the field is the same on both.",
    ),
    (
        r'^\s+"pid": os\.getpid\(\),$',
        "the unified-log row's `pid` field -- an ADDITION on the executing copy (T-2), "
        "which journals the writer's pid so a row can be attributed to a process; the "
        "shipped copy's schema carries no pid.",
    ),
    (
        r'^\s+ck\(bool\(rows\) and rows\[0\]\.get\("tool"\) == (?:PROG|LOG_TOOL)$',
        "the unified-log selftest's expected key -- each home asserts the name it logs "
        "(PROG literal on the template, LOG_TOOL on the executing copy).",
    ),
    (
        r"^\s+# (?:KILL THE CHILDREN FIRST|OWN process group)",
        "the #271 TERM-reap rationale's two lines that NAME the binary -- each home names "
        "the invocation it actually runs (`questions ask` on the template, `oc-questions "
        "ask` on the executing copy). A comment, not a dependency: `tests/"
        "test_template_sync.py`'s foreign-toolchain leg REFUSES an `oc-*` token anywhere "
        "under TEMPLATE/, so the template MUST spell its own name here and the two lines "
        "cannot converge without regressing either gate.",
    ),
)

# ---------------------------------------------------------------------------
# THE NAMED LOCAL FIXES -- deliberate divergences, NAMED rather than waved through.
# ---------------------------------------------------------------------------
RETIRED_LOCAL_FIXES: tuple[tuple[str, str], ...] = (
    (
        r'^\s*"actor":\s*\(?os\.environ\.get\("(?:OC_ACTOR|OPENCRABS_SESSION_ID)"',
        "actor resolution -- the executing copy honours OC_ACTOR (deliberate local fix)",
    ),
    (
        r"^#\s*Unified tools log",
        "the tools-log header comment -- each home names its own entry schema, and the shipped "
        "copy de-names the donor's own log lib, which resolves on no host (#85, #484)",
    ),
    (
        r"^#\s*rc vocabulary",
        "the rc-vocabulary comment -- the shipped copy de-names the donor's `tools/docs/` "
        "path, which the shipped tree does not carry (#484; #188 adoption)",
    ),
    (
        r"^#\s*(?:`oc-questions`|the instrument's home in the)",
        "the instrument's-home comment -- the shipped copy de-names the donor tool, whose "
        "home this factory does not carry (#85)",
    ),
    (
        r"^import shutil$",
        "the shutil import -- needed only by the executing copy's own `8b3` selftest, which "
        "removes its temp build dir; the shipped home carries no such test (block 4)",
    ),
)

RETIRED_DECLARED: tuple[tuple[str, str], ...] = (
    RETIRED_PARAMETER_LAYER + RETIRED_LOCAL_FIXES
)

# ---------------------------------------------------------------------------
# THE DECLARED BLOCKS -- deliberate VARIANT regions, one pair of anchors per SIDE.
#
# A per-line regex CANNOT declare these honestly, and saying so is the point: a
# replacement hunk carries generic lines (`try:`, `else:`, `continue:`, `import shutil`,
# a bare blank) whose text also appears elsewhere in BOTH homes, so a regex matching
# them would wave through real drift anywhere in a 6,500-line file. MEASURED 2026-10-22
# and again 2026-10-24: the residual needs a REGION per divergence, and a third of its
# lines are generic -- the declaration would have been wider than the defect it bounds.
#
# A block is named by TWO anchors that must BOTH be present, one pair per SIDE, because
# a replacement REMOVES lines from one home while ADDING lines to the other and both
# halves are residual. Only residual lines INSIDE a resolved region are declared: a line
# outside every region is still drift, and a block whose anchors have moved resolves to
# nothing -- so the declaration stops applying and the gate reds rather than silently
# widening. `controls()` proves the outside-the-block case on every run.
#
# WHAT A BLOCK IS *NOT*: it is not a register of a debt. These blocks were written on
# 2026-10-22 as "#520 ... ADOPTION OWED on #188" while the executing copy had, in fact,
# already adopted all three legs -- 67 minutes after the declaring commit, as its own
# variant. The debt was PAID and the declarations still asserted it, which is the same
# class of defect as the gate going red: a claim nobody re-read. Each entry below now
# states what the divergence IS, dated and measured, so a reader cannot mistake a paid
# adoption for an owed one.
# ---------------------------------------------------------------------------
RETIRED_LOCAL_BLOCKS: tuple[dict, ...] = (
    {
        "label": (
            "#520's dependency-manifest CONSTANT -- ADOPTED IN A VARIANT on the executing "
            "copy (measured 2026-10-24). Both homes carry the constant beside the renderer; "
            "the executing copy spells the filename PROG-derived (`PROG + "
            "'-render.package.json'`) where the template spells it literally, and its "
            "rationale says 'adopted here under #50'. Declared so the wording difference "
            "is bounded, not so a missing constant would pass."
        ),
        "template": (
            r"^# The renderer's DEPENDENCY MANIFEST, shipped BESIDE it",
            r'^\s+"questions-render\.package\.json"\)$',
        ),
        "executing": (
            r"^# The renderer's DEPENDENCY MANIFEST, shipped BESIDE it",
            r'^\s+PROG \+ "-render\.package\.json"\)$',
        ),
    },
    {
        "label": (
            "#520's TWO-SOURCE placement loop -- ADOPTED IN A VARIANT. Both homes loop over "
            "(renderer, manifest) and place both beside each other; the executing copy "
            "re-wrapped the rationale comment to its own width. Its loop also subsumes the "
            "template's pre-loop `if not os.path.isfile(RENDER_SRC)` guard, which is why "
            "that guard is residual on the template side alone (block 5)."
        ),
        "template": (
            r"^\s+# The renderer AND its dependency manifest land beside each other",
            r'^\s+return None, "%s \(%s\)" % \(failed, exc\.__class__\.__name__\)$',
        ),
        "executing": (
            r"^\s+# The renderer AND its dependency manifest land beside each other \(#520\):$",
            r'^\s+return None, "%s \(%s\)" % \(failed, exc\.__class__\.__name__\)$',
        ),
    },
    {
        "label": (
            "#520's DISCOVERABLE REMEDY -- ADOPTED IN A VARIANT. Both sides append an "
            "`npm install in <build dir>` remedy to an ERR_MODULE_NOT_FOUND reason; the "
            "executing copy re-wrapped the comment and says READER where the template says "
            "MEMBER. The remedy itself is identical on both homes."
        ),
        "template": (
            r"^\s+# A DECLARATION A MEMBER CANNOT DISCOVER IS HALF A REMEDY",
            r"^\s+return None, reason$",
        ),
        "executing": (
            r"^\s+# A DECLARATION A READER CANNOT DISCOVER IS HALF A REMEDY",
            r"^\s+return None, reason$",
        ),
    },
    {
        "label": (
            "the executing copy's OWN `8b3` SELFTEST -- 100 lines the shipped home does not "
            "carry at all: four legs over the dependency manifest, each naming the mutant it "
            "kills. An ADDITION on one side only. Declared so the gate can tell a deliberate "
            "executing-only test battery from drift; the region ends at the `8c` heading "
            "that both homes share, so it cannot grow without a new declaration."
        ),
        "template": None,
        "executing": (
            r"^\s+# -- 8b3\. THE RENDERER'S DEPENDENCY MANIFEST",
            r"^\s+# -- 8c\. C5: amend",
        ),
    },
    {
        "label": (
            "the template's pre-#520 SINGLE-SOURCE guard -- a one-sided residual on the "
            "TEMPLATE side: it tests RENDER_SRC before the copy loop, a check the executing "
            "copy's two-source loop now performs per source. Declared as the deletion the "
            "adoption made, not as drift."
        ),
        "template": (
            r"^\s+if not os\.path\.isfile\(RENDER_SRC\):$",
            r'^\s+return None, "renderer source missing"$',
        ),
        "executing": None,
    },
    {
        "label": (
            "the executing copy's T-2 REGISTER-KEY CONSTANT -- an ADDITION on one side only "
            "(measured 2026-11-22; the profile copy carries it from 2026-11-20T01:48Z, and "
            "nothing upstreamed it). The shipped template's `PROG` is a LITERAL, so "
            "`tool: PROG` is already the canonical register key and needs no pin; the "
            "executing copy DERIVES PROG from argv[0] (it is invoked as `oc-questions`), "
            "which is exactly what makes a second constant necessary. Declared so the "
            "pin's rationale is bounded, not so a missing constant would pass."
        ),
        "template": None,
        "executing": (
            r"^# T-2: the name the REGISTER knows us by\.",
            r"^LOG_TOOL = ",
        ),
    },
    {
        "label": (
            "the executing copy's OWN T-2 SELFTEST -- 26 lines the shipped home does not "
            "carry at all: it copies the tool to a differently-named path and requires the "
            "logged `tool` field to stay the register key rather than follow argv[0]. An "
            "ADDITION on one side only, and EXECUTING-ONLY for a reason: the template's "
            "literal PROG cannot follow argv[0], so the mutant this leg kills does not "
            "exist there. The region ends at the leg's own last assertion, so it cannot "
            "grow without a new declaration."
        ),
        "template": None,
        "executing": (
            r"^\s+# T-2\. THE PIN:",
            r'^\s+% \(arows\[0\]\.get\("tool"\) if arows else None\)\)$',
        ),
    },
    {
        "label": (
            "the timeout-path HELPERS -- an ADDITION on the TEMPLATE side only: `probe_run`,"
            "`_kill_tree` and `reap_root` (#1132, measured 2026-12-30). The executing copy "
            "carries no such seam -- it reaps the tree on SIGNAL (the trap) but its TIMEOUT "
            "path still does `proc.kill()` on the leader followed by an unbounded "
            "`communicate()`, so a writing grandchild outlives the kill and the read blocks "
            "on its pipe. Declared so the seam is bounded, not so a missing helper would pass."
        ),
        "template": (
            r"^# THE PROBE SPAWNER AND THE ROOT REAPER",
            r"^    return not os\.path\.exists\(path\)$",
        ),
        "executing": None,
    },
    {
        "label": (
            "`run()` -- a REPLACEMENT on both sides (#1132): each home keeps its own probe "
            "spawner behind the same `run()` signature, but the template's now delegates to "
            "`probe_run` (process-GROUP kill on timeout + a bounded read) while the "
            "executing copy still inlines the Popen and the unbounded communicate."
        ),
        "template": (
            r"^    def run\(\*args\):$",
            r"^        return rc, out, err$",
        ),
        "executing": (
            r"^    def run\(\*args\):$",
            r"^        return proc\.returncode, out, err$",
        ),
    },
    {
        "label": (
            "the `_rc` verdict carrier -- an ADDITION on the TEMPLATE side only (#1132): the "
            "verified cleanup in the `finally` can sentence a run to rc=1 AFTER the body has "
            "decided, so the verdict travels through `_rc` instead of being returned from "
            "inside the block."
        ),
        "template": (
            r"^\s+# A FALL-THROUGH WITH NO VERDICT",
            r"^    _rc = 1$",
        ),
        "executing": None,
    },
    {
        "label": (
            "the CONCURRENT-RACE wait -- a REPLACEMENT on both sides (#1132): the template "
            "now joins each racer with `PROBE_TIMEOUT` and kills its GROUP on a timeout, so "
            "one timed-out racer no longer raises before the second is joined; the executing "
            "copy still uses the single list comprehension."
        ),
        "template": (
            r"^\s+# A TIMED-OUT RACER MUST NOT SWALLOW THE OTHER",
            r"^\s+ck\(codes == \[0, 0\]",
        ),
        "executing": (
            r"^\s+codes = \[p\.wait\(timeout=90\) for p in procs\]$",
            r"^\s+ck\(codes == \[0, 0\]",
        ),
    },
    {
        "label": (
            "the trap's own root reap -- a REPLACEMENT on both sides (#1132): the template "
            "calls `reap_root` (which VERIFIES the root is gone), the executing copy still "
            "calls `shutil.rmtree(..., ignore_errors=True)` whose errors nobody reads."
        ),
        "template": (
            r"^\s+reap_root\(root\)$",
            r"^\s+reap_root\(root\)$",
        ),
        "executing": (
            r"^\s+shutil\.rmtree\(root, ignore_errors=True\)$",
            r"^\s+shutil\.rmtree\(root, ignore_errors=True\)$",
        ),
    },
    {
        "label": (
            "the tail verdict and the VERIFIED cleanup -- a REPLACEMENT on both sides "
            "(#1132): the template returns `_rc` and states a surviving root as a FAILURE "
            "naming it, while the executing copy returns 0/1 directly and trusts an "
            "unverified rmtree."
        ),
        "template": (
            r"^\s+_rc = 1 if fails else 0$",
            r"^    return _rc$",
        ),
        "executing": (
            r"^\s+if fails:$",
            r"^\s+shutil\.rmtree\(root, ignore_errors=True\)$",
        ),
    },
)

# ---------------------------------------------------------------------------
# THE ONE-HOME PREDICATE -- see the module docstring. Every arm names a fact that can
# change, and `one_home_controls()` proves each one bites.
# ---------------------------------------------------------------------------


def one_home_problems(candidate: Path, info: dict) -> list[str]:
    """Why the one-home identity does NOT hold, or [] when it does.

    `info` is `kit_census.answering_path()`'s own result, so this gate reads the census's
    verdict about WHICH copy is live rather than deriving a second one -- the two can
    never disagree about the path an owner's tap reaches.
    """
    problems: list[str] = []
    cands = info.get("candidates") or []
    if not info.get("measured") or info.get("ambiguous") or len(cands) != 1:
        problems.append(
            "the backend's predicate no longer resolves exactly ONE candidate: "
            f"measured={info.get('measured')} ambiguous={info.get('ambiguous')} "
            f"candidates={cands!r} -- the answer backend wants exactly one and exits 127 "
            f"on any other count ({info.get('why') or 'no reason given'})"
        )
    resolved = candidate.resolve()
    if TEMPLATE_TOOLS.resolve() not in resolved.parents:
        problems.append(
            "the copy an owner's tap executes is NOT under "
            f"{TEMPLATE_TOOLS.relative_to(REPO)}/: {resolved} -- the register has ONE home "
            "since 2026-12-31, so a path resolved outside it is a second home reappearing, "
            "not a comparison this gate can make"
        )
    elif resolved != TEMPLATE_HOME.resolve():
        problems.append(
            "the copy an owner's tap executes is not the ONE home: "
            f"{resolved} != {TEMPLATE_HOME.relative_to(REPO)}"
        )
    if not candidate.is_file():
        problems.append(
            f"the copy an owner's tap executes is not a regular file: {resolved}"
        )
    elif not os.access(str(candidate), os.X_OK):
        problems.append(
            f"the copy an owner's tap executes is not executable: {resolved}"
        )
    return problems


def one_home_controls(candidate: Path, info: dict) -> list[str]:
    """Non-vacuity. Each arm must BITE on the fact it guards AND pass on the live facts."""
    problems: list[str] = []
    if not candidate.is_file():
        # Without a live file every arm below bites for the wrong reason, so say so and
        # stop rather than reporting a control that proved nothing.
        return [
            "control: the answering copy is not a readable file, so the arms below could "
            f"not be exercised: {candidate}"
        ]
    live = one_home_problems(candidate, info)
    if live:
        problems.extend(live)

    # ARM 1 -- a SECOND copy reappearing must be seen.
    two = dict(info, candidates=[str(TEMPLATE_HOME), "/tmp/second-home/questions"])
    if not any("exactly ONE candidate" in p for p in one_home_problems(candidate, two)):
        problems.append(
            "control: a TWO-candidate result was NOT flagged -- the arm that catches a "
            "second copy reappearing cannot bite"
        )

    # ARM 2 -- the durable leg: a path outside TEMPLATE/tools must RED, naming the path.
    elsewhere = Path("/tmp/elsewhere/questions")
    outside = one_home_problems(
        elsewhere,
        dict(info, resolved=str(elsewhere), candidates=[str(elsewhere)]),
    )
    if not any("NOT under" in p and "/tmp/elsewhere/questions" in p for p in outside):
        problems.append(
            "control: a path OUTSIDE TEMPLATE/tools was NOT flagged with its own path "
            f"(got {outside!r}) -- the durable leg cannot bite"
        )

    # ARM 3 -- a non-file in place of the copy must be named as one.
    not_file = one_home_problems(
        TEMPLATE_TOOLS,
        dict(info, resolved=str(TEMPLATE_TOOLS), candidates=[str(TEMPLATE_TOOLS)]),
    )
    if not any("not a regular file" in p for p in not_file):
        problems.append(
            "control: a directory in place of the copy was NOT flagged as a non-file "
            f"(got {not_file!r})"
        )
    return problems


def main() -> int:
    if not TEMPLATE_HOME.is_file():
        print(f"questions-homes gate ERROR: {TEMPLATE_HOME.relative_to(REPO)} is missing")
        return 1
    template_text = TEMPLATE_HOME.read_text(encoding="utf-8")

    try:
        import kit_census  # the census owns HOW the answering copy is resolved
    except Exception as exc:  # a broken import is a hard error, never a silent pass
        print(f"questions-homes gate ERROR: cannot import tools/kit_census.py: {exc!r}")
        return 1

    info = kit_census.answering_path()
    if not info.get("measured") or not info.get("resolved"):
        print("NOT RUN -- the executing copy is not resolvable on this host, so this leg")
        print(f"  examined NOTHING: {info.get('why') or 'no candidate matched the backend glob'}")
        print("  (a member factory has no executing tree; this is not a clean verdict)")
        return 0

    executing = Path(info["resolved"])
    executing_text = executing.read_text(encoding="utf-8")

    problems = one_home_controls(executing, info)
    if problems:
        for problem in problems:
            print(f"FAIL: {problem}")
        return 1
    print(
        "controls: the one home holds, and a second candidate / a path outside "
        "TEMPLATE/tools / a non-file candidate each BITE"
    )

    # UTF-8 BYTE counts, not character counts: the homes carry em-dashes, and a character
    # count understates the file a ` B` label claims to report.
    template_bytes = len(template_text.encode("utf-8"))
    executing_bytes = len(executing_text.encode("utf-8"))
    print(f"template home : {TEMPLATE_HOME.relative_to(REPO)} ({template_bytes} B)")
    print(f"executing home: {executing} ({executing_bytes} B)")
    print(
        f"population    : {len(info['candidates'])} answering copy(ies) resolved -- "
        f"exactly ONE candidate under {info['cli_root']}, ambiguous={info['ambiguous']}"
    )
    print("OK: the one home holds -- the executing copy IS the template")
    print(
        f"     one home: the executing copy IS the template -- {executing.resolve()}"
        f" ({template_bytes} B; ONE home since 2026-12-31, so there is no second copy for "
        "this gate to diff -- a path outside TEMPLATE/tools is a RED, the backend answers "
        "127 on any count but one, and the two-home declarations are RETIRED, see "
        "RETIRED_LOCAL_BLOCKS)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
