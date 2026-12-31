#!/usr/bin/env python3
r"""Gate: the questions instrument's selftest is INVOKED, so a green selftest is evidence it ran.

WHY THIS GATE EXISTS (board #182, item 2). `tools/questions` carries its own `selftest`
subcommand, and NOTHING invoked it: no `test_*questions*` existed anywhere, and the tool's
only appearance in `tools/audit.py` was the English word in three comments. A selftest that
no gate runs is a check nobody performs -- a green run proves nothing about a tree, because
nothing ever asks it to run. This gate is that ask.

THE POPULATION IS SYNTHETIC, and that is a requirement rather than an accident. The
instrument's selftest builds a THROWAWAY register under a temp directory and drives every
verb against it; it reads no live register, no fleet manifest and no box-local fixture. A
gate needing live state is a gate that SKIPS everywhere it ships, so this one passes in a
bootstrapped factory exactly as it does here.

WHAT IT PROVES that nothing else can: the instrument still runs END TO END -- every verb, the
register round-trip, the page build and the notify path -- after any change to it. A mutation
that breaks a verb leaves this gate red; without it, the break ships silently. The mutation
control recorded with its registration restores the #183 refusal and watches this gate fail.

WHERE THE TOOL LIVES. This gate runs in two layouts: a FACTORY, where the kit delivers the
instrument to `tools/questions`, and THIS REPO, where it lives at `TEMPLATE/tools/questions`
until delivered. Both are tried, and a tree carrying NEITHER takes the STATED SKIP below --
an absent tool is a stated skip, never a silent pass.

A SECOND LEG CARRIES A SECOND CONTRACT (#1132, leshchenko1979/opencrabs): the selftest must be
KILLABLE without leaking. The battery below answers "does the tool still work end to end"; it
cannot answer "does a SIGTERM mid-run reap what the run had spawned", because killing the run
is exactly what it never does. That is `leak_leg` -- TERM at 25 s into a healthy selftest,
then require ZERO surviving descendants and ZERO leftover `questions-selftest-*` root. It runs
FIRST, because it costs half a minute and the battery costs the gate's whole budget: a tree
that leaks is named in 33 s rather than at the end. It does NOT replace the battery -- a green
verdict requires both, and the leg REDS on the pre-fix tool (measured: 2 survivors + 1
leftover root) as well as on a tool that dies without a trap (rc -15, not 143).

Run:  python3 tests/test_questions.py
Exit: 0 both legs passed; 1 either did not; 0 with a stated skip when no tool is present.
"""

from __future__ import annotations

import glob
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

# The gate-budget reader, on the same path-insert convention `tools/audit.py` and the other
# gates use: this file runs as a script (its own dir is already on the path) and is imported
# by the suite, and both must resolve the SAME reader (#94).
sys.path.insert(0, str(REPO / "tools"))
from gate_budget import (  # noqa: E402
    GateBudgetManifestError,
    gates_manifest_path,
    load_gate_budgets,
)

# A factory layout first, then this repo's own. Both are named so a tree carrying neither
# can say WHICH two paths it looked in rather than reporting a bare absence.
CANDIDATES = (
    REPO / "tools" / "questions",
    REPO / "TEMPLATE" / "tools" / "questions",
)

