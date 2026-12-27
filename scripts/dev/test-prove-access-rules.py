#!/usr/bin/env python3
"""Tests of scripts/prove-access-rules.py: is a proof able to fail, and does the model answer like the real engines?

  (no option)          every known or invented defect must BREAK its proof, and an unknown construct must be refused
  --kyverno BINARY     the policy model against the Kyverno CLI, on every combination of the values that matter
  --openbao            the path model against a real OpenBao (docker): sys/capabilities, then real requests

Usage: python3 scripts/dev/test-prove-access-rules.py [--kyverno BINARY] [--openbao]
"""
import argparse
import copy
import importlib.util
import itertools
import json
import multiprocessing
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

import yaml
import z3

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("prove", HERE.parent / "prove-access-rules.py")
pr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pr)
FAILED = 0


def check(desc, ok, detail=""):
    global FAILED
    FAILED += not ok
    print(("ok   " if ok else "FAIL ") + desc + ("" if ok else f" -> {detail}"))


# --- a proof must be able to fail -------------------------------------------------------------------------------------

def test_kyverno_mutants():
    file, what, use, allowed = pr.kyverno_rules()[0]
    policy, config = pr.load(file)[0], pr.kyverno_config()

    def broken(desc, want, change=lambda p: None, conf=lambda c: None):
        p, c = copy.deepcopy(policy), dict(config)
        change(p["spec"]["rules"])
        conf(c)
        _, bad = pr.prove_kyverno(p, c, what, use, allowed)
        check(f"openbao-ca: {desc}", any(want in b for b in bad), bad)

    def res(r, block):
        return r[0][block]["any"][0]["resources"]

    check("openbao-ca: the policy as committed is proved", not pr.prove_kyverno(policy, config, what, use, allowed)[1])
    broken("before #247 (no rule) every namespace escapes", "escapes the policy", lambda r: r.clear())
    broken("an exclusion widened to foundation-*", "escapes the policy", lambda r: res(r, "exclude")["namespaces"].append("foundation-*"))
    broken("UPDATE no longer matched", "UPDATE", lambda r: res(r, "match").update(operations=["CREATE"]))
    broken("CertificateRequest no longer matched", "CertificateRequest", lambda r: res(r, "match")["kinds"].pop())
    broken("a precondition on another issuer", "escapes the policy", lambda r: r[0]["preconditions"]["all"][0].update(value="openbao"))
    broken("a legitimate namespace dropped", "allowed to do it", lambda r: res(r, "exclude")["namespaces"].pop())
    broken("a resource filter that hides a tenant", "tenant-a", conf=lambda c: c.update(resourceFilters=c["resourceFilters"] + " [Certificate,tenant-a,*]"))
    broken("a filter that is gone makes the known list stale", "no longer escape",
           conf=lambda c: c.update(resourceFilters=c["resourceFilters"].replace("[*/*,kube-public,*]", "")))


def test_openbao_mutants():
    def broken(desc, role, claim, old, new, want):
        src = (pr.BASE / f"foundation/vault/scripts/policies/{role}.hcl").read_text()
        check(f"{role}: the mutation applies ({desc})", old in src)
        claims = [c for c in pr.CLAIMS if claim in c[0] and role in c[1]]
        bad = [b for c in claims for b in pr.prove_openbao(role, pr.parse_hcl(src.replace(old, new)), c)[1]]
        check(f"{role}: {desc}", any(want in b for b in bad), bad)

    # The first version of #54 (4405794): exact paths, and the same handler serves the path with a trailing slash.
    broken("the CSR rules without their trailing * (a defect of #54, found in review)", "openaether-admin", "intermediate CSR",
           "intermediate-csr*", "intermediate-csr", "intermediate-csr/")
    broken("one CSR endpoint forgotten", "openaether-admin", "intermediate CSR", 'path "secret/destroy/pki/intermediate-csr*"  { capabilities = ["deny"] }', "", "secret/destroy/")
    broken("may write a policy", "openaether-admin", "in sys/", '"sys/policies/acl/*"     { capabilities = ["read"', '"sys/policies/acl/*"     { capabilities = ["update"', "sys/policies/acl/")
    broken("may write a PKI role", "openaether-admin", "in the PKI", '"pki/roles/*"                 { capabilities = ["read"]', '"pki/roles/*" { capabilities = ["read", "create"]', "pki/roles/")
    broken("may overwrite a value", "secret-seeder", "overwrite", '"secret/data/audit/sink"                             { capabilities = ["create"]',
           '"secret/data/audit/sink" { capabilities = ["create", "update"]', "secret/data/audit/sink")
    for role in ("openaether-reader", "external-secrets-read"):
        broken("may read Zitadel's break-glass token", role, "break-glass token", 'path "secret/data/zitadel/iam-admin-pat*" { capabilities = ["deny"] }', "", "iam-admin-pat")
    broken("may write beside its one token", "zitadel-pat-escrow", "reaches nothing", '"secret/data/zitadel/iam-admin-pat" ', '"secret/data/zitadel/*" ', "secret/data/zitadel/")
    broken("an engine-wide deny removed under a wide grant", "openaether-bootstrap", "even bootstrap", 'path "sys/audit*"               { capabilities = ["deny"] }',
           'path "sys/*" { capabilities = ["update"] }', "sys/")


