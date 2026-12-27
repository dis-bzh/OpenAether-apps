#!/usr/bin/env python3
"""prove-access-rules.py — the access rules of this repository, proved for EVERY request by an SMT solver (Z3).

The tests try chosen requests; this asks Z3 for ANY request that breaks a rule. "proved" means there is none in the model.
The files are translated as they are; a construct the translator does not know is an error, never a guess.
What is proved, what is assumed and how the model was compared with the real engines: docs/access-proofs.md.

Usage: python3 scripts/prove-access-rules.py      Dependencies: z3-solver, PyYAML.
"""
import json
import re
import sys
from pathlib import Path

import yaml
import z3

REPO = Path(__file__).resolve().parents[1]
BASE = REPO / "apps/base"
ANY = z3.Star(z3.AllChar(z3.ReSort(z3.StringSort())))
NOTHING = z3.Empty(z3.ReSort(z3.StringSort()))


class Unsupported(Exception):
    """The translator met something it does not model: fail, do not guess."""


def need(cond, what):
    if not cond:
        raise Unsupported(what)


def any_of(items):
    return z3.Or([z3.BoolVal(False), *items])


def one_of(var, values):
    return any_of(var == z3.StringVal(v) for v in values)


def wild(var, pattern):
    """Kyverno's wildcard: `*` is any string, `?` one character."""
    if not re.search(r"[*?]", pattern):
        return var == z3.StringVal(pattern)
    parts = [ANY if c == "*" else z3.AllChar(z3.ReSort(z3.StringSort())) if c == "?" else z3.Re(c) for c in pattern]
    return z3.InRe(var, z3.Concat(*parts) if len(parts) > 1 else parts[0])


def solve(*constraints):
    """The model of a counterexample, or None when it is proved that none exists. A timeout is a failure."""
    s = z3.Solver()
    s.set("timeout", 60000)
    s.add(*constraints)
    r = s.check()
    need(r != z3.unknown, f"the solver gave up: {s.reason_unknown()}")
    return s.model() if r == z3.sat else None


def text(model, var):
    return model.eval(var, model_completion=True).as_string()


# --- Kyverno ---------------------------------------------------------------------------------------------------------

class Request:
    """One admission request. A missing field is the empty string (the policies read `field || ''`)."""

    def __init__(self):
        self.op, self.kind, self.ns, self.name = z3.Strings("op kind ns name")
        self.fields = {"metadata.name": self.name,
                       "spec.issuerRef.name": z3.String("issuer"), "spec.issuerRef.kind": z3.String("issuer_kind")}


def keys(d, allowed, where):
    need(set(d) <= set(allowed), f"{where}: unknown keys {sorted(set(d) - set(allowed))}")


def selected(req, block, where):
    keys(block, ["any"], where)
    out = []
    for item in block["any"]:
        keys(item, ["resources"], where)
        res = item["resources"]
        keys(res, ["kinds", "operations", "namespaces"], where)
        cond = []
        if "kinds" in res:
            kinds = [k.split("/")[-1] for k in res["kinds"]]
            need(all(re.fullmatch(r"(([a-z0-9.-]+/)?v\w+/)?[A-Z]\w+", k) for k in res["kinds"]), f"{where}: kinds {res['kinds']}")
            cond.append(one_of(req.kind, kinds))
        if "operations" in res:
            cond.append(one_of(req.op, res["operations"]))
        if "namespaces" in res:
            cond.append(any_of(wild(req.ns, n) for n in res["namespaces"]))
        out.append(z3.And(cond))
    return any_of(out)


def condition(req, c, where):
    keys(c, ["key", "operator", "value"], where)
    m = re.fullmatch(r"\{\{ request\.object\.([\w.]+)( \|\| '')? \}\}", str(c["key"]))
    need(m and m[1] in req.fields, f"{where}: key {c['key']}")
    # a value that starts with a digit may be compared as a duration or a quantity, one with * or ? as a pattern
    need(re.fullmatch(r"[A-Za-z][\w.-]*", str(c["value"])), f"{where}: value {c['value']}")
    need(c["operator"] in ("Equals", "NotEquals"), f"{where}: operator {c['operator']}")
    eq = req.fields[m[1]] == z3.StringVal(c["value"])
    return eq if c["operator"] == "Equals" else z3.Not(eq)