# THE CAP IS DERIVED FROM THE DECLARED BUDGET IT SITS UNDER (#629 rider).
#
# The invariant, as ruled: an internal cap must be DERIVED from the declared budget it sits
# under; where no budget is declared there is NO cap, and the gate says so.
#
# Why the cap exists at all survives that form; a literal does not. Its job is to turn a
# would-be HARNESS kill into a SELF-REPORTED failure that carries a reason -- a run that hangs
# should say so HERE, with its own account, instead of being stopped by the wall above it and
# read as an UNKNOWN nobody explained. That justification only holds while the cap TRACKS the
# wall it guards, and it did not.
#
# MEASURED (#629). The cap was `2543`, justified by a docstring asserting 2543.55 was this
# gate's declared budget (`4 x 635.7 + 0.75`). The manifest was then re-measured to
# `measured_sec 843.17`, `margin_x 4.001`, `budget_sec 3373.43` -- and the literal and its
# docstring stayed behind, so the cap sat 830.43 s BELOW the budget it exists to sit under. A
# run between 2543 s and 3373 s, i.e. INSIDE its own declared allowance, was reported as a
# FAIL here. A literal plus a stated basis that has since moved is the same "a stated basis
# nothing re-derives" shape #208 and #230 both found one layer down.
#
# So the number is READ, never written: `selftest_cap()` resolves this gate's own entry
# through the shared reader and sits CAP_HEADROOM_SEC under it, which keeps the cap's
# justification (the harness never wins the race) while removing the second source for one
# number. The derivation is printed on every run, so the value is checkable rather than
# asserted.
BUDGET_KEY = "tests/test_questions.py"

CAP_HEADROOM_SEC = 1.0
"""How far under the declared wall the internal cap sits.

SMALL, and its size is the whole point: a cap that is a large FRACTION of the budget turns a
slow-but-legitimate run into a FAIL, which is the defect #629 filed. One whole second is
enough to lose the race to the harness reliably, and stays negligible against a 3373 s wall.
"""


def selftest_cap() -> tuple[float | None, str]:
    """This gate's internal cap, DERIVED from its declared budget, and the derivation in words.

    `(None, reason)` when no budget is declared: the invariant says there is then no cap, and
    the gate SAYS SO rather than inventing a number -- an undeclared gate's only real bound is
    the audit's own wall, and a cap invented here would be a second, quieter wall below it.

    Raises `GateBudgetManifestError` for a manifest that exists and cannot be read, on the
    same rule `gate_budget` itself states: an unreadable budget set is indistinguishable from
    no budget set, and defaulting over it would silently re-cap every gate.
    """
    budgets = load_gate_budgets()
    budget_sec, source = budgets.resolve(BUDGET_KEY)
    if source != "declared":
        return None, (
            f"no declared budget for {BUDGET_KEY} — no internal cap, so a hung selftest is "
            f"bounded only by the audit's own wall"
        )
    cap = budget_sec - CAP_HEADROOM_SEC
    return cap, (
        f"{cap:.2f}s, derived from the declared {budget_sec:.2f}s for {BUDGET_KEY}"
    )

# ---------------------------------------------------------------------------
# THE TERM-REAP LEG (leshchenko1979/opencrabs#1132)
# ---------------------------------------------------------------------------
#
# WHY THIS LEG EXISTS. The selftest mints a scratch root (`questions-selftest-<rand>`, via
# `tempfile.mkdtemp`) and spawns dozens of probe children plus a `node` renderer. Its
# `finally` rmtrees that root, but a SIGTERM lands BEFORE `finally` can run: every timed-out
# or Ctrl-C'd run used to leave its root behind and its mid-flight probes alive (measured
# 2026-11-30: 14 orphan roots in /tmp, oldest 2026-11-23). The fix is three parts --
# `os.setsid()` at selftest entry so the whole tree shares one process group, a TERM/INT/HUP
# trap that killpg's the tracked children and sweeps every same-pgid pid, and
# `start_new_session=True` on each child it spawns -- and THIS leg is the contract: TERM a
# selftest mid-flight, then require that NOTHING survives and NO scratch root is left.
#
# THE VERDICT IS TWO-SIDED. The child's rc must be 143 (128+SIGTERM: the trap ran and
# `os._exit`'d) or 0 (the selftest finished inside the window and needed no trap). A
# negative rc -- the process killed BY the signal, trap never installed -- is a red even when
# the scratch dir happens to look clean, because it names a run the handler did not own. That
# is the shape the defect had: the caller's bound killed the interpreter and left the rest.
#
# WHO COUNTS AS A SURVIVOR. Not "anything whose cmdline names this checkout" -- that matches
# the harness's own wrapper shell and reds on a bystander, a mistake the executing copy of
# this leg measured 4/4 before replacing it. A survivor is a pid in the selftest's own PPID
# TREE (snapshotted while its parent still lived: `start_new_session` moves a child's session
# and pgid, never its ppid) or one still carrying this run's own scratch root in its
# ENVIRONMENT. Ancestry is only readable while the parent is alive -- once it exits, orphans
# are reparented to init and every link to the run is gone -- so the tree is sampled every
# second and the union over the run is the population.
#
# THE SCRATCH DIR IS PRIVATE, which is stricter than the executing copy and cheaper. That
# copy globs `/tmp/questions-selftest-*` and needs a pre-run baseline so a historical orphan
# does not red it forever, and a concurrent peer lane minting a root inside its window still
# races it. HERE the child gets a `TMPDIR` of our own (mode 0700), so the roots arm can only
# ever see roots this leg's own child created. The baseline is kept anyway -- it is empty by
# construction, and an empty baseline that is still SUBTRACTED is the statement that the
# subtraction is not what makes the arm pass.

