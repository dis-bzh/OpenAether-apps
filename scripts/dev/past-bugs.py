#!/usr/bin/env python3
"""Rules drawn from bugs this repository shipped, each checked over every configuration, then replayed on the release that had
the bug: a rule that does not turn red there, for that bug, guards nothing and fails this script.

Offline (rung: mocked): kustomize renders and the substitution Flux does, no cluster. The old releases come from the origin
remote. The infrastructure side has its own rules in OpenAether-infra, scripts/dev/past-bugs.py.

  past-bugs.py                 this checkout, then the replays
  past-bugs.py --only NAME     one rule; --no-replay leaves the replays out
"""
import argparse
import collections
import concurrent.futures
import itertools
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
Result = collections.namedtuple("Result", "cases failures")
# Written by every release of OpenAether-infra. Without one of them the store has no address, and the failure is meant to show.
ALWAYS_SET = {"CLUSTER_NAME", "BACKUP_TARGET_URL", "BACKUP_S3_BUCKET", "BACKUP_S3_ENDPOINT"}
SUBST = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?:(:=|:-)((?:[^}$]|\$\{[^}]*\})*))?\}")
Loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


class CannotRun(Exception):
    """The rule could not be evaluated: never a pass, and never the red a replay is looking for."""


def parallel(fn, items):
    with concurrent.futures.ThreadPoolExecutor(max(2, os.cpu_count() or 2)) as pool:
        return list(pool.map(fn, items))


def build(path, components=()):
    """The documents of a kustomize build, as text: Flux substitutes in this text, after kustomize dropped the quotes."""
    with tempfile.TemporaryDirectory() as tmp:
        rel = [os.path.relpath(p, os.path.realpath(tmp)) for p in (path, *components)]
        Path(tmp, "kustomization.yaml").write_text(yaml.safe_dump({"resources": rel[:1], "components": rel[1:]}))
        r = subprocess.run(["kubectl", "kustomize", "--load-restrictor=LoadRestrictionsNone", tmp], capture_output=True, text=True)
    if r.returncode:
        raise CannotRun(f"kustomize build of {path} with {[str(c) for c in components]}: {r.stderr[-300:]}")
    return re.split(r"^---\n", r.stdout, flags=re.M)


def substitute(text, env):
    """Flux postBuild: an unset or empty variable takes its default."""
    return SUBST.sub(lambda m: env.get(m[1]) or (substitute(m[3], env) if m[2] else ""), text)


def nulls(node, path=""):
    if isinstance(node, dict):
        return set().union(*(nulls(v, f"{path}.{k}") for k, v in node.items()))
    if isinstance(node, list):
        return set().union(*(nulls(v, f"{path}[{i}]") for i, v in enumerate(node)))
    return {path} if node is None else set()


def rule_null_field(root):
    """No field turns into a YAML null, which a schema refuses, whichever optional values a cluster has not set: every profile,
    each opt-in component alone and all of them together, every combination of the variables a manifest reads."""
    flux = root / "apps/flux"
    comps = sorted(p.parent for p in flux.glob("components/*/kustomization.yaml"))
    picks = [()] + [(c,) for c in comps] + ([tuple(comps)] if comps else [])
    profiles = sorted(p.parent for p in flux.glob("*/kustomization.yaml"))
    layer = sum(parallel(lambda pc: build(*pc), list(itertools.product(profiles, picks))), [])
    docs, bricks = {(d, frozenset()) for d in layer}, set()
    for text in set(layer):
        d = yaml.load(text, Loader)
        if d and d["apiVersion"].startswith("kustomize.toolkit.fluxcd.io/") and d["spec"].get("postBuild"):
            inline = frozenset(d["spec"]["postBuild"].get("substitute") or {})
            bricks.add((d["spec"]["path"], tuple(d["spec"].get("components") or ()), inline))
    if not bricks:
        raise CannotRun("no Flux Kustomization with a postBuild was rendered")
    for (_, _, inline), out in zip(bricks, parallel(lambda b: build(root / b[0], [root / b[0] / c for c in b[1]]), list(bricks))):
        docs |= {(d, inline) for d in out}

    cases, failures = 0, set()
    for text, inline in docs:
        if "${" not in text or re.search(r"kustomize\.toolkit\.fluxcd\.io/substitute: disabled", text):
            continue
        if "${" in SUBST.sub("", text):
            raise CannotRun(f"a substitution this script does not know: {re.search(r'.*[$][{].*', SUBST.sub('', text))[0]}")
        used = {m[1] for m in SUBST.finditer(text)}
        optional = sorted(used - ALWAYS_SET - inline)
        d = yaml.load(SUBST.sub("x", text), Loader)
        if d["kind"] == "ConfigMap":
            continue   # the API server reads a null in its data as "", and every cluster without an archive suffix has one
        base = nulls(d)
        for state in itertools.product((None, "", "x"), repeat=len(optional)):
            env = {**dict.fromkeys(used, "x"), **dict(zip(optional, state))}
            d = yaml.load(substitute(text, {k: v for k, v in env.items() if v is not None}), Loader)
            cases += 1
            unset = [k for k, v in zip(optional, state) if not v]
            failures |= {f"{d['kind']} {d['metadata']['name']}: {f[1:]} is null when {', '.join(unset)} is not set"
                         for f in nulls(d) - base}
    return Result(cases, sorted(failures, key=lambda f: (len(f), f)))