def test_refusals():
    def refused(desc, f):
        try:
            f()
            check(f"refused, not guessed: {desc}", False, "accepted")
        except pr.Unsupported:
            check(f"refused, not guessed: {desc}", True)

    file, *_ = pr.kyverno_rules()[0]

    def policy(change):
        p = pr.load(file)[0]
        change(p["spec"]["rules"][0])
        return lambda: pr.policy_fires(pr.Request(), p)

    refused("an operator it does not know", policy(lambda r: r["preconditions"]["all"][0].update(operator="AnyIn")))
    refused("an expression it does not know", policy(lambda r: r["preconditions"]["all"][0].update(key="{{ to_upper(request.object.metadata.name) }}")))
    refused("a match by subject", policy(lambda r: r["match"]["any"][0].update(subjects=[])))
    refused("a pattern instead of deny", policy(lambda r: r["validate"].update(pattern={})))
    refused("a + segment", lambda: pr.parse_hcl('path "secret/+/x" { capabilities = ["read"] }'))
    refused("allowed_parameters", lambda: pr.parse_hcl('path "a" { capabilities = ["read"] allowed_parameters = {} }'))


# --- the model against the real engines -------------------------------------------------------------------------------

def concrete(expr, *pairs):
    v = z3.simplify(z3.substitute(expr, *[(var, z3.StringVal(s)) for var, s in pairs]))
    assert z3.is_true(v) or z3.is_false(v), v
    return z3.is_true(v)


def test_kyverno_cli(binary):
    """The CLI evaluates the policy alone (operation CREATE, no webhook, no resourceFilters): compared with policy_fires."""
    for file, *_ in pr.kyverno_rules():
        policy = pr.load(file)[0]
        cert = "cert-manager" in file
        apis = {"Certificate": "cert-manager.io/v1", "CertificateRequest": "cert-manager.io/v1", "Issuer": "cert-manager.io/v1"} if cert else {
            "ExternalSecret": "external-secrets.io/v1", "PushSecret": "external-secrets.io/v1alpha1", "SecretStore": "external-secrets.io/v1"}
        excluded = [n for r in policy["spec"]["rules"] for e in r.get("exclude", {}).get("any", []) for n in e["resources"]["namespaces"]]
        spaces = [*excluded, "tenant-a", "kube-system", excluded[0] + "-x", excluded[0][:-1]]
        issuers = itertools.product(["openbao-ca", "cnpg-ca", "openbao-ca2", "openbao"], ["ClusterIssuer", "Issuer", "clusterissuer", ""]) if cert else [("", "")]
        docs = []
        for kind, ns, (issuer, ikind) in itertools.product(apis, spaces, list(issuers)):
            ref = {k: v for k, v in (("name", issuer), ("kind", ikind)) if v}
            docs.append({"apiVersion": apis[kind], "kind": kind, "metadata": {"name": f"r{len(docs)}", "namespace": ns}, "spec": {"issuerRef": ref} if ref else {}})
        with tempfile.TemporaryDirectory() as d:
            Path(d, "r.yaml").write_text(yaml.safe_dump_all(docs))
            out = subprocess.run([binary, "apply", str(pr.BASE / file), "--resource", f"{d}/r.yaml", "--policy-report", "--output-format", "json"],
                                 capture_output=True, text=True, timeout=120)
        report = json.loads(out.stdout[out.stdout.index("{"):])
        real = {(r["resources"][0]["kind"], r["resources"][0]["name"]) for r in report["results"] if r["result"] == "fail"}
        req = pr.Request()
        fires = pr.policy_fires(req, policy)
        wrong = []
        for o in docs:
            ref = o["spec"].get("issuerRef", {})
            says = concrete(fires, (req.op, "CREATE"), (req.kind, o["kind"]), (req.ns, o["metadata"]["namespace"]), (req.name, o["metadata"]["name"]),
                            (req.fields["spec.issuerRef.name"], ref.get("name", "")), (req.fields["spec.issuerRef.kind"], ref.get("kind", "")))
            if says != ((o["kind"], o["metadata"]["name"]) in real):
                wrong.append((o, says))
        check(f"Kyverno CLI agrees on {len(docs)} objects, {len(real)} of them reported ({policy['metadata']['name']})", not wrong and 0 < len(real) < len(docs), wrong[:3])


class Bao:
    def __init__(self, port):
        self.url = f"http://127.0.0.1:{port}/v1/"

    def __call__(self, method, path, token="root", data=None):
        r = urllib.request.Request(self.url + path, method=method, headers={"X-Vault-Token": token}, data=None if data is None else json.dumps(data).encode())
        try:
            with urllib.request.urlopen(r, timeout=10) as x:
                code, raw = x.status, x.read()
        except urllib.error.HTTPError as e:
            code, raw = e.code, e.read()
        return code, json.loads(raw) if raw.strip().startswith(b"{") else {}