TERM_AT = 25
"""Seconds of live selftest before the TERM lands.

MEASURED, and the point of the number: the selftest must be MID-FLIGHT when the signal
arrives, or the trap is never exercised. Deep enough to have spawned probe children and a
`node` renderer, short enough that this leg stays a leg and not a second copy of the gate.
"""

DRAIN = 8
"""Seconds to wait for the parent to exit after the TERM, then for stragglers to die."""


def _proc_stat(pid):
    """(state, ppid, pgid, starttime) for `pid`, or None if it vanished.

    Field 5 of `/proc/<pid>/stat` is pgrp and field 22 is starttime; the comm field (field 2)
    may hold spaces and parens, so everything is split from the LAST `)`. starttime is carried
    because a bare pid is NOT an identity: a pid that died and was RECYCLED would otherwise be
    reported as a survivor of a run it never joined.
    """
    try:
        with open("/proc/%s/stat" % pid, "rb") as fh:
            fields = fh.read().rsplit(b")", 1)[1].split()
        return (fields[0].decode("ascii", "replace"),
                int(fields[1]), int(fields[2]), int(fields[19]))
    except (OSError, ValueError, IndexError):
        return None


def _descendants(root_pid):
    """Every live pid whose ppid chain reaches `root_pid`, mapped to its starttime."""
    kids = {}
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        st = _proc_stat(entry)
        if st is not None:
            kids.setdefault(st[1], []).append((int(entry), st[3]))
    found, frontier = {}, [root_pid]
    while frontier:
        for kid, start in kids.get(frontier.pop(), ()):
            if kid not in found:
                found[kid] = start
                frontier.append(kid)
    return found


def _own_roots(pids):
    """The `questions-selftest-*` root(s) THIS run is using, read from `pids`.

    Attribution is read from the DESCENDANTS, never from the selftest itself: `/proc/<pid>/
    environ` is the environment the process was EXEC'd with, and `--selftest` sets
    `OC_QUESTIONS_DIR` with an in-process `os.environ` assignment, which the kernel never
    records. Measured: the string is absent from the selftest's own environ and present in
    every child it spawns (those get an explicit `env=`), which is also exactly the set that
    would leak. `cwd` is checked too, for a child that re-execs with a scrubbed environment
    but still stands in the tree it is writing to.
    """
    found = set()
    for pid in pids:
        try:
            with open("/proc/%s/environ" % pid, "rb") as fh:
                env = fh.read()
        except OSError:
            env = b""
        for entry in env.split(b"\0"):
            if entry.startswith(b"OC_QUESTIONS_DIR="):
                root = os.path.dirname(
                    entry.split(b"=", 1)[1].decode("utf-8", "replace"))
                if os.path.basename(root).startswith("questions-selftest-"):
                    found.add(root)
        try:
            cwd = os.readlink("/proc/%s/cwd" % pid)
        except OSError:
            continue
        # The root may be the cwd ITSELF (a probe standing in the fixture store) or an
        # ANCESTOR of it, so the path is cut at the `questions-selftest-*` component rather
        # than compared at a fixed depth: this leg's root sits under a private TMPDIR
        # (`/tmp/q-noleak-*/questions-selftest-*`), so a 3-component prefix would name the
        # scratch dir and never match.
        for part in cwd.split(os.sep):
            if part.startswith("questions-selftest-"):
                found.add(cwd[:cwd.index(part) + len(part)])
                break
    return found