def existing_check(script):
    """A check CI already runs on this checkout, so only its replay is new here."""
    def rule(root):
        if root != REPO:   # the check of today on the tree of then; it finds its root from its own path
            shutil.copytree(REPO / "scripts", root / "scripts", dirs_exist_ok=True)
        r = subprocess.run([sys.executable, str(root / "scripts" / script)], cwd=root, capture_output=True, text=True)
        lines = [line.strip() for line in (r.stdout + r.stderr).splitlines() if line.strip()]
        return Result(1, (lines or ["no output"]) if r.returncode else [])
    return rule


Rule = collections.namedtuple("Rule", "check bug had_it says")
RULES = {
    "null-field": Rule(rule_null_field, "#270: `commit: null`, a cluster with git_ref alone deployed nothing", "0.6.0",
                       r"GitRepository openaether: spec\.ref\.commit is null when GIT_COMMIT"),
    "depends-on": Rule(existing_check("check-dependson-contracts.py"), "#38: OpenBao did not wait for Istio", "0.1.0",
                       r"foundation-vault.*istio"),
    "secret-store": Rule(existing_check("check-externalsecret-namespaces.py"),
                         "the secret store served any namespace", "0.2.0", r"openbao"),
}


def tree_at(tag, dst):
    ref = f"refs/tags/{tag}"
    git = ["git", "-C", str(REPO)]
    if subprocess.run([*git, "rev-parse", "-q", "--verify", ref], capture_output=True).returncode:   # CI has one commit
        r = subprocess.run([*git, "fetch", "-q", "--depth=1", "--no-tags", "origin", f"+{ref}:{ref}"], capture_output=True, text=True)
        if r.returncode:
            raise CannotRun(f"cannot fetch {ref}: {r.stderr.strip()}")
    archive = subprocess.run([*git, "archive", ref], capture_output=True, check=True).stdout
    subprocess.run(["tar", "-x", "-C", dst], input=archive, check=True)
    return Path(dst).resolve()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", choices=list(RULES))
    ap.add_argument("--no-replay", action="store_true")
    a = ap.parse_args()
    red = 0

    def say(ok, line):
        nonlocal red
        red += not ok
        print(f"  {'✓' if ok else '✗'} {line}", flush=True)

    for name, rule in RULES.items():
        if a.only and name != a.only:
            continue
        try:
            res = rule.check(REPO)
            say(res.cases > 0 and not res.failures, f"{name}: {res.cases} configuration(s), {len(res.failures)} red"
                + "".join(f"\n      {f}" for f in res.failures[:8]))
            if a.no_replay:
                continue
            with tempfile.TemporaryDirectory() as tmp:
                old = rule.check(tree_at(rule.had_it, tmp))
            found = [f for f in old.failures if re.search(rule.says, f)]
            say(bool(found), f"{name} on {rule.had_it}: " + (f"finds its bug: {found[0]}" if found else
                f"does NOT find its bug ({rule.bug}); it says {old.failures[:3] or 'all green'}"))
        except CannotRun as e:
            say(False, f"{name}: could not be evaluated: {e}")
    print(f"\n{red} red")
    return 1 if red else 0


if __name__ == "__main__":
    sys.exit(main())
