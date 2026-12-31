#!/usr/bin/env python3
"""Gate: the register's two homes differ ONLY in the declared parameter layer.

`TEMPLATE/tools/questions` is the kit's source of truth for the Open Questions register
(#547, adopted 2026-09-26). The copy that actually answers an owner's tap is a SECOND home,
in a SECOND repository (`leshchenko1979/opencrabs-skill`), resolved at call time by
`/opt/questions/backend.py`'s `CLI_ROOT` glob. The two were adopted apart, and nothing owned
the return leg -- so a fix landed on the template alone while the executing copy kept the
pre-fix refusal for two days (#183 -> #188). `tools/kit_census.py` NAMES the executing copy
but compares no bytes; this gate is that comparison.

What is allowed to differ is DECLARED here, in TWO shapes -- per-LINE patterns and, for a
REPLACEMENT hunk a line pattern cannot honestly bound, per-BLOCK anchor pairs (`LOCAL_BLOCKS`,
whose every entry registers an adoption OWED and prints its debt with the verdict).

  (1) THE PARAMETER LAYER. Each home names itself -- `PROG` (the program's own name),
      the `RENDER_SRC` built from it, `USAGE` (the usage string, which embeds `PROG`),
      and `FORK_REPO` (the tracker that copy points at). Those lines differ BY DESIGN.
      MEASURED 2026-10-03: only PROG/RENDER_SRC/USAGE actually differ (8 lines, 4 hunks);
      FORK_REPO is identical in both homes at line 50 and the header comments are
      identical too -- both are declared here as per-home PARAMETERS, not as observed
      differences, so a legitimate divergence there does not read as drift.

  (2) ONE NAMED LOCAL FIX, kept deliberately: the executing copy resolves its ledger actor
      through `OC_ACTOR` before `OPENCRABS_SESSION_ID`. It is NAMED here rather than waved
      through, because a kept divergence nobody names is the #183 shape this gate catches.

The predicate is a SUBSET: the symmetric difference of the two files' LINES must be a subset
of the declared layer. An EMPTY difference is a subset, so the gate stays GREEN once the
Toolsmith finishes the adoption and the two become byte-identical (#188's own requirement).

The executing copy is resolved the way the BACKEND resolves it -- through the census's own
`answering_path` -- so this gate and the census can never disagree about which copy is live.
When it cannot be resolved (a member factory, which has no such tree) the gate prints NOT RUN
with its reason and exits 0: it never reports the verdict of a leg that examined nothing. The
predicate's own ability to bite is proven on EVERY run by a mutation control, so a clean
verdict is never the verdict of a predicate that cannot fail.

Run:  python3 tests/test_kit_questions_homes.py
Exit: 0 pass (or NOT RUN), 1 a declared-layer violation or a failed control.
"""

from __future__ import annotations

import re
import sys
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))

TEMPLATE_HOME = REPO / "TEMPLATE" / "tools" / "questions"

# ---------------------------------------------------------------------------
# THE DECLARED PARAMETER LAYER -- lines each home is ENTITLED to spell its own way.
# Every entry is (regex, label); a differing line matching NONE of these is DRIFT.
# ---------------------------------------------------------------------------
PARAMETER_LAYER: tuple[tuple[str, str], ...] = (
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
LOCAL_FIXES: tuple[tuple[str, str], ...] = (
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

DECLARED: tuple[tuple[str, str], ...] = PARAMETER_LAYER + LOCAL_FIXES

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
LOCAL_BLOCKS: tuple[dict, ...] = (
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


def declared_class(line: str) -> str | None:
    """The declared class a line belongs to, or None when the line is UNDECLARED."""
    for pattern, label in DECLARED:
        if re.search(pattern, line):
            return label
    return None


def block_region(text: str, anchors: "tuple[str, str] | None") -> "set[str] | None":
    """The lines between two anchors, INCLUSIVE -- or None when either anchor is absent.

    None means "this side declares no region" for an addition, and "the declaration has
    gone stale" for a replacement. The caller distinguishes the two by whether anchors
    were supplied at all, so a moved hunk is reported instead of passing silently.
    """
    if anchors is None:
        return None
    start_re, end_re = anchors
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines) if re.search(start_re, line)), None)
    if start is None:
        return None
    end = next((i for i in range(start, len(lines)) if re.search(end_re, lines[i])), None)
    if end is None:
        return None
    return set(lines[start : end + 1])