def policy_fires(req, policy):
    """The ClusterPolicy alone: does one of its rules fail for this request?"""
    out = []
    for rule in policy["spec"]["rules"]:
        where = f"{policy['metadata']['name']}/{rule['name']}"
        keys(rule, ["name", "match", "exclude", "preconditions", "validate"], where)
        keys(rule["validate"], ["message", "deny"], where)
        need(rule["validate"]["deny"] == {}, f"{where}: only an unconditional deny is modelled")
        cond = [selected(req, rule["match"], where)]
        if "exclude" in rule:
            cond.append(z3.Not(selected(req, rule["exclude"], where)))
        if "preconditions" in rule:
            keys(rule["preconditions"], ["all"], where)
            cond += [condition(req, c, where) for c in rule["preconditions"]["all"]]
        out.append(z3.And(cond))
    return any_of(out)


def never_seen(req, config):
    """What Kyverno drops before any policy: the webhook's namespaceSelector and `resourceFilters` (its ConfigMap)."""
    keys(config, ["enableDefaultRegistryMutation", "defaultRegistry", "generateSuccessEvents", "excludeGroups", "resourceFilters",
                  "updateRequestThreshold", "webhooks", "webhookAnnotations"], "ConfigMap kyverno")
    hooks = json.loads(config["webhooks"])
    keys(hooks, ["namespaceSelector"], "webhooks")
    need(not hooks["namespaceSelector"].get("matchLabels"), "webhooks: matchLabels")
    out = []
    for e in hooks["namespaceSelector"]["matchExpressions"]:
        need((e["key"], e["operator"]) == ("kubernetes.io/metadata.name", "NotIn"), f"webhooks: {e}")
        out.append(one_of(req.ns, e["values"]))
    for entry in config["resourceFilters"].split():
        m = re.fullmatch(r"\[([\w*]+)(?:/([\w*?]+))?,([^,/]+),([^,/]+)\]", entry)
        need(m, f"resourceFilters: {entry}")
        if m[2] in (None, "*"):  # the requests modelled have no subresource: `Kind/?*` and `Pod/binding` never match them
            out.append(z3.And(wild(req.kind, m[1]), wild(req.ns, m[3]), wild(req.name, m[4])))
    return any_of(out)


def load(path):
    return [d for d in yaml.safe_load_all((BASE / path).read_text()) if d]


def kyverno_config():
    dump = next((BASE / "kyverno").glob("kyverno-*.yaml")).read_text()
    # the dump is 90,000 lines: parse only the one document
    docs = [d for d in dump.split("\n---\n") if "\nkind: ConfigMap\n" in "\n" + d and "resourceFilters:" in d]
    need(len(docs) == 1, f"{len(docs)} Kyverno ConfigMaps with resourceFilters")
    return yaml.safe_load(docs[0])["data"]


def store_namespaces():
    conds = load("external-secrets/stores/clustersecretstore.yaml")[0]["spec"]["conditions"]
    need(all(set(c) == {"namespaces"} for c in conds), "ClusterSecretStore conditions")
    return {n for c in conds for n in c["namespaces"]}


# Kyverno never looks at these, whatever a policy says and even in Enforce (upstream defaults; seen on a real Kyverno). The proof
# checks this list is EXACT: a fifth one fails, and so does one that is no longer blind.
BLIND = {"kube-system", "kube-public", "kube-node-lease", "kyverno"}
DNS_LABEL = z3.Concat(z3.Range("a", "z"), z3.Star(z3.Union(z3.Range("a", "z"), z3.Range("0", "9"), z3.Re("-"))),
                      z3.Union(z3.Range("a", "z"), z3.Range("0", "9")))


def uses_issuer(name):
    return lambda r: z3.And(one_of(r.kind, ["Certificate", "CertificateRequest"]), r.fields["spec.issuerRef.kind"] == "ClusterIssuer",
                            r.fields["spec.issuerRef.name"] == name)


