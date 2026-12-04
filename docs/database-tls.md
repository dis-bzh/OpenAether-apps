# Database TLS: verify-full against the cnpg-ca (apps #78)

**Status: step 2 is a DRAFT, merged only after a lab.** Step 1 (trust-manager, the `cnpg-ca` CA, the `cnpg-ca-bundle` ConfigMap) is on main and consumed by nothing. Nothing below ran on a cluster.

## What step 2 changes

- `apps/base/cnpg/server-certs.yaml`: one `Certificate` per CNPG cluster (`zitadel-db`, `grafana-db`) from `ClusterIssuer/cnpg-ca`, 90 days, renewed 30 days early, with every short and long service name in the SANs (Grafana dials `grafana-db-rw.foundation-databases`). The Secret carries `cnpg.io/reload` so CNPG reloads PostgreSQL on renewal.
- The two `Cluster`s name that Secret as `serverTLSSecret` and `serverCASecret`.
- Zitadel (`Mode: verify-full`, `RootCert`) and Grafana (`ssl_mode: verify-full`, `ca_cert_path`) mount `cnpg-ca-bundle` from their own namespace. Their Kustomizations now `dependsOn: cnpg-ca`, which `cnpg` needs too (issuer first).
- `restrict-cnpg-ca-issuer` (Kyverno, Audit) reports a Certificate outside `foundation-databases` that asks for `cnpg-ca`; `check-openbao-ca-consumers.py` keeps the excluded namespace equal to the real consumer.
- Forgejo stays on `require`: its database client's CA option was not checked.

## What a lab must show (none of it measured)

1. Both clusters come up with the leaf from `cnpg-ca` (no instance restart loop while the Secret is created), and `openssl s_client` from a client pod verifies it for each name used.
2. Zitadel (Deployment, init and setup Jobs) and Grafana connect with `verify-full`; a client given a wrong CA is refused.
3. Leaf renewal: `cmctl renew`, instances reload, clients keep working. CA renewal: the CA key is never re-keyed (`rotationPolicy: Never`), so a renewal keeps the same key; check that the Bundle updates and that Zitadel, which reads the CA once at startup, is restarted.
4. Upgrade from a cluster that runs on CNPG's own certificates: the switch of `serverTLSSecret` restarts the instances; measure the write gap.

## Rollback

Set the two clients back to `require` (Zitadel: drop `RootCert`), then remove the `certificates` block of each `Cluster`. CNPG goes back to its own self-signed CA.