def _env_pids(roots):
    """Live pids whose ENVIRONMENT still names one of `roots` -- the second detector.

    `_descendants` can only report a child it managed to snapshot while the parent lived. A
    process that outlived the sweep while carrying this run's own random root in
    `OC_QUESTIONS_DIR` is unambiguously ours. No other run can carry this root, so the match
    is scoped by the root and not by a checkout path.
    """
    wanted = [r.encode() for r in roots]
    if not wanted:
        return set()
    out = set()
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open("/proc/%s/environ" % entry, "rb") as fh:
                env = fh.read()
        except OSError:
            continue  # gone, or not readable -- not a leak this scan can see
        if any(w in env for w in wanted):
            out.add(int(entry))
    return out


def _leak_scan(tree, pre_roots, my_roots, scratch):
    """(survivors, leftover_roots) for THIS run only.

    Two things are NOT survivors, and both keep the leg from measuring the kernel's
    bookkeeping instead of the trap: a ZOMBIE (holds no fd, writes nothing, init reaps it --
    a process still in its exit path when the drain poll ends would otherwise red the leg for
    being slow to be collected), and a RECYCLED PID (the snapshot's pid now belongs to a
    different process, which the starttime tells apart).
    """
    survivors = []
    for pid, start in tree.items():
        st = _proc_stat(pid)
        if st is None or st[0] == "Z" or st[3] != start:
            continue
        survivors.append(pid)
    for pid in _env_pids(my_roots) - set(tree):
        st = _proc_stat(pid)
        if st is None or st[0] == "Z":
            continue
        survivors.append(pid)
    if my_roots:
        leftover = sorted(r for r in my_roots if os.path.isdir(r))
    else:
        leftover = sorted(
            set(glob.glob(os.path.join(scratch, "questions-selftest-*"))) - pre_roots)
    return sorted(survivors), leftover


def _leak_predicate_control(scratch):
    """Prove the roots arm BITES on a root that exists and reads CLEAN on one that does not.

    A green leak verdict is worth nothing if the predicate cannot fail, so the two halves are
    driven here on a directory this control owns: created -> reported as leftover; removed ->
    reported clean.
    """
    fake = tempfile.mkdtemp(prefix="questions-selftest-", dir=scratch)
    created = _leak_scan({}, set(), {fake}, scratch)[1]
    os.rmdir(fake)
    removed = _leak_scan({}, set(), {fake}, scratch)[1]
    return created == [fake] and removed == []