def kyverno_rules():
    """(policy file, what it guards, the guarded use, the namespaces allowed to do it)"""
    return [
        ("kyverno-policies-cert-manager/restrict-openbao-ca-issuer.yaml", "a certificate from ClusterIssuer/openbao-ca",
         uses_issuer("openbao-ca"), {"foundation-vault", "services-gateway"}),
        ("kyverno-policies-cert-manager/restrict-cnpg-ca-issuer.yaml", "a certificate from ClusterIssuer/cnpg-ca",
         uses_issuer("cnpg-ca"), {"foundation-databases"}),
        ("kyverno-policies-eso/restrict-external-secrets-namespaces.yaml", "an ExternalSecret, PushSecret or SecretStore",
         lambda r: one_of(r.kind, ["ExternalSecret", "PushSecret", "SecretStore"]), store_namespaces()),
    ]


def prove_kyverno(policy, config, what, use, allowed):
    """Returns (proved lines, broken lines)."""
    req = Request()
    caught = z3.And(policy_fires(req, policy), z3.Not(never_seen(req, config)))
    domain = [one_of(req.op, ["CREATE", "UPDATE"]), z3.InRe(req.ns, DNS_LABEL), z3.InRe(req.name, DNS_LABEL), use(req)]
    verb = {"Audit": "reported (Audit: NOT refused)", "Enforce": "refused"}[policy["spec"]["validationFailureAction"]]
    good, bad = [], []
    m = solve(*domain, z3.Not(one_of(req.ns, sorted(allowed | BLIND))), z3.Not(caught))
    seen = [n for n in sorted(BLIND) if solve(*domain, req.ns == z3.StringVal(n), z3.Not(caught)) is None]
    if m is not None:
        bad.append(f"{what} escapes the policy, e.g. {text(m, req.op)} {text(m, req.kind)} in namespace {text(m, req.ns)}")
    if seen:
        bad.append(f"{what}: {seen} no longer escape: remove them from BLIND and from docs/access-proofs.md")
    if m is None and not seen:
        good.append(f"{what}, outside {sorted(allowed)}, is always {verb}, except in {sorted(BLIND)}")
    m = solve(*domain, one_of(req.ns, sorted(allowed)), caught)
    if m is None:
        good.append(f"{what} is never {verb.split()[0]} in {sorted(allowed)}")
    else:
        bad.append(f"{what} is {verb.split()[0]} in {text(m, req.ns)}, which is allowed to do it")
    return good, bad


# --- OpenBao ---------------------------------------------------------------------------------------------------------

CAPS = ("create", "read", "update", "patch", "delete", "list", "scan", "sudo")
WRITE = ("create", "update", "patch", "delete")
# What the `default` policy of OpenBao 2.7.1 adds to every token (the roles do not opt out). Its identity/ paths are templated or have
# a `+` segment: identity/ is left out of the model, and no policy here may name it.
DEFAULT_HCL = """
path "auth/token/lookup-self" { capabilities = ["read"] }
path "auth/token/renew-self" { capabilities = ["update"] }
path "auth/token/revoke-self" { capabilities = ["update"] }
path "sys/capabilities-self" { capabilities = ["update"] }
path "sys/internal/ui/resultant-acl" { capabilities = ["read"] }
path "sys/leases/renew" { capabilities = ["update"] }
path "sys/leases/lookup" { capabilities = ["update"] }
path "cubbyhole/*" { capabilities = ["create", "read", "update", "delete", "list"] }
path "sys/wrapping/wrap" { capabilities = ["update"] }
path "sys/wrapping/lookup" { capabilities = ["update"] }
path "sys/wrapping/unwrap" { capabilities = ["update"] }
path "sys/tools/hash" { capabilities = ["update"] }
path "sys/tools/hash/*" { capabilities = ["update"] }
"""


def parse_hcl(source, where="policy"):
    """{path pattern: set of capabilities}. Accepts only `path "p" { capabilities = [...] }`."""
    body = re.sub(r"(?m)^\s*#.*$", "", source)
    rule = re.compile(r'\s*path\s+"([^"]+)"\s*\{\s*capabilities\s*=\s*\[([^\]]*)\]\s*\}')
    rules, pos = {}, 0
    while body[pos:].strip():
        m = rule.match(body, pos)
        need(m, f"{where}: cannot read {body[pos:].strip()[:60]!r}")
        path, caps = m[1], set(json.loads(f"[{m[2]}]"))
        need(path not in rules, f"{where}: {path} is written twice")
        need("+" not in path and "{{" not in path and "*" not in path[:-1], f"{where}: {path}: + segments and templates are not modelled")
        need(not path.startswith("identity/"), f"{where}: {path}: identity/ is not modelled")
        need(caps <= {*CAPS, "deny"}, f"{where}: {path}: {caps}")
        rules[path], pos = caps, m.end()
    return rules