def test_openbao():
    image = next(line.split()[-1] for line in (pr.BASE / "foundation/vault/statefulset.yaml").read_text().splitlines() if "image: docker.io/openbao/" in line)
    cid = subprocess.run(["docker", "run", "-d", "--rm", "-p", "127.0.0.1::8200", "-e", "BAO_DEV_ROOT_TOKEN_ID=root", image, "server", "-dev",
                          "-dev-listen-address=0.0.0.0:8200"], capture_output=True, text=True, check=True).stdout.strip()
    try:
        port = subprocess.run(["docker", "port", cid, "8200"], capture_output=True, text=True, check=True).stdout.split(":")[-1].strip()
        bao = Bao(port)
        for _ in range(60):
            try:
                if bao("GET", "sys/health")[0] == 200:
                    break
            except OSError:
                pass
            time.sleep(0.5)
        compare_openbao(bao, image)
    finally:
        subprocess.run(["docker", "rm", "-f", cid], capture_output=True)


def model_answers(role, paths, kv_paths):
    """What the model says for one identity: the capabilities of each path, and whether GET and DELETE pass on the KV paths."""
    rules = pr.merge(pr.parse_hcl(pr.DEFAULT_HCL), pr.policy_rules(role))
    var = z3.String("p")
    same = {}  # capabilities granted by the same rules have the same answer: evaluate it once
    for c in pr.CAPS:
        same.setdefault(frozenset(r for r, caps in rules.items() if c in caps), set()).add(c)
    # sys/capabilities resolves a path the way LIST does, for every capability: ask the model the same question
    lookup = [(z3.InRe(var, pr.can({r: ({"list"} if r in granting else set()) for r in rules}, "list")), caps)
              for granting, caps in same.items() if granting]
    capabilities = {p: set().union(*(caps for q, caps in lookup if concrete(q, (var, p)))) or {"deny"} for p in paths}
    requests = {}
    for cap, method in (("read", "GET"), ("delete", "DELETE")):
        q = z3.InRe(var, pr.can(rules, cap))
        requests.update({(method, p): concrete(q, (var, p)) for p in kv_paths})
    return capabilities, requests


def compare_openbao(bao, image):
    bao("POST", "sys/mounts/pki", data={"type": "pki"})
    bao("POST", "sys/auth/kubernetes", data={"type": "kubernetes"})
    # the identity/ rules are out of the model (see DEFAULT_HCL)
    live = re.sub(r'path "identity/[^"]*"\s*\{[^}]*\}', "", bao("GET", "sys/policies/acl/default")[1]["data"]["policy"])
    default = pr.parse_hcl(pr.DEFAULT_HCL)
    check(f"the default policy of {image} is the one in the model", pr.parse_hcl(live) == default, live)
    # paths around every rule of every policy: the rule itself, one character more or less, a slash more, a child
    paths = {"unknown/path"}
    for rules in [*map(pr.policy_rules, pr.ROLES), default]:
        for rule in rules:
            b = rule.rstrip("*")
            paths |= {b, b + "x", b + "/", b + "x/", b + "x/y", b[:-1]}
    paths = sorted(p for p in paths if p and "//" not in p)
    # The other operations resolve the path as it is: real requests, on the KV engine only (no endpoint there asks for sudo).
    kv_paths = [p for p in paths if p.startswith("secret/") and p.count("/") >= 2]
    with multiprocessing.get_context("fork").Pool() as pool:
        answers = dict(zip(pr.ROLES, pool.starmap(model_answers, [(r, paths, kv_paths) for r in pr.ROLES])))
    n, wrong, http, wrong_http = 0, [], 0, []
    for role, (capabilities, requests) in answers.items():
        code, _ = bao("PUT", f"sys/policies/acl/{role}", data={"policy": (pr.BASE / f"foundation/vault/scripts/policies/{role}.hcl").read_text()})
        assert code == 204, (role, code)
        token = bao("POST", "auth/token/create", data={"policies": [role], "no_parent": True})[1]["auth"]["client_token"]
        real = bao("POST", "sys/capabilities", data={"token": token, "paths": paths})[1]["data"]
        n += len(paths)
        wrong += [(role, p, says, real[p]) for p, says in capabilities.items() if says != set(real[p])]
        for (method, p), says in requests.items():
            code, _ = bao(method, p, token)
            http += 1
            if (code != 403) != says:
                wrong_http.append((role, method, p, code))
    check(f"sys/capabilities agrees on {n} (identity, path) pairs", not wrong, wrong[:5])
    check(f"{http} real requests are let through or refused as the model says", not wrong_http, wrong_http[:8])


ap = argparse.ArgumentParser()
ap.add_argument("--kyverno")
ap.add_argument("--openbao", action="store_true")
args = ap.parse_args()
if args.kyverno:
    test_kyverno_cli(args.kyverno)
if args.openbao:
    test_openbao()
if not (args.kyverno or args.openbao):
    test_kyverno_mutants()
    test_openbao_mutants()
    test_refusals()
print(f"{FAILED} failed")
sys.exit(1 if FAILED else 0)
