# platform/rbac: named operator identities

Two `ClusterRoleBinding`s for human operators, bound to **groups** (ANSSI PA022 R38, R40):

| Group | Role | Use |
|---|---|---|
| `oa:admins` | `cluster-admin` | explicit, short-lived administration |
| `oa:readers` | `view` | routine inspection (no Secrets, no RBAC objects) |

The bindings grant nothing until a credential carries one of these groups. That credential is a client
certificate issued through the CertificateSigning API (`CN=<operator>`, `O=oa:readers` or `O=oa:admins`, a few hours
`expirationSeconds`); the tool that requests it lives in `OpenAether-infra`, which is also where the break-glass
`system:masters` kubeconfig stays documented. OIDC groups are a later step (an issuer outside the cluster is a prerequisite).

What this does **not** do: a client certificate cannot be revoked, and a group binding cannot single out one holder, so the
control is the short lifetime. Removing a binding cuts every certificate of that group at once. Group names must never start
with `system:`.

## What is decided, and what holds

Decision (maintainer, 2026-10-21, issue #87): **short-lived client certificates are the identity mechanism.** How to issue, renew
and cut one: `docs/admin-access.md` of OpenAether-infra.

- **The shared `system:masters` file is needed for the first admin only.** An `oa:admins` holder renews from their own kubeconfig and
  issues the others; a reader cannot. The API server refuses a request for `system:masters`, even from an admin.
- **There is no individual revocation.** A certificate is valid until it expires (8 h by default, 24 h at most).
- **Deleting a binding cuts a whole group, at once**, for every holder. Flux puts the binding back at its next reconcile: suspend
  `platform-rbac` first, and until the last certificate of the person has expired. A cut admin may have issued other credentials
  meanwhile: read the audit log.
- **Not covered:** MFA and single sign-on. They need an identity provider the API server can reach, which Zitadel inside the
  cluster cannot be at bootstrap (circular).

Rung: `task identity-drill` (OpenAether-infra) on a local Kubernetes 1.37 (kind, 2026-12-27); not on a cloud cluster.

Plan for 1.0.0 (retargeted from 0.4.0): an **optional, user-supplied external OIDC issuer** (the operator brings their own, outside the cluster):
the API server then trusts it (groups with a prefix, so an OIDC group can never be `system:*`), and an OIDC session replaces the certificate for
people who have one. The certificate flow stays as the default for those who do not, and as the fallback when the issuer is down. Not built:
nothing in this repository configures an OIDC issuer for the API server today.

Rollback: delete the `platform-rbac` Kustomization (pruned with its two bindings); no other component references them.
