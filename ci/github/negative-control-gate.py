#!/usr/bin/env python3
"""The negative-control gate's runner (invoked by the workflow).

Reusable: this file lives in servyi/lints, but runs against the
CALLER's checkout (the caller's git history and workspace; cwd stays
the caller's repo root).  The spans tool is injected via SPANS_BIN
(built beforehand from this repo's standalone tools/test-spans crate)
so the caller workspace needs no test-spans of its own.

A FILE (not a heredoc): running a script puts its own directory first
on sys.path, so `import region_diff` resolves regardless of cwd or
GITHUB_WORKSPACE quirks. Env: BRANCHES COSMETIC BASE_SHA HEAD_SHA
SPANS_BIN (optional).
"""
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import region_diff

branches = json.loads(os.environ["BRANCHES"])
cosmetic = set(json.loads(os.environ.get("COSMETIC", "[]")))
base, head = (os.environ.get("BASE_SHA") or ""), (os.environ.get("HEAD_SHA") or "")
if not base or not head:
    # Non-PR events (push, workflow_dispatch) carry no pull_request
    # context: the gate is per-PR by construction, so skip with a
    # clear line instead of diffing empty SHAs (issue #31).
    print("no pull_request context (BASE_SHA/HEAD_SHA unset) — "
          "the negative control applies to pull requests; skipping")
    sys.exit(0)

def sh(*cmd, check=True):
    return subprocess.run(cmd, capture_output=True, text=True, check=check)

def spans_for(file, text):
    # Write the version to a temp file and ask test-spans.
    import tempfile
    with tempfile.NamedTemporaryFile("w", suffix=".rs", delete=False) as f:
        f.write(text); tmp = f.name
    if os.environ.get("SPANS_BIN"):
        out = sh(os.environ["SPANS_BIN"], tmp, check=False)
    else:
        out = sh("cargo", "run", "-q", "-p", "test-spans", "--", tmp, check=False)
    os.unlink(tmp)
    if out.returncode != 0:
        return None  # unparseable: treat as no spans (whole file rules)
    try:
        return json.loads(out.stdout.strip().splitlines()[-1])
    except Exception:
        return None

region_diff.spans_of = spans_for

# ── Touched test FILES (deletions exempt) ──
diff = sh("git", "diff", "--name-only", "--diff-filter=ACMR", base, head).stdout
touched = sorted(l for l in diff.splitlines() if l.endswith(".rs"))
if not touched:
    print("no touched rust files — gate passes vacuously")
    sys.exit(0)
print("touched files:")
for t in touched:
    print("  ", t)

# ── Per-file: which TESTS changed (base vs head)? ──
# This is the coverage unit now: a test (by span path).
head_texts, base_texts = {}, {}
changed_tests = {}   # (file, test_path) -> kind
span_kind = {}       # (file, test_path) -> "fn" | "mod"
for f in touched:
    b = sh("git", "show", f"{base}:{f}", check=False).stdout
    h = sh("git", "show", f"{head}:{f}", check=False).stdout
    if b == h:
        continue
    base_texts[f], head_texts[f] = b, h
    sp_a = spans_for(f, b) or []
    sp_h = spans_for(f, h) or []
    for s in sp_h:
        span_kind[(f, s["path"])] = s.get("kind", "fn")
    for s in sp_a:
        span_kind.setdefault((f, s["path"]), s.get("kind", "fn"))
    for path, kind in region_diff.changed_test_regions(f, sp_a, b, sp_h, h):
        changed_tests[(f, path)] = kind
if not changed_tests:
    print("no changed test regions — gate passes (library-only PR)")
    sys.exit(0)
print("changed tests:")
for (f, p), k in sorted(changed_tests.items()):
    print(f"   {f} :: {p} ({k})")

# Cosmetic opt-out: listed tests drop out of coverage AND
# rule 1 (human reviewers verify the claim).
dropped = [(f, p) for (f, p) in changed_tests if p in cosmetic or f"{f}::{p}" in cosmetic]
for d in dropped:
    print(f"   cosmetic opt-out: {d[0]} :: {d[1]} (human-verified)")
need = {k: v for k, v in changed_tests.items() if k not in dropped}
# Coverage is about RUNNABLE tests: a cfg(test) MODULE span ("mod")
# is diffed by rule 1 but maps to no test (cargo test -- mod
# --exact matches nothing); a removed test no longer runs anywhere.
need = {k: v for k, v in need.items()
        if span_kind.get(k, "fn") != "mod" and v != "removed"}
if not need:
    print("gate ok: every changed test is cosmetic-opt-out")
    sys.exit(0)