def leak_leg(tool: Path) -> int:
    """TERM the selftest mid-flight; require ZERO survivors and ZERO leftover roots.

    `0` the contract held (and its control bit); `1` a survivor, a leftover root, a wrong rc,
    a wedged handler, or a control that did not bite.
    """
    print("  leg: TERM at %ds, drain %ds, private TMPDIR" % (TERM_AT, DRAIN))
    scratch = tempfile.mkdtemp(prefix="q-noleak-")
    try:
        if not _leak_predicate_control(scratch):
            print("  FAIL: the leak predicate's own control did not bite -- a root that "
                  "exists was not reported, or an absent one was")
            return 1
        pre_roots = set(glob.glob(os.path.join(scratch, "questions-selftest-*")))
        env = dict(os.environ)
        env["TMPDIR"] = scratch
        env["OC_TOOLS_NOLOG"] = "1"
        p = subprocess.Popen(
            [sys.executable, str(tool), "selftest"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env=env, start_new_session=True,
        )
        tree, my_roots = {}, set()
        deadline = time.monotonic() + TERM_AT
        while time.monotonic() < deadline:
            tree.update(_descendants(p.pid))
            my_roots |= _own_roots(tree)
            if p.poll() is not None:
                break   # finished inside the window: rc 0 is a legal outcome
            # ONE sample a second: each sample is a full /proc walk, and a leg that adds
            # load to the box it is timing is measuring itself. The sample that MATTERS is
            # the decisive one below, taken the instant the TERM lands.
            time.sleep(1.0)
        tree.update(_descendants(p.pid))
        my_roots |= _own_roots(tree)
        early = p.poll() is not None
        try:
            os.kill(p.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass

        t0 = time.monotonic()
        while time.monotonic() - t0 < DRAIN:
            if p.poll() is not None:
                break
            time.sleep(0.2)
        if p.poll() is None:   # handler wedged: force-fail loudly
            p.kill()
            p.wait(timeout=5)
            print("  FAIL: the selftest survived TERM+KILL after %ds -- the trap did not "
                  "run" % DRAIN)
            return 1

        survivors, new_roots = _leak_scan(tree, pre_roots, my_roots, scratch)
        if survivors or new_roots:
            print("  FAIL: TERM leaked -- survivors=%s leftover_roots=%s (this run's root "
                  "sources: %s)" % (survivors, new_roots, sorted(my_roots) or "unknown"))
            return 1
        if p.returncode not in (0, 143):
            print("  FAIL: selftest rc=%s under TERM (want 143 = the trap ran, or 0 = it "
                  "finished first) -- a negative rc means the signal killed the interpreter "
                  "and nothing reaped the tree" % p.returncode)
            return 1
        if early:
            print("  note: the selftest finished inside the %ds window (rc %s), so this run "
                  "did not exercise the trap -- the contract held, but the bound was not "
                  "reached" % (TERM_AT, p.returncode))
        print("  ok   - TERM at %ds: rc %s, 0 survivors, 0 leftover roots (%d pid(s) "
              "snapshotted, root(s) %s)"
              % (TERM_AT, p.returncode, len(tree), sorted(my_roots) or "unread"))
        return 0
    finally:
        shutil.rmtree(scratch, ignore_errors=True)

# NON-VACUITY FLOOR. The selftest reported 237 checks on 2026-09-27; the floor is well below
# it, so a run that STOPPED EARLY is caught without pinning a count that moves every time a
# probe is added. A clean verdict over a near-empty population must not read as a clean one.
MIN_CHECKS = 50

# ---------------------------------------------------------------------------
# THE TIMEOUT-REAP LEG (leshchenko1979/opencrabs#1132, second mechanism)
# ---------------------------------------------------------------------------
#
# WHY THIS LEG EXISTS, and why `leak_leg` does not cover it. That leg kills the run with a
# SIGNAL, which the trap handles. A probe that merely TIMES OUT takes a different path and
# the trap cannot help: a timeout is not a signal. MEASURED 2026-12-30 on a box at load 16 on
# 4 cores, driving a probe shaped like this tool's own `run()`:
#
#   * `proc.kill()` reaped the LEADER only. The grandchild (the `node render.mjs` shape)
#     inherits the session AND the stdout/stderr pipes, so it survived and kept writing into
#     the fixture store -- 6 files still standing AFTER `shutil.rmtree(...,
#     ignore_errors=True)` returned, and the run exited 0;
#   * the unbounded `proc.communicate()` that followed the kill BLOCKED FOREVER on the pipe
#     that grandchild still held (measured: still blocked at 8.00 s with the leader dead).
#
# So this leg is the contract for the timeout path: a probe that times out while a grandchild
# writes must RETURN inside a bound and leave ZERO roots behind. Both arms are asserted,
# because each is a measured failure -- a wedged call is a red, not a hang, and a root that
# outlives the cleanup is a STATED failure rather than a silent pass.
#
# IT DRIVES THE TOOL'S OWN FUNCTIONS, by path import, never a copy of their logic: a leg that
# re-implemented the sequence would pass on a tool whose real timeout path was still broken,
# which is the whole class of defect #1132 is about.

TIMEOUT_LEG_BOUND = 40
"""Hard bound on the timeout leg: a `probe_run` that wedges is a FAIL, never a hang."""

TIMEOUT_LEG_PROBE = 2.0
"""Seconds the probe is allowed before the leg's own timeout fires."""

TIMEOUT_LEG_CONTROL_BOUND = 8
"""Bound for the CONTROL run only: its stub wedges on purpose, so the control must be cheap."""


def _leg_verdict(control: bool, failed: bool, message: str) -> int:
    """The leg's return value, INVERTED under `control` (#1132 non-vacuity).

    A control run is this leg driven against a stub that IS the defect (the pre-fix
    `proc.kill()` + unbounded `communicate()`): there, the leg FAILING is the pass. Without
    it a clean verdict could be the verdict of a predicate that cannot bite.
    """
    if control:
        if failed:
            print("  ok   - control: the leg BITES on the pre-fix timeout shape (%s)" % message)
            return 0
        print("  FAIL: control: the leg PASSED on the pre-fix timeout shape -- its clean "
              "verdict means nothing (%s)" % message)
        return 1
    print(("  FAIL: " if failed else "  ok   - ") + message)
    return 1 if failed else 0


def _pids_naming(root: str) -> list:
    """Every live (non-zombie) pid whose ENVIRONMENT names `root` (#1132 attribution).

    The root is random and private to one run, so no peer lane's process can carry it: the
    match is scoped by the root, never by a command line (which would match a wrapper shell).
    """
    wanted = root.encode()
    found = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open("/proc/%s/environ" % entry, "rb") as fh:
                blob = fh.read()
            with open("/proc/%s/stat" % entry, "rb") as fh:
                state = fh.read().rsplit(b")", 1)[1].split()[0]
        except (OSError, IndexError):
            continue
        if wanted in blob and state != b"Z":
            found.append(int(entry))
    return sorted(found)


def _kill_by_root(root: str) -> list:
    """Kill the process GROUPS of every pid naming `root`; return the pids found (#1132).

    Used only to leave the BOX clean after a leg has already recorded a failure -- the leg's
    verdict must not depend on this, and this must not depend on a name-wide kill.
    """
    import signal

    pids = _pids_naming(root)
    groups = set()
    for pid in pids:
        try:
            with open("/proc/%d/stat" % pid, "rb") as fh:
                groups.add(int(fh.read().rsplit(b")", 1)[1].split()[2]))
        except (OSError, ValueError, IndexError):
            continue
    for pgrp in groups:
        if pgrp <= 1:
            continue
        try:
            os.killpg(pgrp, signal.SIGKILL)
        except OSError:
            pass
    for pid in pids:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    return pids


def _timeout_leg_control() -> int:
    """Non-vacuity: the leg must RED on the PRE-FIX timeout shape, not pass it.

    The stub is the defect verbatim -- `proc.kill()` on the LEADER only, then an unbounded
    `proc.communicate()` -- and it is written to a real module so the leg drives it through
    the SAME path a real tool takes (`probe_run` imported by path, never a copy of the logic).
    """
    stub = tempfile.mkdtemp(prefix="q-timeout-stub-")
    path = os.path.join(stub, "stub_questions.py")
    try:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(
                "import os, subprocess\n"
                "def probe_run(argv, env, timeout, live=None):\n"
                "    proc = subprocess.Popen(argv, env=env, stdout=subprocess.PIPE,\n"
                "                            stderr=subprocess.PIPE, text=True,\n"
                "                            start_new_session=True)\n"
                "    try:\n"
                "        out, err = proc.communicate(timeout=timeout)\n"
                "    except subprocess.TimeoutExpired:\n"
                "        proc.kill()\n"
                "        out, err = proc.communicate()\n"
                "        raise\n"
                "    return proc.returncode, out, err\n"
                "def reap_root(path, tries=3):\n"
                "    return not os.path.exists(path)\n"
            )
        return timeout_leg(Path(path), bound=TIMEOUT_LEG_CONTROL_BOUND, control=True)
    finally:
        shutil.rmtree(stub, ignore_errors=True)


def timeout_leg(tool: Path, bound: float = 0.0, control: bool = False) -> int:
    """Time out a WRITING grandchild through the tool's own `probe_run`; require a clean reap.

    `0` the contract held (and, in control mode, the leg bit); `1` a survivor, a leftover
    root, a call that did not return inside `bound`, or a control that did not bite.
    """
    import importlib.machinery
    import importlib.util
    import threading

    bound = bound or TIMEOUT_LEG_BOUND
    print("  leg: timeout at %.1fs with a writing grandchild, bound %gs"
          % (TIMEOUT_LEG_PROBE, bound))
    loader = importlib.machinery.SourceFileLoader("questions_under_test", str(tool))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(
        "questions_under_test", loader))
    try:
        loader.exec_module(module)
    except Exception as exc:  # a broken import is a red, never a skipped leg
        return _leg_verdict(control, True,
                            "cannot import %s to drive its probe_run: %r" % (tool, exc))
    for name in ("probe_run", "reap_root"):
        if not hasattr(module, name):
            return _leg_verdict(
                control, True,
                "%s carries no %s -- the timeout path has no testable seam, so this leg can "
                "examine nothing" % (tool, name))

    scratch = tempfile.mkdtemp(prefix="q-timeout-")
    root = os.path.join(scratch, "questions-selftest-timeout")
    try:
        store = os.path.join(root, "store")
        os.makedirs(store, exist_ok=True)
        # The grandchild this leg is really about: a WRITER holding the inherited pipes.
        # Deliberately not silenced -- its stdout/stderr ARE the pipes `probe_run` reads,
        # which is exactly what makes the read after the kill able to block forever.
        grandchild = (
            "import os, sys, time\n"
            "target = sys.argv[1]\n"
            "deadline = time.time() + 60\n"
            "n = 0\n"
            "while time.time() < deadline:\n"
            "    n += 1\n"
            "    with open(os.path.join(target, 'w%d' % n), 'w') as fh:\n"
            "        fh.write('x' * 4096)\n"
            "    sys.stdout.write('writing %d\\n' % n)\n"
            "    sys.stdout.flush()\n"
            "    time.sleep(0.05)\n"
        )
        leader = (
            "import subprocess, sys, time\n"
            "subprocess.Popen([sys.executable, '-c', %r, sys.argv[1]])\n"
            "time.sleep(60)\n" % grandchild
        )
        env = dict(os.environ)
        env["OC_TOOLS_NOLOG"] = "1"
        # The root travels in the ENVIRONMENT of the tree, which is how a survivor is
        # attributed: the path is random and private to this leg, so no peer lane's process
        # can carry it, and a pid still naming it is unambiguously ours.
        env["OC_QUESTIONS_DIR"] = store
        # THE CALL IS BOUNDED, NOT TIMED AFTER THE FACT. If `probe_run` regressed to the
        # deadlock this leg exists to catch, calling it inline would hang THIS leg -- and a
        # gate that hangs is a gate with no verdict. It runs on a daemon thread instead: a
        # thread still alive at the bound is a FAIL, and the leg then reports what it found.
        result: list = []

        def _call():
            try:
                result.append(module.probe_run([sys.executable, "-c", leader, store],
                                               env, TIMEOUT_LEG_PROBE))
            except BaseException as exc:      # noqa: BLE001 -- reported, never raised
                result.append(exc)

        worker = threading.Thread(target=_call, daemon=True)
        t0 = time.monotonic()
        worker.start()
        worker.join(bound)
        elapsed = time.monotonic() - t0
        if worker.is_alive():
            stray = _kill_by_root(root)       # leave the BOX clean; the verdict is below
            return _leg_verdict(
                control, True,
                "probe_run did NOT return within %gs for a %.1fs timeout -- the read after "
                "the kill is blocked on a grandchild's pipe (the deadlock #1132 measured); "
                "%d stray pid(s) %s had to be killed by hand"
                % (bound, TIMEOUT_LEG_PROBE, len(stray), stray))
        if not result:
            return _leg_verdict(control, True, "probe_run returned nothing")
        if isinstance(result[0], BaseException):
            return _leg_verdict(control, True,
                                "probe_run raised on a timeout instead of returning: %r"
                                % result[0])
        rc, _out, _err = result[0]
        if rc == 0:
            return _leg_verdict(control, True,
                                "probe_run returned rc=0 for a probe IT had to kill on timeout")

        survivors = _pids_naming(root)
        if survivors:
            _kill_by_root(root)
            return _leg_verdict(
                control, True,
                "the timeout leaked %d survivor(s) %s -- the kill reached the leader only, "
                "so its grandchild is still writing into the root"
                % (len(survivors), survivors))

        if not module.reap_root(root):
            return _leg_verdict(
                control, True,
                "root %s SURVIVED its own cleanup -- a cleanup that reports nothing is a "
                "claim, not a cleanup" % root)
        return _leg_verdict(control, False,
                            "timeout at %.1fs: returned in %.1fs, 0 survivors, 0 leftover "
                            "roots" % (TIMEOUT_LEG_PROBE, elapsed))
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def main() -> int:
    tool = next((p for p in CANDIDATES if p.is_file()), None)
    if tool is None:
        print("SKIP: no questions instrument in this tree -- looked for %s and %s"
              % (CANDIDATES[0].relative_to(REPO), CANDIDATES[1].relative_to(REPO)))
        return 0

    print("gate: %s selftest" % tool.relative_to(REPO))

    # THE CAP, RESOLVED AND PRINTED (#629 rider). Printed on EVERY run, so the number is
    # checkable against the manifest beside it instead of being taken on trust -- the defect
    # was precisely a stated basis that nothing re-derived.
    try:
        cap_sec, cap_note = selftest_cap()
    except GateBudgetManifestError as exc:
        print("FAIL: the gate-budget manifest exists and cannot be read: %s" % exc)
        print("      an unreadable budget set is indistinguishable from no budget set, and")
        print("      inventing a cap over it would be the silent re-cap this gate removes")
        return 1
    print("  cap: %s" % cap_note)
    print("       manifest: %s" % gates_manifest_path())

    # THE TERM-REAP CONTRACT RUNS FIRST, and first ON PURPOSE: it costs ~33 s and the
    # selftest below costs the gate's whole budget, so a run that leaks is named in half a
    # minute rather than after the full battery. It does not REPLACE the battery --
    # the two answer different questions (does TERM reap the tree; does the tool still work
    # end to end) and a green verdict requires both.
    if leak_leg(tool) != 0:
        return 1
    # THE TIMEOUT-REAP CONTRACT AND ITS CONTROL (#1132's second mechanism). The TERM leg
    # above handles a SIGNAL; this one handles a timeout, which is not a signal and so cannot
    # be reached by the trap. Its CONTROL runs first and must BITE on the pre-fix shape -- a
    # leg whose predicate cannot fail is worth no verdict.
    if _timeout_leg_control() != 0:
        return 1
    if timeout_leg(tool) != 0:
        return 1

    try:
        proc = subprocess.run(
            [sys.executable, str(tool), "selftest"],
            capture_output=True, text=True, timeout=cap_sec,
        )
    except subprocess.TimeoutExpired:
        print("FAIL: the selftest exceeded %.2f s -- a timeout is UNKNOWN, never a pass"
              % cap_sec)
        return 1

    out = (proc.stdout or "") + (proc.stderr or "")
    checks = len(re.findall(r"^  ok\b", out, re.M))
    for line in out.strip().splitlines()[-6:]:
        print(line)

    if proc.returncode != 0:
        print("FAIL: the selftest exited %d" % proc.returncode)
        return 1
    if "all checks passed" not in out:
        print("FAIL: the selftest exited 0 without reporting a clean run")
        return 1
    if checks < MIN_CHECKS:
        print("FAIL: a clean verdict over %d check(s) -- the population is non-empty by "
              "construction, so a near-zero count means the run did not happen"
              % checks)
        return 1

    print("the questions selftest passed: %d check(s) examined" % checks)
    return 0


if __name__ == "__main__":
    sys.exit(main())