def merge(*policies):
    """One token, several policies: same path = union of the capabilities, unless one denies."""
    out = {}
    for p in policies:
        for path, caps in p.items():
            both = out.get(path, set()) | caps
            out[path] = {"deny"} if "deny" in both else both
    return out


def lang(rule):
    return z3.Concat(z3.Re(rule[:-1]), ANY) if rule.endswith("*") else z3.Re(rule)


def union(languages):
    languages = list(languages)
    return z3.Union(*languages) if len(languages) > 1 else languages[0] if languages else NOTHING


def minus(language, removed):
    return z3.Intersect(language, z3.Complement(removed))


def can(rules, cap):
    """The language (a regular one, so the solver decides it) of the paths on which a token may do `cap`. OpenBao's order: the exact
    rule, else the longest prefix rule; deny is a rule like any other. LIST and SCAN first try the path without its last slash."""
    def wins(rule):  # the paths this rule decides: those it matches and no more specific one does
        better = [r for r in rules if r != rule and rule.endswith("*") and r.startswith(rule[:-1])
                  and (not r.endswith("*") or len(r) > len(rule))]
        return minus(lang(rule), union(map(lang, better))) if better else lang(rule)

    granting = [r for r, caps in rules.items() if cap in caps]
    granted = union(map(wins, granting))
    if cap not in ("list", "scan") or not granting:
        return granted
    slash, exact = z3.Re("/"), [r for r in rules if not r.endswith("*")]
    ends = z3.Concat(ANY, slash)
    rest = minus(ends, union(map(lang, exact)))  # paths with a last slash and no exact rule of their own
    return z3.Union(minus(granted, rest), z3.Intersect(rest, z3.Concat(granted, slash)),
                    z3.Intersect(rest, minus(granted, z3.Concat(union(map(lang, rules)), slash))))


def rx(pattern):
    """A small regex: literals, `(a|b)`, `.*`, and `?` after a character."""
    def parse(i, depth):
        alts, seq = [], [z3.Re("")]
        while i < len(pattern) and pattern[i] != ")":
            c = pattern[i]
            if c == "|":
                alts.append(seq)
                seq = [z3.Re("")]
            elif c == "(":
                sub, i = parse(i + 1, depth + 1)
                seq.append(sub)
            elif pattern.startswith(".*", i):
                seq.append(ANY)
                i += 1
            elif c == "?":
                seq[-1] = z3.Option(seq[-1])
            else:
                seq.append(z3.Re(c))
            i += 1
        alts = [z3.Concat(*s) if len(s) > 1 else s[0] for s in [*alts, seq]]
        return (z3.Union(*alts) if len(alts) > 1 else alts[0]), i
    return parse(0, 0)[0]


ROLES = ("backup-snapshot", "cert-manager-pki", "external-secrets-read", "openaether-admin", "openaether-breakglass",
         "openaether-reader", "secret-seeder", "zitadel-pat-escrow", "openaether-bootstrap")
NOT_BOOTSTRAP = ROLES[:-1]  # the bootstrap identity is root-equivalent by design (its own file says so)
SELF = "sys/(capabilities-self|wrapping/.*|tools/hash(/.*)?|leases/(renew|lookup))"
CSR = "secret/(data|metadata|delete|undelete|destroy)/pki/intermediate-csr/?"
PAT = "secret/(data|metadata)/zitadel/iam-admin-pat"