# ── Rule 1 (span-level): on each declared branch, every
# ── NOT-opted-out test region must be cosmetic-equal.  ──
# Every violation is collected and reported — one round of fixing.
missing, fetched, violations = [], {}, []
for b in branches:
    ref = b[1:] if b.startswith("/") else b
    if sh("git", "fetch", "--depth=1", "origin", ref, check=False).returncode != 0:
        missing.append(ref)
        continue
    sha = sh("git", "rev-parse", f"origin/{ref}").stdout.strip()
    fetched[ref] = sha
    for f in head_texts:
        br = sh("git", "show", f"{sha}:{f}", check=False).stdout
        sp_b = spans_for(f, br) or []
        sp_h = spans_for(f, head_texts[f]) or []
        for path, kind in region_diff.changed_test_regions(f, sp_b, br, sp_h, head_texts[f]):
            if kind == "changed" and (f, path) not in dropped:
                violations.append((ref, f, path))
for ref in missing:
    print(f"REJECT: branch {ref} not found")
for ref, f, path in violations:
    print(f"REJECT: {ref} changes test {f} :: {path} beyond whitespace")
if missing or violations:
    sys.exit(1)
if branches:
    print("rule 1 ok: every branch is test-region-identical (whitespace-neutral)")
else:
    print("no declared branches — self-control is the only path")

# ── The RUNNER: how a test file/target executes. ──
def runner_of(file):
    """How a touched file's tests execute — from its path RELATIVE to the
    crate that owns it, so a crate at a repository root is recognized
    exactly like one in a subdirectory.

    The path used to be matched from the repository root with a directory
    required in front of `/src/` or `/tests/`: for the root crate it
    matched nothing at all — neither `src/lib.rs` nor `tests/<name>.rs`
    — and the gate crashed on the first of its changed tests."""
    crate = manifest_dir(file)
    if crate is None:
        return None
    parts = os.path.relpath(file, crate).split("/")
    # `<crate>/tests/<name>.rs`: one integration-test target
    if len(parts) == 2 and parts[0] == "tests" and parts[1].endswith(".rs"):
        return ("cargo", (crate, parts[1][:-3]))
    # any of the crate's own sources: inline #[cfg(test)] tests run
    # through the crate's own test target; the span path is already
    # module-qualified (e.g. "tests::inline_add_works") and fits
    # --exact directly.
    if parts[0] == "src" and file.endswith(".rs"):
        return ("unit", (crate,))
    # anything else (fixtures, examples, scripts): review-covered
    return None

def manifest_dir(file, sha="HEAD"):
    """Directory of the Cargo.toml that OWNS the file (nearest one up
    the tree, resolved in git so branch checkouts are honored) —
    including the repository root, where the crate that sits there
    lives ("." is returned for it).  Cargo is driven by --manifest-path
    from there: package-name guessing breaks when the directory is not a
    workspace member (a standalone tools/ crate) or the dir name differs
    from the package name."""
    parts = file.split("/")
    # down to i == 0: "<root>/Cargo.toml". The loop used to stop at 1,
    # so no file of a crate at the repository root had an owner.
    for i in range(len(parts) - 1, -1, -1):
        cand = "/".join(parts[:i] + ["Cargo.toml"])
        if sh("git", "cat-file", "-e", f"{sha}:{cand}", check=False).returncode == 0:
            return "/".join(parts[:i]) or "."
    return None


def in_crate(crate, *parts):
    """A repository-relative path inside `crate` ("." for the root)."""
    return "/".join(([crate] if crate != "." else []) + list(parts))


def manifest_path(crate):
    return os.path.join(crate, "Cargo.toml")


def unit_target_args(crate):
    """The cargo target selection a crate's inline tests run through: its
    library if it has one, otherwise its binaries (a bin-only crate has
    no `--lib`)."""
    has_lib = sh("git", "cat-file", "-e", f"HEAD:{in_crate(crate, 'src', 'lib.rs')}", check=False)
    return ["--lib"] if has_lib.returncode == 0 else ["--bins"]

def mod_prefix(file):
    """The MODULE path of a crate-source file inside its crate (Cargo's
    standard mapping) — the prefix libtest prints in front of a
    file-local test path.

    The span paths of `src/<module>.rs` are file-local (`tests::x`);
    libtest runs that test as `<module>::tests::x`.  Integration-test
    files and crate roots (src/lib.rs, src/main.rs, src/bin/*.rs —
    each its own crate root) print the span path as-is: no prefix.

    A wrong prefix here is not silent: it makes the test unmatchable,
    which reads as "never fails on any branch" and rejects the PR."""
    r = runner_of(file)
    if r is None or r[0] != "unit":
        return ""
    rel = os.path.relpath(file, r[1][0]).split("/")
    if len(rel) < 2 or rel[0] != "src" or not rel[-1].endswith(".rs"):
        return ""
    tail = rel[1:]
    # crate roots: their own test namespace, no prefix
    if tail == ["lib.rs"] or tail == ["main.rs"] or tail[:1] == ["bin"]:
        return ""
    if tail[-1] == "mod.rs":
        tail = tail[:-1]
    else:
        tail[-1] = tail[-1][: -len(".rs")]
    return "::".join(tail)

