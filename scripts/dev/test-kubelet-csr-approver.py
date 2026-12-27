#!/usr/bin/env python3
"""The kubelet-serving CSR approver (apps #93), static: what it may approve, that an unset cluster identity approves nothing,
and that the component is off by default. What it really approves on a cluster: probe-kubelet-csr-approver.sh.

Usage: python3 -I scripts/dev/test-kubelet-csr-approver.py   (needs kubectl and PyYAML)
"""
import ipaddress
import re
import subprocess
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
BRICK = "apps/base/platform/kubelet-csr-approver"
failures = 0


def check(name, ok, detail=""):
    global failures
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f": {detail}"))
    failures += 0 if ok else 1


def build(path):
    out = subprocess.run(["kubectl", "kustomize", str(REPO / path)], capture_output=True, text=True, check=True).stdout
    return [d for d in yaml.safe_load_all(out) if d]


def substitute(text, values):
    """Flux's ${VAR:=default}."""
    return re.sub(r"\$\{(\w+):=([^}]*)\}", lambda m: values.get(m[1], m[2]), text)


docs = build(BRICK)
rules = [r for d in docs if d["kind"] == "ClusterRole" for r in d["rules"]]
approve = [r for r in rules if "approve" in r["verbs"]]
check("the only signer it may approve for is kubelet-serving",
      [r.get("resourceNames") for r in approve] == [["kubernetes.io/kubelet-serving"]], approve)
check("no wildcard, no sign verb, no secrets",
      not any("*" in r["verbs"] + r["resources"] or "sign" in r["verbs"] or "secrets" in r["resources"] for r in rules), rules)

dep = next(d for d in docs if d["kind"] == "Deployment")
env = {e["name"]: e["value"] for e in dep["spec"]["template"]["spec"]["containers"][0]["env"]}
raw = env["PROVIDER_REGEX"] + env["PROVIDER_IP_PREFIXES"]
check("the substituted values hold no dollar sign but the two variables", raw.count("$") == 2, raw)
check("both limits are set for the controller (its own defaults accept everything)",
      env["PROVIDER_REGEX"] and env["PROVIDER_IP_PREFIXES"])
check("no option that relaxes the name check", not {"BYPASS_HOSTNAME_CHECK", "ALLOWED_DNS_NAMES", "SKIP_DENY_STEP"} & set(env), env)


def limits(values):
    rx = re.compile(substitute(env["PROVIDER_REGEX"], values).replace(r"\z", r"\Z"))
    nets = [ipaddress.ip_network(n) for n in substitute(env["PROVIDER_IP_PREFIXES"], values).split(",")]
    return rx, nets


rx, nets = limits({"NODE_NAME_PREFIX": "demo-dev", "NODE_CIDRS": "10.0.0.0/24,10.0.1.0/24"})
check("this cluster's nodes match", all(rx.search(n) for n in ("demo-dev-cp-0", "demo-dev-worker-12")))
check("nothing else does", not any(rx.search(n) for n in (
    "demo-dev-cp-0.example.com", "other-demo-dev-cp-0", "demo-dev-bastion", "demo-prod-cp-0", "demo-dev-cp-0\n", "kubernetes.default.svc")))
check("two node subnets parse", [str(n) for n in nets] == ["10.0.0.0/24", "10.0.1.0/24"], nets)
rx, nets = limits({})
check("without a cluster identity no node name and no address passes",
      not rx.search("demo-dev-cp-0") and all(n.num_addresses == 1 for n in nets), nets)

comp = list(
    yaml.safe_load_all((REPO / "apps/flux/components/kubelet-csr-approver/kubelet-csr-approver.yaml").read_text()))
ks = comp[0]
check("the component applies the brick, with cluster-identity required",
      ks["spec"]["path"] == f"./{BRICK}" and ks["spec"]["postBuild"]["substituteFrom"] == [{"kind": "ConfigMap", "name": "cluster-identity"}], ks["spec"])
for role in ("workload", "management", "management-forge"):
    names = {d["metadata"]["name"] for d in build(f"apps/flux/{role}") if d["kind"] == "Kustomization"}
    check(f"off by default in the {role} profile", ks["metadata"]["name"] not in names)

sys.exit(1 if failures else 0)