def declared_blocks(
    template_text: str, executing_text: str
) -> "tuple[set[str], set[str], list[str]]":
    """(template lines declared by a block, executing lines, problems).

    A block that names anchors for a side and does NOT resolve there is reported: the
    region it was written to bound has moved, so the declaration no longer describes
    the tree and a clean verdict would be a verdict about nothing.
    """
    template_lines: set[str] = set()
    executing_lines: set[str] = set()
    problems: list[str] = []
    for entry in LOCAL_BLOCKS:
        for side, text, bucket in (
            ("template", template_text, template_lines),
            ("executing", executing_text, executing_lines),
        ):
            anchors = entry.get(side)
            if anchors is None:
                continue
            region = block_region(text, anchors)
            if region is None:
                problems.append(
                    f"declared block on the {side} side did NOT resolve: {entry['label']} "
                    f"-- one of its anchors ({anchors[0]!r} .. {anchors[1]!r}) is absent, so "
                    "the region it was written to bound has moved and this declaration now "
                    "bounds nothing"
                )
                continue
            bucket |= region
    return template_lines, executing_lines, problems


def residual(template_text: str, executing_text: str) -> Counter:
    """Lines present on one side and not the other (the symmetric difference)."""
    ct = Counter(template_text.splitlines())
    ce = Counter(executing_text.splitlines())
    return (ct - ce) + (ce - ct)


def undeclared(
    template_text: str, executing_text: str, problems: "list[str] | None" = None
) -> list[str]:
    """The differing lines that are NOT in the declared layer -- the drift, if any.

    A line is declared when a `DECLARED` regex matches it OR it falls inside a resolved
    block ON THE SIDE IT CAME FROM. The sides are filtered separately because a
    replacement's two halves live in different texts: matching a template-side block
    against an executing-only line would declare a line the block never contained.
    """
    tpl_blocks, exe_blocks, block_problems = declared_blocks(template_text, executing_text)
    if problems is not None:
        problems.extend(block_problems)
    ct = Counter(template_text.splitlines())
    ce = Counter(executing_text.splitlines())
    drift: list[str] = []
    for line in ct - ce:
        if declared_class(line) is not None or line in tpl_blocks:
            continue
        drift.append(line)
    for line in ce - ct:
        if declared_class(line) is not None or line in exe_blocks:
            continue
        drift.append(line)
    return sorted(drift)


def controls(template_text: str) -> list[str]:
    """Non-vacuity. The predicate must BITE on an undeclared line and PASS on identity."""
    problems: list[str] = []

    base = template_text if template_text.endswith("\n") else template_text + "\n"
    synthetic = base + "SOMETHING_UNDECLARED = 1\n"
    bites = undeclared(template_text, synthetic)
    if bites != ["SOMETHING_UNDECLARED = 1"]:
        problems.append(
            "mutation control: an undeclared synthetic line was NOT flagged "
            f"(got {bites!r}) -- the predicate cannot bite, so its clean verdict means nothing"
        )

    if undeclared(template_text, template_text):
        problems.append(
            "identity control: byte-identical texts were flagged -- an empty difference "
            "is a subset and MUST pass (#188: the gate stays green once adoption completes)"
        )

    # BLOCK CONTROL -- a declared block must NOT become a hole in the predicate. Two
    # arms, because a block can fail in two directions: it can swallow a line OUTSIDE
    # itself (the declaration wider than the defect), and it can silently stop
    # applying when its anchors move (a declaration that bounds nothing while the
    # verdict reads clean).
    tpl_blocks, exe_blocks, block_problems = declared_blocks(template_text, template_text)
    if not tpl_blocks:
        problems.append(
            "block control: no template-side block resolved against the live home -- the "
            "declaration bounds nothing, so the gate cannot say what it is excusing"
        )
    # A line OUTSIDE every resolved region must still bite. Placed at the TOP, not the
    # end: a block whose end anchor is near EOF would otherwise contain the synthetic
    # line and the arm would pass for the wrong reason.
    outside = "SOMETHING_OUTSIDE_A_BLOCK = 1\n" + (
        template_text if template_text.endswith("\n") else template_text + "\n"
    )
    if undeclared(template_text, outside) != ["SOMETHING_OUTSIDE_A_BLOCK = 1"]:
        problems.append(
            "block control: a line OUTSIDE every declared block was NOT flagged "
            f"(got {undeclared(template_text, outside)!r}) -- the block has widened the "
            "predicate into a hole, so a clean verdict proves nothing about the rest of "
            "the file"
        )
    # And a block whose anchors have gone must REPORT, not pass.
    moved = template_text.replace("RENDER_MANIFEST_SRC", "SOMETHING_ELSE", 1)
    _, _, moved_problems = declared_blocks(moved, moved)
    if not moved_problems:
        problems.append(
            "block control: a block with a REMOVED anchor reported no problem -- a "
            "declaration whose region has moved would silently bound nothing"
        )
    return problems