def full_name(file, path):
    """libtest's name for a span path of `file` (see mod_prefix)."""
    prefix = mod_prefix(file)
    return f"{prefix}::{path}" if prefix else path

def build_cmd(file):
    """The COMPILE-ONLY command for the targets a file's tests run in.

    Per-target on purpose: a whole-workspace --all-targets build is
    neither needed nor universally possible (e.g. rustc-driver-linked
    lint crates do not compile as lib-test targets) - the gate only
    owes proof that THESE tests can build and run.
    """
    r = runner_of(file)
    if r is None:
        return None
    m = ["cargo", "test", "--locked", "--manifest-path", manifest_path(r[1][0])]
    if r[0] == "unit":
        return m + unit_target_args(r[1][0]) + ["--no-run"]
    return m + ["--test", r[1][1], "--no-run"]

def builds(file):
    """Does this file's test target COMPILE?  False + stderr tail on
    failure (a broken build proves nothing, and the reason matters)."""
    cmd = build_cmd(file)
    if cmd is None:
        return True  # nothing to compile for this mapping
    r = sh(*cmd, check=False)
    if r.returncode != 0:
        tail = "\n".join((r.stderr or r.stdout or "").strip().splitlines()[-12:])
        print("    build failed ({}):\n{}".format(" ".join(cmd[2:]), tail))
    return r.returncode == 0

def run_test(file, path, check=False):
    """Single-test --exact run (the abort-attribution fallback).

    `path` is the FULL libtest name (see full_name) — the abort loop
    passes normalized names in."""
    r = runner_of(file)
    if r is None:
        return None
    m = ["cargo", "test", "--locked", "--manifest-path", manifest_path(r[1][0])]
    if r[0] == "unit":
        return sh(*m, *unit_target_args(r[1][0]), "--", path, "--exact", check=check)
    return sh(*m, "--test", r[1][1], "--", path, "--exact", check=check)

def run_target(file, mine=None, check=False):
    """Run the file's WHOLE test target unfiltered and return the set
    of FAILED test names (libtest prints 'test NAME ... FAILED').

    One run per target replaces per-test --exact invocations, and the
    failed set is what makes the old-tests-stay-green rule possible:
    the fault must be caught ONLY by the PR's own tests.

    An ABORTED binary (SIGABRT/SIGSEGV - the natural failure mode of
    FFI faults) prints no FAILED line for the crashing test, so a
    nonzero exit with no parsable result line triggers a per-test
    rerun (with --exact) over `mine` to attribute the crash."""
    r = runner_of(file)
    if r is None:
        return None
    m = ["cargo", "test", "--locked", "--manifest-path", manifest_path(r[1][0])]
    args = m + (unit_target_args(r[1][0]) if r[0] == "unit" else ["--test", r[1][1]])
    run = sh(*args, check=check)
    failed = set()
    ansi = re.compile(r"\x1b\[[0-9;]*m")
    for line in (run.stdout or "").splitlines():
        line = ansi.sub("", line).strip()
        if line.startswith("test ") and line.endswith("FAILED"):
            failed.add(line[len("test "):-len(" ... FAILED")].strip())
    aborted = run.returncode != 0 and "test result:" not in (run.stdout or "")
    if aborted and mine:
        print("    (target aborted - attributing by per-test rerun)")
        for path in sorted(mine):
            one = run_test(file, path, check=check)
            if one is not None and one.returncode != 0:
                failed.add(path)
    return failed

files = sorted({f for f, _ in need})
runnables = [(f, runner_of(f)) for f in files]
# Review-covered: a changed test region in a file no cargo target runs
# — a fixture, an example, or a target the PR keeps outside tests/ on
# purpose, like a live-test target that needs the real provider and is
# ignored in CI. Printed and dropped here: left in `need`, such a test
# can never fail (nothing runs it), and the final coverage check would
# read it as "passes on every branch" and reject the PR — the opposite
# of what review-covered means.
for f, r in runnables:
    if r is None:
        for (ff, p) in sorted(need):
            if ff == f:
                print(f"  {f} :: {p}: no cargo target — review-covered, not run by the gate")
runnables = [(f, r) for f, r in runnables if r is not None]
need = {k: v for k, v in need.items() if runner_of(k[0]) is not None}
if not runnables:
    print("changed tests map to no runner — gate passes (review covers them)")
    sys.exit(0)

