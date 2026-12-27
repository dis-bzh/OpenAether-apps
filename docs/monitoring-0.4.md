# Monitoring in 0.4.0, milestone M1: what it adds, what it does not, what a lab must see

Rung of everything below: **mocked/static** (vmalert unit tests on synthetic series, render and policy checks, a real Alloy in
a container for the WAL probe). Nothing here has fired on a cluster. Not a compliance claim. Owner decisions used: 99.9 % customer
availability, and one heartbeat service plus one chat receiver as the only out-of-cluster dependencies.

## What M1 adds

| Area | What | Where |
|---|---|---|
| Runbooks | a `runbook_url` on every alert, one heading per alert; a test fails otherwise | `docs/runbooks.md`, `test-vmrules.sh` |
| Delivery | rules on the alerting chain itself (always on, nothing external); an opt-in scheduled delivery test with its "not acknowledged" alert | `vmrule-alerting.yaml`, component `alert-delivery-probe`, `docs/alert-delivery.md` |
| Heartbeat | Watchdog to the external dead-man's-switch (already wired); it now also stops on purpose when the chat leg is proven broken | `vmalert.yaml` |
| RED | gateway error-budget burn (fast, slow), p99, replicas, blind guard; scrape of the gateway Envoy | `vmrule-gateway.yaml`, `vmscapes.yaml` |
| USE | OOM kills, CPU throttling, node I/O and memory pressure (PSI), disk busy and latency, network errors, Pending pods, PDB allowing no disruption, CPU and memory requests near capacity | `vmrule-resources.yaml` |
| Storage | Longhorn volume degraded or faulted, node not ready, disk filling, backup in error, blind guard; scrape of the managers | `vmrule-storage.yaml`, `vmscapes.yaml` |
| Databases | CNPG replica lag, replica not streaming, PostgreSQL not answering, WAL files piling | `vmrule-database.yaml` |
| Backups | alerts on the last SUCCESS (the old ones watch the last schedule); the verification alerts on the series the M2 verifier exports | `vmrule-backup-signals.yaml` |
| Logs | Loki compactor not applying retention (#127, signal only) | `vmrule-retention.yaml` |
| Blind rules | every metric an alert reads is catalogued with its scrape and its status; UNVERIFIED ones must be listed here | `test-alert-metrics.py`, `alert-metrics.yaml` |

## What it deliberately does not do

- **No new always-on external dependency.** The default install still alerts inside the cluster (Alertmanager, vmalert,
  Grafana). The delivery test needs a real chat webhook and heartbeat URL (the existing seed keys) and is an opt-in component,
  off in every profile: with the seed placeholders it would only raise `AlertDeliveryFailing` for ever.
- **A different chat or heartbeat host is an input, not an edit of the policy** (FQDN rules cannot read a Secret). By default only
  `hooks.slack.com` and `hc-ping.com` are allowed; another host is `ALERT_CHAT_HOST` or `ALERT_HEARTBEAT_HOST` of `cluster-identity`
  (`docs/alert-delivery.md`). The infrastructure repository does not write the keys from the tfvars yet.
- **Alloy WAL (#119) is not enabled.** `scripts/dev/probe-alloy-wal.sh` ran the shipped `loki.write` block with a `wal` block in
  the real Alloy of the pinned chart (v1.20.1): after a hard restart the unsent lines were NOT replayed, and with retries
  exhausted they were dropped ("no retries left, dropping data"), with and without the WAL. Enabling it would cost disk and an
  eviction risk for no gain. Re-run the probe on every Alloy bump; enable when both scenarios say YES.
- **No external blackbox probe** of the customer path (the RED rules read the gateway's own metrics, so they cannot see a dead
  gateway or a broken load balancer; only the heartbeat covers a dead cluster).
- **A second log sink is opt-in, not default** (infra #318): the component `audit-log-sink` ships the apiserver audit log outside the cluster
  (`docs/audit-sink.md`); a default install has neither the sink nor its alerts. **No Loki ruler** (audit-log alerts stay in Explore): not an M1 item.
- **Verifier series not yet read on a cluster.** The M2 verifier exports `oa_backup_verify_ok{dataset}`,
  `oa_backup_verify_last_success_timestamp_seconds{dataset}` and `oa_backup_verify_store_ok{dataset,store}`; they are
  catalogued as `existing` because the code ships here, but only a lab proves them (criterion 12).
- **#127 is not closed:** the alert says the sweep runs, not that chunks disappear (a lab with a short retention proves that).
- **Etcd, certificates, Flux, Cilium, OpenBao rules** were already there; M1 only adds their runbooks.
- Thresholds are starting values to tune during the first week of a soak.

## UNVERIFIED: series and paths no cluster has shown (after lab 20)

M4 (loss of capacity, `vmrule-loss.yaml`) added series no cluster had shown. Lab 21 (Scaleway, 2026-10-21) read them: `kube_node_role` (3 control-plane nodes, kube-state-metrics), `kube_node_labels` with the `label_topology_kubernetes_io_zone` label (fr-par-1/2/3; no alert reads it any more: `FailureDomainLost` moved to the kubelet scrape because kube-state-metrics is one pod and was blind when it sat on the lost node), and `alertmanager_cluster_members` (2 on both pods: the gossip on 9094 works through the network policy).

Before M4, none was left among the catalogued metrics. Lab 19 read 41 of them; lab 20 (Scaleway + OVH replica store, 2026-10-20) read the last ones:
`longhorn_backup_state` (one series per backup, value 3 for a completed one, with a backup target and the opt-in restore-test component),
`kube_pod_init_container_status_running` (1 while a Pod's init container runs, back to 0 when it ends; `PodPendingTooLong` stayed
silent for an 18-minute Pending Pod with a running init container and fired at 16 min 45 s for a Pod that was really unschedulable), and
`oa_restore_test_ok`, `oa_restore_test_last_success_timestamp_seconds`, `oa_restore_test_last_run_timestamp_seconds` and
`oa_restore_test_recovery_seconds` (published by the restore-test Jobs, scraped through the verifier's exporter: the value reaches
VictoriaMetrics about 1 to 2 minutes after the Job ends).

Lab 28E (Scaleway, 3 control planes + 6 workers, 2026-11-01) read `barman_cloud_cloudnative_pg_io_last_available_backup_timestamp` and `barman_cloud_cloudnative_pg_io_last_failed_backup_timestamp` (the Barman Cloud plugin's own series, 9 each for 3 Clusters x 3 pods, same `cnpg` scrape and `cnpg_io_cluster` label; catalogued existing). They are what `CnpgBackupFailed` and `CnpgBackupStale` read together with the CNPG collector's `cnpg_collector_last_*_backup_timestamp`: for a plugin backup (all of them) the collector reports `last_available` = 0, so the two alerts, which read the collector alone, were wrong on that cluster. `CnpgBackupFailed` stayed true for good after ONE failed backup (`zitadel-db`, `NoSuchBucket` at 01:59Z, the next backup completed at 03:10Z: 1 series, 1793498646 > 0) and `CnpgBackupStale` could never arm (the metric is 0). Measured on the live store with the plugin series: the failed-versus-available comparison 0 series (correct, a later backup succeeded; the collector's version returned 1), the stale rule's `> 0` guard 3 series (`grafana-db`, `lab27-ha`, `zitadel-db`). The behaviour is pinned on synthetic series in `scripts/dev/vmrules-unittest.yaml` (5 cases that fail on the collector alone); the shipped rules are NOT re-read on a cluster.

Lab 22 added `process_start_time_seconds` of the Flux controllers (the standard Go process collector; `FluxReconciliationStalled` ignores a controller younger than its window with it). It was missing from the catalogue, so `test-alert-metrics.py` failed; it is catalogued UNVERIFIED: read it with `task check-alerts`.

Added after lab 22 and still UNVERIFIED: `cnpg_pg_replication_streaming_replicas` (the number of rows of `pg_stat_replication`, a column of the CNPG default `pg_replication` query; read by `CnpgSyncReplicaMissing`; only the primary reports more than 0). Read it on the primary and on a replica in the next lab, and with a replica scaled down: it must reach 0 on the primary.

Added with `OpenBaoStandbyWithoutActive` (apps #187) and UNVERIFIED: `vault_ha_rpc_client_echo_count` and `vault_ha_rpc_client_echo_errors`
(the standby-to-active heartbeat, `ha.rpc.client.echo`, every 5 s). Read once on a two-node raft of OpenBao 2.7.1 in Docker: the
standby served the count, and with the active node paused both rose by one per echo. Only a standby reports them, so the single-node
`test-openbao-bootstrap.sh` exempts them: read them with `task check-alerts` on a 3-replica OpenBao.

Added with `KyvernoSecurityContextDenied` (apps #82) and UNVERIFIED: `kube_namespace_labels` with the label
`label_kyverno_openaether_io_enforce_require_security_context` (kube-state-metrics `metricLabelsAllowlist`, the label name as its
sanitizer should write it). Read it on a namespace that carries the Enforce label, and deny one Pod there: the alert must fire.

Added with `CnpgContinuousArchivingFalse` (infra #430) and UNVERIFIED: `kube_cnpg_cluster_info{exported_namespace,name,continuous_archiving}`
(kube-state-metrics `customResourceState` on `clusters.postgresql.cnpg.io`). The config was compiled with the kube-state-metrics 2.20.0
library on sample Clusters (False, True, no condition), not run by a real kube-state-metrics. Read it on a cluster with CNPG: one series
per Cluster, `continuous_archiving="True"` on a healthy one, the other kube-state-metrics series still there, and no `failed to create metrics factory` in its log.

Added with `KubeletServingCertificateNotApproved` (apps #93) and UNVERIFIED: `kube_certificatesigningrequest_condition{certificatesigningrequest,signer_name,condition}`
(kube-state-metrics; read in its 2.20.0 source: one series per condition, 0 while the request waits).

Added with the audit sink (infra #318) and UNVERIFIED, read only with the opt-in component `audit-log-sink` on: `oa_audit_sink_ok{sink}`,
`oa_audit_sink_last_check_timestamp_seconds{sink}`, `oa_audit_sink_nodes{sink}` and `oa_audit_sink_last_object_age_seconds{sink,node}` (exported by
`audit-sink-check`, scraped on 9101; the age is computed at each scrape from the LastModified of the newest snapshot object). Read them with
`task check-alerts` in the sink lab (`docs/audit-sink.md`, "Lab pass criteria"); the rules also use `kube_node_info` and the DaemonSet series
already catalogued.

Lab 19 (Scaleway, Longhorn 1.12.1, Talos 1.14.2) had read the others: the scrapes `istio-gateway` (15090) and `longhorn-manager` (9500) are up,
the PSI series exist on all six nodes (Talos exposes them), `istio_requests_total` carries `response_code` and `reporter` (`source` only, on the
gateway), the `alertmanager_notification_requests_*` counters count per integration and per attempt. Two shapes differed from the assumption and
were corrected: `longhorn_volume_robustness` is one-hot (a series per `state`, not 1/2/3), and the verifier's exporter could not be scraped until
vmagent's egress allowed 9101.

## What a short lab must observe (pass criteria)

Run on one cloud, throwaway objects in their own namespace, never on a node that carries etcd. Record time to each event.

1. **Series.** `task check-alerts` lists no metric without series except `kube_job_failed`, `kubelet_volume_stats_*`; with the M2 verifier
   deployed, `oa_backup_verify_*` has series too (criterion 12). Each UNVERIFIED metric above found: flip it to `existing` in `alert-metrics.yaml`; not found: fix or drop the rule.
2. **Scrapes.** `up == 1` for every gateway pod (`istio-gateway`) and every Longhorn manager; the PSI series exist on all nodes (else record that Talos lacks PSI).
3. **Runbooks.** After merge, the `runbook_url` of three fired alerts opens the right heading.
4. **Alerting chain.** Scale the Alertmanager to 0 (`spec.replicaCount: 0` of the `VMAlertmanager` is ignored by the operator, it stays at 1: set `spec.paused: true`, then `kubectl scale statefulset vmalertmanager-<name> --replicas=0`; lab 19): `AlertmanagerAbsent` firing in vmalert after about 10 min and the heartbeat service flags the missed pings within its grace; restore, both clear.
5. **Heartbeat.** The service shows a ping at least every 5 min for an hour (route `repeat_interval` 3m + `group_interval` 1m, expected gap about 4 min; the first lab measured 360 s with 5m + 1m).
6. **Delivery test** (component on, real endpoints). A throwaway VMRule with `probe="delivery"` firing now reaches the chat in under 2 min as one "[PROBE]" message with no "resolved"; `alertmanager_notification_requests_total{integration="slack"}` rises, `..._failed_total` does not. At the first real window (06:00 or 18:00 UTC) the same, unprovoked.
7. **Delivery broken on purpose.** Replace the webhook secret by an invalid URL: `AlertDeliveryFailing` fires within one window, `AlertDeliveryNotAcknowledged` within the window plus 20 min, the Watchdog stops, and the heartbeat service pages by its own channel. Restore: all four clear and pings resume. Record each time.
8. **Gateway RED.** One request produces `istio_requests_total` with `response_code`; a route to a missing backend produces 503s and the burn ratio query returns the expected value; with a throwaway copy of the rule using 5 min and 1 min windows, it fires within 5 min and clears after the fault.
9. **USE.** A pod over its memory limit: `ContainerOOMKilled`. A pod burning its CPU limit: throttle ratio above 0.5 (rule `for` shortened in a throwaway copy). A pod requesting more than any node has: `PodPendingTooLong` at 15 min. An I/O load (fio) on a scratch volume of a non-etcd worker: `node_pressure_io_stalled_seconds_total` and `node_disk_io_time_seconds_total` rise; `NodeIoPressure` or `NodeDiskBusy` pending, with the thresholds noted for tuning.
10. **Longhorn.** A scratch volume with a replica deleted shows `longhorn_volume_robustness{state="degraded"}` 1 then `{state="healthy"}` 1 after the rebuild (the metric trails the Longhorn object by up to 3 minutes); disk usage and node status series match the Longhorn objects.
11. **CNPG.** Replica lag series exists and is near 0; stopping the replication of one replica (pod kill) makes `CnpgReplicaNotStreaming` or `CnpgInstanceDown` pending in a throwaway copy with short `for`.
12. **Backups.** `time() - kube_cronjob_status_last_successful_time` is a few hours for each backup CronJob; no `BackupNotSucceededRecently`; with the M2 verifier deployed, `oa_backup_verify_ok` is 1 and `oa_backup_verify_last_success_timestamp_seconds` is recent for every dataset, `oa_backup_verify_store_ok` is 1 per store, and `BackupVerificationStale` and `BackupVerificationFailed` are inactive (then break a copy in a throwaway: `BackupVerificationFailed` fires). Without the verifier the series are absent and the alerts inactive.
13. **Loki retention (#127).** With a throwaway overlay (retention 3 h, delete delay 10 min): the compactor metric exists and advances, the object count of the logs bucket falls after the delay with the dedicated key pair's documented rights, a query for the expired window returns nothing, `LokiRetentionNotSwept` stays inactive.
14. **Alloy WAL.** `scripts/dev/probe-alloy-wal.sh` on the Alloy version in use: both YES before any enabling.
15. **Soak (7 days).** Only Watchdog and the expected probe alerts, no alert flapping more than twice a day; `AlertDeliveryNotAcknowledged` never fired by itself.
