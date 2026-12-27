# Access rules proved by a solver

`scripts/prove-access-rules.py` asks the Z3 solver for **any** request that breaks an access rule. The other tests try chosen
requests; here "proved" means that no such request exists **in the model**. It runs in CI and prints one line per rule.

## What is proved

- **Namespace guards (Kyverno).** For the `openbao-ca` and `cnpg-ca` ClusterIssuers and for External Secrets objects: every CREATE or
  UPDATE outside the allowed namespaces is caught, except in the four namespaces below, and nothing is caught inside the allowed ones.
  The solver finds the escaping namespaces by itself, then proves there is no other.
- **OpenBao identities.** For the eight policies: what each identity can never do on any path (the list is `CLAIMS` in the script),
  the `default` policy that OpenBao adds to every token included.

## What it does not say

- **"Caught" is not "refused".** The three guards are in Audit: a certificate asked from the wrong namespace is issued and reported.
- **Kyverno never sees `kube-system`, `kube-public`, `kube-node-lease` and `kyverno`**, even in Enforce: its own ConfigMap filters
  them out (upstream defaults). Read on a real Kyverno 1.19.1 (below). `BLIND` in the script lists them; the proof fails if the list
  stops being exact.
- **The guards go by the issuer's name.** Another ClusterIssuer, or an Issuer in `cert-manager`, that points at the Secret `openbao-ca`
  signs with the same key and is not caught. Only who may create those objects (Kubernetes RBAC) prevents it, and RBAC is not modelled.
- Assumed: Kyverno is up (`failurePolicy: Ignore` lets everything through when it is down), the requester is not in `system:nodes`
  (`excludeGroups`), cert-manager's alpha support of Kubernetes CertificateSigningRequests stays off (its default).
- For OpenBao: `bootstrap` can rewrite every policy, so its denies stop a mistake, not an attacker. The paths under `identity/` are not
  modelled. Who may log in as an identity is a Kubernetes auth role, not covered either.

## Why the model can be trusted, and how far

- A construct the translator does not know stops the script; it never guesses.
- `test-prove-access-rules.py` breaks the files on purpose, past defects included (no guard before #247; the CSR rules of #54 that a
  trailing slash went around), and each proof must fail.
- `--kyverno` compares the policy model with the Kyverno CLI on every combination of the values that matter; `--openbao` compares the
  path model with a real OpenBao on about 5,000 questions placed around every rule. Both run in CI. Agreement on those points is
  evidence, not a proof, that the model is right everywhere.
- The webhook and its filters are outside the CLI. They were read once, by hand (2026-12-27): API server of k3s 1.37.1, Kyverno 1.19.1
  with this repository's configuration, `restrict-openbao-ca-issuer` switched to Enforce, 16 server-side dry runs, all as the model
  says. Not run: cert-manager issuing the certificate, and the External Secrets guard on that API server.

## Changing a rule

A new OpenBao policy file, or a guard on another object, needs its line in `ROLES` and `CLAIMS`, or in `kyverno_rules()`. An unknown
policy file fails the script.