# (rule, identities, capabilities, forbidden paths, except). "No path of `forbidden`, other than `except`, gives a capability."
CLAIMS = [
    ("only bootstrap has sudo", NOT_BOOTSTRAP, ("sudo",), ".*", None),
    ("cannot write a policy, a mount, an auth method, the audit or the seal", [r for r in NOT_BOOTSTRAP if r not in ("openaether-admin", "openaether-breakglass")],
     WRITE, "sys/.*", SELF),
    ("in sys/, writes nothing but leases", ["openaether-admin"], WRITE, "sys/.*", f"({SELF}|sys/leases/.*)"),
    ("in sys/, writes nothing but the root-token generation", ["openaether-breakglass"], WRITE, "sys/.*",
     f"({SELF}|sys/generate-root-token/(attempt|update))"),
    ("cannot create a token or change an auth role", NOT_BOOTSTRAP, WRITE, "auth/.*", "auth/token/(renew|revoke)-self"),
    ("cannot write to the PKI at all", ["backup-snapshot", "external-secrets-read", "openaether-breakglass", "openaether-reader", "secret-seeder", "zitadel-pat-escrow"],
     WRITE, "pki/.*", None),
    ("in the PKI, writes nothing but the intermediate import, issue, revoke and tidy", ["openaether-admin"], WRITE, "pki/.*",
     "pki/(intermediate/(generate/.*|set-signed)|(issue|sign)/openaether|revoke|tidy)"),
    ("in the PKI, writes nothing but a signature request", ["cert-manager-pki"], WRITE, "pki/.*", "pki/sign/.*"),
    ("cannot change, delete or destroy the stored intermediate CSR", ["openaether-admin"], WRITE, CSR, None),
    ("cannot write a secret", ["backup-snapshot", "cert-manager-pki", "external-secrets-read", "openaether-breakglass", "openaether-reader"],
     WRITE, "secret/.*", None),
    ("cannot read or list a secret", ["backup-snapshot", "cert-manager-pki", "openaether-breakglass"], ("read", "list", "scan"), "secret/.*", None),
    ("cannot read, overwrite or delete a secret value", ["secret-seeder"], ("read", "update", "patch", "delete", "list", "scan"), "secret/data/.*", None),
    ("creates secrets only under backup/, observability/ and audit/", ["secret-seeder"], WRITE, "secret/.*",
     "secret/data/(backup|observability|audit)/.*"),
    ("cannot read Zitadel's break-glass token", [r for r in NOT_BOOTSTRAP if r not in ("openaether-admin", "zitadel-pat-escrow")], ("read",), "secret/data/zitadel/iam-admin-pat/?", None),
    ("in secret/, reaches nothing but Zitadel's break-glass token", ["zitadel-pat-escrow"], CAPS, "secret/.*", PAT),
    ("cannot delete that token", ["zitadel-pat-escrow"], ("delete",), "secret/.*", None),
    ("even bootstrap cannot seal, rekey, rotate, generate a root token, read raw storage, touch the audit or create a token", ["openaether-bootstrap"], CAPS,
     "(sys/(seal|step-down|rekey/.*|rekey-recovery-key/.*|rotate(/.*)?|generate-root.*|raw/.*|storage/raft/.*|audit.*)|auth/token/create.*)", None),
]


def policy_rules(name, directory=BASE / "foundation/vault/scripts/policies"):
    return parse_hcl((directory / f"{name}.hcl").read_text(), name)


def prove_openbao(role, rules, claim):
    text_, _, caps, forbidden, exception = claim
    path = z3.String("path")
    target = minus(rx(forbidden), rx(exception)) if exception else rx(forbidden)
    merged = merge(parse_hcl(DEFAULT_HCL), rules)
    for cap in caps:
        m = solve(z3.InRe(path, z3.Intersect(target, can(merged, cap))))
        if m is not None:
            return [], [f"{role}: {text_}: BROKEN, it may `{cap}` {text(m, path)!r}"]
    return [f"{role}: {text_}"], []


# --- run --------------------------------------------------------------------------------------------------------------

def run():
    good, bad = [], []
    config = kyverno_config()
    for file, what, use, allowed in kyverno_rules():
        g, b = prove_kyverno(load(file)[0], config, what, use, allowed)
        good, bad = good + g, bad + b
    on_disk = {p.stem for p in (BASE / "foundation/vault/scripts/policies").glob("*.hcl")}
    if on_disk != set(ROLES):
        bad.append(f"OpenBao policies without a claim, or gone: {sorted(on_disk ^ set(ROLES))}")
    for claim in CLAIMS:
        for role in claim[1]:
            g, b = prove_openbao(role, policy_rules(role), claim)
            good, bad = good + g, bad + b
    return good, bad


def main():
    try:
        good, bad = run()
    except Unsupported as e:
        sys.exit(f"NOT PROVED, the model does not cover this: {e}")
    for line in good:
        print(f"  proved  {line}")
    for line in bad:
        print(f"  BROKEN  {line}")
    print(f"{len(good)} proved, {len(bad)} broken")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