# ── Target unions: every changed test of a RUNNER. ──
# One lib target carries the changed tests of many src files; the
# sweep runs that target once per FILE, so "the PR did not touch"
# (rules 4 and 6) must be judged against the UNION of changed tests
# mapped to the same runner — a changed test of another file failing
# in this file's run is the fault being caught, not a pre-covered one.
def target_key(file):
    r = runner_of(file)
    if r is None:
        return None
    if r[0] == "unit":
        return ("unit", r[1][0], tuple(unit_target_args(r[1][0])))
    return ("test", r[1][0], r[1][1])

target_changed = {}
for (f, p) in need:
    k = target_key(f)
    if k is not None:
        target_changed.setdefault(k, set()).add(full_name(f, p))

# ── Self-control: the LAST commit touching the FILE, the  ──
# ── specific test must FAIL there — and NOTHING ELSE may. ──
self_caught = set()
for f in sorted({f for (f, _p) in need}):
    # review-covered files were dropped from `need` before the runners
    # were mapped; every file left here has a cargo target
    out = sh("git", "rev-list", base + ".." + head, "--", f).stdout
    shas = out.split()
    if not shas:
        continue
    sha = shas[0]
    sh("git", "checkout", "-q", "--detach", sha)
    if not builds(f):
        for (ff, p) in sorted(need):
            if ff == f:
                print(f"  self-control {f} :: {p}: last-touch commit does not build — no proof")
        continue
    mine = {p for (ff, p) in need if ff == f}
    mine_full = {full_name(f, p) for p in mine}
    failed = run_target(f, mine=mine_full, check=False)
    # changed tests of OTHER files in the same runner are allowed to
    # fail here too (target_changed is the union)
    allowed = target_changed.get(target_key(f), set())
    for name in sorted(failed - allowed):
        print(f"REJECT: self-control {f}: existing test {name} already fails in the RED commit — "
              "the fault was covered before this PR; inject one the old tests miss")
    if failed - allowed:
        sys.exit(1)
    for p in sorted(mine):
        if full_name(f, p) in failed:
            print(f"  self-control {f} :: {p}: FAILS in its own last-touch commit")
            self_caught.add((f, p))
sh("git", "checkout", "-q", head)

need_b = {k: v for k, v in need.items() if k not in self_caught}
if not need_b:
    print("gate ok: every changed test is its own negative control")
    sys.exit(0)
if not branches:
    print("REJECT: changed tests with neither self-control nor declared branches:")
    for (f, p) in sorted(need_b):
        print(f"   {f} :: {p}")
    sys.exit(1)

# ── Branches: each remaining test must fail somewhere. ──
# Broken branches don't abort the sweep: every branch is built and
# every broken one reported, so one CI round lists everything.
results = {k: False for k in need_b}
broken = []
already = []  # (branch, file, old test name) — faults pre-covered
for ref, sha in sorted(fetched.items()):
    sh("git", "checkout", "-q", "--detach", sha)
    ok = all(builds(f) for (f, _) in sorted(need_b))
    print(f"=== {ref}: {'building' if ok else 'BROKEN'}")
    if not ok:
        broken.append(ref)
        continue
    for f in sorted({f for (f, _p) in need_b}):
        if runner_of(f) is None:
            continue  # review-covered: no cargo target runs it
        mine = {p for (ff, p) in need_b if ff == f}
        mine_full = {full_name(f, p) for p in mine}
        failed = run_target(f, mine=mine_full, check=False)
        # the union of changed tests in this runner: only failures
        # OUTSIDE it are pre-existing (rule 6)
        allowed = target_changed.get(target_key(f), set())
        for name in sorted(failed - allowed):
            already.append((ref, f, name))
        for (ff, p) in sorted(need_b):
            if ff == f:
                caught = full_name(f, p) in failed
                print(f"  {f} :: {p}: {'FAIL (caught)' if caught else 'pass'}")
                if caught:
                    results[(f, p)] = True

for ref, f, name in already:
    print(f"REJECT: branch {ref} — the fault is already caught by existing test {name} ({f}); "
          "inject a fault the OLD tests miss")
missed = [k for k, caught in results.items() if not caught]
rejected = bool(already)
if missed:
    print("REJECT: tests that pass on EVERY negative-control branch:")
    for (f, p) in sorted(missed):
        print(f"   {f} :: {p}")
    rejected = True
for ref in broken:
    print(f"REJECT: branch {ref} does not build — a broken negative control proves nothing")
    rejected = True
if rejected:
    sys.exit(1)
print("gate ok: every changed test fails on at least one branch")
