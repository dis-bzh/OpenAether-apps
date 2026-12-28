# Kubelet serving certificates: signed by the cluster, approved under limits

Off by default. By default a Talos kubelet serves a self-signed certificate, so metrics-server and the kubelet scrapes do
not verify it. Three switches change that, **in this order** on a running cluster:

1. **The approver**: add `components: [../components/kubelet-csr-approver]` to the cluster's overlay. Alone it does nothing.
2. **The kubelets** (OpenAether-infra): `node_firewall.node_cidrs` (the node subnets; `node_firewall_mode` can stay `off`)
   and `node_baseline = { kubelet_server_tls = true }`, applied by `task cluster-up`. **Before it**, publish the two limits by
   hand, as below: `cluster-up` changes the kubelets first and writes `cluster-identity` only at its end.
3. **The clients**: once every node has its certificate, `../components/kubelet-verified-tls`.

```bash
# before step 2, on a running cluster: the values OpenTofu will render (<cluster_name>-<environment>, and node_cidrs)
kubectl -n flux-system patch configmap cluster-identity --type merge \
  -p '{"data":{"NODE_NAME_PREFIX":"demo-dev","NODE_CIDRS":"10.0.0.0/22"}}'
kubectl -n flux-system annotate --overwrite kustomization platform-kubelet-csr-approver reconcile.fluxcd.io/requestedAt="$(date +%s)"
```

**Turn step 2 off before a disaster-recovery rebuild**, and on again after it: the chain needs `kubectl exec` before the approver
runs (`dr-restore-plan` refuses otherwise).

⚠️ With `serverTLSBootstrap` a kubelet whose request is not approved has **no certificate at all**, not a self-signed one:
`kubectl logs`, `exec` and the scrapes of that node fail with `remote error: tls: internal error` (observed). On a fresh
install with the switch on, that is the state of every node until Flux has applied the approver.

```bash
kubectl get csr --sort-by=.metadata.creationTimestamp | grep kubelet-serving        # Approved,Issued, one per node
kubectl get csr <name> -o jsonpath='{.status.conditions[0].message}'                # why one was denied
```

If the approver stops, `KubeletServingCertificateNotApproved` says so (`docs/runbooks.md`). A denied kubelet files a new request by itself, so a wrong limit is repaired by fixing the limit. Roll back in the reverse order.

## What is approved

`apps/base/platform/kubelet-csr-approver` (postfinance/kubelet-csr-approver). The request must come from `system:node:<name>`
with that same subject, carry at most one DNS name that starts with `<name>` and matches `<cluster>-(cp|worker)-<n>`, only
addresses inside `NODE_CIDRS`, and at most one year. Everything else is denied. Its RBAC covers the signer
`kubernetes.io/kubelet-serving` alone: it cannot approve a client certificate, so it cannot create an operator or a node.
Without `NODE_NAME_PREFIX` and `NODE_CIDRS` in `cluster-identity` it denies every request.

**What it does not prevent.** Pods cannot resolve Talos node names, so the name-to-address check is off: a compromised node
can obtain a certificate carrying the address of **another node of the same subnet**, and `cp-1` one for the name `cp-10`.
Verified TLS then protects against a machine that is not a node, not against a node impersonating its neighbour.

## Rung

Local Kubernetes 1.37 (kind, 1 control plane + 1 worker, 2026-12-27), not Talos and without Cilium: the image and the RBAC
of the brick, `scripts/dev/probe-kubelet-csr-approver.sh` 8/8 (one valid request approved, seven wrong ones refused), both
kubelets served a certificate that verifies against the cluster CA, and `kubectl logs` failed before the approval and
worked after. Static: `scripts/dev/test-kubelet-csr-approver.py`.

Real cloud (Scaleway, Talos, Cilium, 3 control planes + 3 workers, 2026-12-27, n = 1): the order above on a running cluster, 6
certificates of 6 verified, 0 to 2 failed `kubectl logs` per node at one read a second; `kubelet-verified-tls` with every target up;
a forced renewal approved with nobody there. With the approver at 0 the node stayed Ready but `logs`, `exec` and `top` failed on it,
and it healed 20 s after the approver was back. **Not run:** another provider, a renewal at the real end of a certificate.