def _uncommitted_divergence(executing: Path, executing_text: str) -> str | None:
    """Why the executing copy's COMMITTED state differs from its working tree, or None.

    None covers three states that are NOT this defect and must not be reported as it:
    the copy is outside a git repository (a member factory's vendored tree), git is
    unavailable, or the file is untracked in its repo. In each case there is no
    committed state to compare against, so this leg says nothing rather than guessing.
    """
    import subprocess

    try:
        repo = subprocess.run(
            ["git", "-C", str(executing.parent), "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, timeout=30,
        )
        if repo.returncode != 0:
            return None
        root = repo.stdout.strip()
        if not root:
            return None
        rel = str(executing.resolve().relative_to(Path(root).resolve()))
        head = subprocess.run(
            ["git", "-C", root, "show", f"HEAD:{rel}"],
            capture_output=True, text=True, timeout=60,
        )
        if head.returncode != 0:
            return None
        if head.stdout == executing_text:
            return None
        import hashlib
        want = hashlib.sha256(executing_text.encode("utf-8")).hexdigest()[:12]
        got = hashlib.sha256(head.stdout.encode("utf-8")).hexdigest()[:12]
        return (
            f"{rel} in {root} -- worktree sha256 {want} != HEAD sha256 {got} "
            f"(HEAD is {_short_head(root)})"
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _short_head(root: str) -> str:
    """HEAD's short sha, or 'unknown' -- a label, never a verdict."""
    import subprocess

    try:
        out = subprocess.run(
            ["git", "-C", root, "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, timeout=30,
        )
        return out.stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def main() -> int:
    if not TEMPLATE_HOME.is_file():
        print(f"questions-homes gate ERROR: {TEMPLATE_HOME.relative_to(REPO)} is missing")
        return 1
    template_text = TEMPLATE_HOME.read_text(encoding="utf-8")

    problems = controls(template_text)
    if problems:
        for problem in problems:
            print(f"FAIL: {problem}")
        return 1
    print("controls: bites on an undeclared line; passes on identity (empty difference)")

    try:
        import kit_census  # the census owns HOW the executing copy is resolved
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

    # THE WORKING TREE IS NOT THE ADOPTION (#627, measured 2026-11-07). The backend
    # EXECUTES whatever sits at this path, so reading it describes live BEHAVIOUR --
    # but a fix present only in an uncommitted working tree is one `git checkout`
    # from being erased, and a gate that reads the worktree alone calls that clean.
    # Measured on this very fix: HEAD 5a6b4585 still carried the pre-#627
    # three-part blob while the worktree read the TITLE-only predicate, so a green
    # verdict here rested on work that existed in no commit. Reported as a FAIL
    # rather than a note: the debt is the same one this gate exists to make
    # visible, and it clears when the owning lane commits.
    inflight = _uncommitted_divergence(executing, executing_text)
    if inflight:
        print(f"FAIL: the executing copy's fix is UNCOMMITTED -- {inflight}")
        print("  the backend runs this working tree, so the behaviour IS fixed; but a")
        print("  `git checkout` in that repository silently re-arms the defect and this")
        print("  gate would go green on work that exists in no commit. Adoption lands")
        print("  when the owning lane commits it, not when its worktree changes.")
        return 1
    diff = residual(template_text, executing_text)
    block_problems: list[str] = []
    bad = undeclared(template_text, executing_text, block_problems)
    if block_problems:
        for problem in block_problems:
            print(f"FAIL: {problem}")
        return 1

    # UTF-8 BYTE counts, not character counts: the homes carry em-dashes, and a
    # character count understates the file a ` B` label claims to report.  Hoisted
    # into locals because nesting same-type quotes in an f-string is PEP 701
    # (Python 3.12+) and this gate ships to member factories of unknown interpreter.
    template_bytes = len(template_text.encode("utf-8"))
    executing_bytes = len(executing_text.encode("utf-8"))
    print(f"template home : {TEMPLATE_HOME.relative_to(REPO)} ({template_bytes} B)")
    print(f"executing home: {executing} ({executing_bytes} B)")
    print(f"population    : {len(diff)} differing line(s) examined")

    if bad:
        print(f"\nFAIL: {len(bad)} line(s) diverge OUTSIDE the declared parameter layer:")
        for line in bad:
            print(f"  {line!r}")
        print("\nEither the fix belongs on BOTH homes, or the divergence must be DECLARED")
        print("in this gate (PARAMETER_LAYER / LOCAL_FIXES) and named in #188.")
        return 1

    print(
        "OK: the difference is confined to the declared layer "
        f"({len(PARAMETER_LAYER)} parameter entries + {len(LOCAL_FIXES)} named local fix"
        f" + {len(LOCAL_BLOCKS)} declared block(s))"
    )
    # Each region is printed, not merely excused: a block that reads clean and says
    # nothing is how a real divergence becomes invisible.
    for entry in LOCAL_BLOCKS:
        print(f"     DECLARED BLOCK (variant region): {entry['label']}")
    if not diff:
        print("     (the homes are byte-identical -- an empty difference is a subset)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
