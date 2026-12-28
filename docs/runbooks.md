# Runbooks

Every alert of `apps/base/observability*/` carries a `runbook_url` annotation that points at its heading below (or at
a README that already holds the procedure). `scripts/dev/test-vmrules.sh` fails when an alert has none, when the file
does not exist or when the anchor has no heading. Each entry is three lines: what to **check** first, what to **do**.
Commands assume `kubectl` access as an operator. Rung of this page: written, not drilled (see `docs/detection.md`).

## Backups

### BackupJobFailed

- Check: `kubectl -n <ns> logs job/<job>`; the restic check is part of the run, so a failed integrity check lands here too.
- Do: Fix the cause named in the log (repository password, bucket, S3 key), then `kubectl -n <ns> create job --from=cronjob/<cronjob> manual-$(date +%s)`.

### BackupCronJobStale

- Check: `kubectl -n <ns> get cronjob <cronjob> -o wide` (last schedule), then controller-manager health.
- Do: Find why the CronJob no longer fires (suspended, controller-manager down, schedule removed); trigger one run by hand once fixed.

### BackupCronJobSuspended

- Check: `kubectl -n <ns> get cronjob <cronjob> -o jsonpath='{.spec.suspend}'`.
- Do: Unsuspend it, or remove the suspension from git: Flux reverts a hand edit.

### RestoreTestStale

- Check: `kubectl -n <ns> get cronjob,job | grep restore-test`.
- Do: Run the restore test once by hand from its CronJob; if it fails, treat the last backup as unproven.

### RestoreTestFailed

- Check: `kubectl -n foundation-databases logs job/<newest cnpg-*-restore-test job> -c restore`; the line `FAIL <cluster>/<store>/<mode>` says which check failed (canary chain, copy too old, empty tables, not healthy in time). `kubectl get cluster -n backup-restore-test` shows a scratch Cluster still there.
- Reads (#169): a Cluster with no completed `Backup` for more than 30 hours fails with `no completed base backup although the Cluster is N h old`: `kubectl get scheduledbackup,backup -n foundation-databases` (suspended? failing? see `CnpgBackupFailed`), then take one (`kubectl cnpg backup`). A younger Cluster is not a failure, see `RestoreTestNeverReported`. Only the replica store fails with `no target backup found` while a Backup is completed: `cnpg-store-replicate` (every 15 minutes) has not copied it yet; wait, or `kubectl -n foundation-databases create job --from=cronjob/cnpg-store-replicate manual-$(date +%s)`.
- Reads (dump load): a fresh install has no restic repository to load until the first `cnpg-dump` (02:47 UTC) has run, and that is a SKIP, not a failure: `kubectl -n foundation-databases logs job/<newest cnpg-dump-load-restore-test job> -c load` says `SKIP <cluster>/<store>/dump: ... does not exist yet`. A store that passed before and has no repository now fails (`FAIL ...` in the log of the `publish` container: the pushed dumps are gone, the path moved, or the results published before could not be read): check the bucket and `cnpg-dump`, take a dump (`kubectl -n foundation-databases create job --from=cronjob/cnpg-dump manual-$(date +%s)`), run the test again (`--from=cronjob/cnpg-dump-load-restore-test`). What is skipped, what is not, and the limit of a skip that lasts: `apps/base/backup/README.md`.
- Do: One store failing and the other passing means that store's copy is damaged or lagging: for the replica, look at `BackupCopyJobFailed` and `kubectl -n foundation-databases logs job/<cnpg-store-replicate job>`. Both failing means the archive itself: look at `CnpgWalArchiveFailing`, take a base backup now (`kubectl cnpg backup`), then run the test again with `kubectl -n foundation-databases create job --from=cronjob/cnpg-recovery-restore-test manual-$(date +%s)`. Until it passes, the dataset is NOT proven restorable: keep the restic dump (`cnpg-dump`) as the recovery path.

### RestoreTestNoRecentPass

- Check: `kubectl -n foundation-databases get cronjob,job | grep restore-test`, then the last Job's log and `kube_cronjob_status_last_successful_time`.
- Do: Find why no Job completes (suspended, a Job killed at its deadline, the scratch namespace out of quota: `kubectl describe quota -n backup-restore-test`), fix it, run one by hand as above. If it fails, treat the last backup as unproven.
- Reads (#190, since 0.4.4): a CNPG test Job that ends with `ERROR: not publishing: the results published before cannot be read` ran its tests, none failed, and published NOTHING, because the read of the ConfigMap `oa-restore-test-metrics` failed (an API error). It exits 1 on purpose: publishing would have dropped the last success of every dataset it skipped. The ConfigMap keeps the previous results, so a read that keeps failing shows here after 3 days (weekly `pitr` after 10). A run in which a dataset FAILED publishes anyway, as before 0.4.4, because no other alert covers the Job (`BackupJobFailed` ignores the restore tests): `RestoreTestFailed` is raised, at the price of the last success of the datasets that run skipped or did not reach. The dump-load test always publishes in that case: a store that fails in such a run is published without its old last success (`RestoreTestFailed` still raises it), and a skip it cannot tell from a lost dump is shown as a FAIL. Mocked with a kubectl double only.

### RestoreTestNeverReported

- Check: the alert's `kind` label says which test. `cnpg`: `kubectl -n foundation-databases get cronjob cnpg-recovery-restore-test`; `dump`: `cnpg-dump-load-restore-test` (its log says `SKIP <cluster>/<store>/dump: the <store> restic repository does not exist yet` while `cnpg-dump` has pushed nothing: `kubectl -n foundation-databases get cronjob cnpg-dump`, its last Job). Then the Jobs it created, `kubectl -n foundation-databases get externalsecret` (S3 keys not seeded stops the backup CronJobs too), and the exporter: `kubectl -n foundation-databases get deploy backup-verify-exporter`.
- Do: Seed the missing keys or fix the failing step in the Job log; the series appear after the first complete run.
- Reads (#169): a Cluster younger than 30 hours none of whose `Backup` objects is completed is skipped on purpose: the log says `SKIP <cluster>/<store>/<mode>: no completed base backup yet`, the Job succeeds and the dataset reports nothing until a base backup of it completes (the immediate Backup of its ScheduledBackup, or one by hand: `kubectl cnpg backup`). The same SKIP forever means no `Backup` ever completes: the Cluster turns into `RestoreTestFailed` at 30 hours of age, and this alert fires 3 days after the CronJob was created if nothing of kind `cnpg` ever reported. The dump-load test (`kind="dump"`, since 0.4.4) is watched the same way against its own CronJob: a skip that lasts used to be seen only by `BackupNotSucceededRecently`, about 37 hours later. One store that reports hides the other store's silence (the alert is per kind, not per store); a store that passed and then lost its repository is a FAIL, not a skip.

### RestoreRecoverySlow

- Check: `oa_restore_test_recovery_seconds` per store and dataset in Grafana, and the node load during 04:20 UTC.
- Do: Compare with the lab figures (54 s to 72 s). A slow replica store means a slow provider endpoint; a slow primary one means a large archive: shorten the base-backup interval or add a base backup. Record the figure: it is the data part of the recovery time.

### RestoreScratchLeftover

- Check: `kubectl get cluster,pod,pvc -n backup-restore-test`.
- Do: Delete the Cluster (`kubectl delete cluster -n backup-restore-test <name>`); if it hangs, remove its finalizers. Check that no restore-test Job is still running. The next daily run also removes a leftover older than an hour.

### CnpgCanaryNotWriting

- Check: `kubectl -n foundation-databases get cronjob cnpg-canary` and the log of its last Job (`canary write to ... failed` names the database).
- Do: Fix the cause (database down, credentials Secret, NetworkPolicy). Without fresh canary rows a stale restored copy looks as new as the live database: the restore tests can no longer tell them apart.

### LonghornRestoreTestNeverReported

- Check: `kubectl -n foundation-storage get cronjob longhorn-restore-test`, its last Job's log (`SKIP longhorn: ...` says why), `kubectl get backuptarget default -n longhorn-system -o jsonpath='{.spec.backupTargetURL}'`, `kubectl -n longhorn-system get backupvolumes.longhorn.io`.
- Do: Set BACKUP_TARGET_URL (cluster-identity) so that Longhorn backs up, wait for the 03:37 UTC recurring job, run the test once by hand (`kubectl -n foundation-storage create job --from=cronjob/longhorn-restore-test manual-$(date +%s)`); or remove the component.

### LonghornCanaryNotWriting

- Check: `kubectl -n foundation-storage get pvc oa-canary` and the log of the last `longhorn-canary` Job.
- Do: Fix the volume (attach, Longhorn health) or the Job; the restore test fails while the writer is stopped.

### BackupCronJobMissing

- Check: `kubectl get cronjob -A | grep -E 'openbao-snapshot|cnpg-dump'`.
- Do: Flux deleted or never created it: check the `backup-*` Kustomizations (`flux get ks`).

### CnpgWalArchiveFailing

- Check: `kubectl -n <ns> logs <cluster>-1 -c postgres | grep -i archive`; the S3 secret and bucket.
- Do: Restore the archive credentials or bucket; a stuck WAL fills the primary disk, so act within hours.
- Reads: muted by an Alertmanager inhibit rule while `CnpgWalNeverArchived` fires for the same Cluster (`equal: [cnpg_io_cluster]`, `vmalert.yaml`): one fault, one page. Mocked (`scripts/dev/test-alert-delivery.py` reads the configuration), then read once on a cluster (lab 35, n=1): the configuration was loaded and a SYNTHETIC pair showed the second alert inhibited while the alert of another Cluster stayed active; the real WAL fault was not run against it. This alert has no namespace label (`sum by (cnpg_io_cluster)`), so two Clusters of the same name in two namespaces would share the mute. It pages by itself for a Cluster for which the first alert is not firing (one that archived before and whose archiver counters were not reset), and when the first alert has resolved.

### CnpgWalNeverArchived

- Check: the Cluster has never archived a WAL segment and fails now. `kubectl get clusters.postgresql.cnpg.io -A -o jsonpath='{range .items[*]}{.metadata.namespace}/{.metadata.name}{"\t"}{.status.conditions[?(@.type=="ContinuousArchiving")].status}{"\n"}{end}'` (False for this one, with the reason in the condition message); `kubectl -n <ns> logs <cluster>-1 -c postgres | grep -i archiv`; the ObjectStore of the Cluster and its credentials Secret.
- Do: The Cluster looks healthy and replicates, but its first failover can wedge for good (lab 28C, 4 of 4): fix it before its primary is moved or lost (a failover already stuck: the Release steps of the same trap). A path that holds the WAL of another database system (a Cluster re-created by hand over the same `serverName`): see `docs/traps.md`, "A cluster rebuilt on a bucket that still holds the old cluster's WAL archive does not archive". Missing or wrong S3 keys: seed them (`kubectl -n foundation-databases get externalsecret`).
- Reads: per namespace and Cluster, `increase(cnpg_pg_stat_archiver_failed_count[5m]) > 0` while the sum of `cnpg_pg_stat_archiver_archived_count` over its pods is 0, for 5 minutes (`CnpgWalArchiveFailing` fires later for the same Cluster and is muted while this one fires). **It does not fire within minutes of the Cluster's creation: expect about 10 to 15 minutes.** The rule group (`openaether-backups-verification`) is evaluated every 5 minutes and the rule has `for: 5m`: pending at the first evaluation that sees a failed archive attempt, firing at the next. Observed once, on a Cluster over the WAL of another database system (a proof lab on Scaleway, 3 CP + 6 W, NOMINAL): pending 8 min 42 s and firing 13 min 36 s after creation; `CnpgWalArchiveFailing` 23 min 40 s. The 10 to 15 is an estimate from that one observation, not a measured spread. Do not wait for the alert: read the `ContinuousArchiving` condition (command above) a few minutes after the Cluster is Ready. Fast signal: the `task cluster-verify` section "The profile CNPG Clusters: WAL archiving", red from 5 minutes of age (`OpenAether-infra/docs/upgrade.md`). It is a PROXY: it reads the archiver's counters, not the `ContinuousArchiving` condition, so a False condition with another cause is not seen here (`CnpgContinuousArchivingFalse` reads the condition). The counters restart at 0 after a crash recovery and on a promoted or re-cloned instance, so a Cluster that archived before can fire it when its archive then fails; read the Cluster's age and the condition before concluding that it "never" archived. A first install whose S3 keys are not seeded yet fires it until they are (reading, not observed). Silent for a Cluster with no archiver (the `light` profile). The rule's logic is mocked with `vmalert-tool` (evaluation every 10 minutes: `for: 5m` is not told from `for: 10m`); the delay above was observed on one provider only (Scaleway).

### CnpgContinuousArchivingFalse

- Check: the Cluster's condition and its reason: `kubectl get clusters.postgresql.cnpg.io -n <ns> <name> -o jsonpath='{.status.conditions[?(@.type=="ContinuousArchiving")]}'`; `Expected empty archive` in the instance log means the archive path holds another database's WAL.
- Do: as for `CnpgWalNeverArchived` above (an empty path or a new `serverName`, `docs/traps.md`), before the primary is moved or lost.
- Reads: `kube_cnpg_cluster_info{continuous_archiving="False"}` (kube-state-metrics `customResourceState`, list/watch on `clusters.postgresql.cnpg.io`), for 3 minutes in a 1-minute group: minutes, where the counter rules take 10 to 25. Mocked with `vmalert-tool`, the config compiled with the kube-state-metrics 2.20.0 library; not read on a cluster (`docs/monitoring-0.4.md`). Whether a healthy new Cluster reads False for a moment is not known: `for: 3m` assumes not for longer. It may notify with `CnpgWalNeverArchived` for the same Cluster (no inhibit rule between them).

### CnpgBackupFailed

- Check: `kubectl -n <ns> get backup` and the failed Backup's `.status.error`.
- Do: Fix the S3 access, then create a new `Backup` object for the cluster. The alert stays up until a later base backup completes.
- Reads (lab 28E): per Cluster, the largest of the CNPG collector's `cnpg_collector_last_failed_backup_timestamp` and the Barman Cloud plugin's `barman_cloud_cloudnative_pg_io_last_failed_backup_timestamp`, against the largest of the two `..._last_available_backup_timestamp`. For a plugin backup (all of them) the collector's `last_available` is 0, so the alert reads the plugin's series too; on the collector alone, one failed backup kept it up for good.

### CnpgBackupStale

- Check: `kubectl -n <ns> get scheduledbackup,backup`.
- Do: Check the ScheduledBackup is not suspended and the last Backup completed; run one by hand.
- Reads (lab 28E): per Cluster, the largest of `cnpg_collector_last_available_backup_timestamp` and `barman_cloud_cloudnative_pg_io_last_available_backup_timestamp`; a Cluster whose values are 0 never had a base backup and is left out until the first one. The collector's value is 0 for a plugin backup (the plugin's was 33 to 64 minutes old on three Clusters), so on the collector alone this alert could never arm.

### CnpgMetricsAbsent

- Check: `kubectl -n <ns> get pods -l cnpg.io/cluster`; the `cnpg` VMPodScrape; netpol to port 9187.
- Do: Restore the scrape; until then the CNPG backup and WAL alerts are blind.

## Cluster and nodes

### NodeUnreachable

- Check: `task cluster-node-state PROVIDER=<provider> NODE=<node>` (OpenAether-infra checkout, read-only): provider state, kubelet, Talos port, etcd membership.
- Do: Provider says running but the node is silent: `task cluster-node-recover PROVIDER=<provider> NODE=<node>` (hard reboot through the provider API, bounded wait; never destroys anything). Machine stopped, in error or gone: `task cluster-replace-node PROVIDER=<provider> NODE=<node>`. The full procedure and what not to do: "Loss of capacity" below.

### NodeScrapeDown

- Check first: `kubectl get node <node>`. **Still Ready: the node is not lost, do not replace it.** With `kubelet_server_tls` on, its kubelet may have no serving certificate: `kubectl get csr | grep kubelet-serving` shows a request Pending or Denied, and `kubectl logs` on that node says `tls: internal error`. See KubeletServingCertificateNotApproved.
- Not Ready: this is NodeUnreachable seen from the kubelet scrape, sooner and without kube-state-metrics (one pod in lab 21, which sat on the lost node; two now); both fire for one loss, this one first: `task cluster-node-state PROVIDER=<provider> NODE=<node>` (OpenAether-infra checkout, read-only).
- Do, for a node that is not Ready: same as NodeUnreachable (`cluster-node-recover` when the provider says running, `cluster-replace-node` when the machine is stopped or gone). Do not roll or upgrade meanwhile.

### KubeletServingCertificateNotApproved

- Check: `kubectl get csr | grep kubelet-serving`, then `kubectl -n kube-system get pods -l app.kubernetes.io/name=kubelet-csr-approver` and `kubectl -n flux-system get kustomization platform-kubelet-csr-approver`.
- Do: Pending: bring the approver back (resume its Kustomization, read its pods); it approves the waiting requests by itself (20 s in a lab, the kubelet not touched). Denied: read the reason, `kubectl get csr <name> -o jsonpath='{.status.conditions[0].message}'`, and correct `NODE_NAME_PREFIX` or `NODE_CIDRS` in `cluster-identity` (`docs/kubelet-serving-certificates.md`); the kubelet asks again, and a denied request stays listed for an hour. A denial you cannot explain is a node asking for a name or an address that is not its own: treat that node as suspect.
- Do not: replace or reboot the node; approve by hand a request you have not read.
- Reads: `kube_certificatesigningrequest_condition` (kube-state-metrics), for 5 minutes. Not seen firing on a cluster.

### NodeNotReady

- Check: `kubectl describe node <node>`; kubelet and containerd state; `task cluster-node-state`.
- Do: Same as NodeUnreachable; drain first if the node still answers. Do not start `task cluster-roll` while a node is NotReady: it refuses.

### NodeUnderPressure

- Check: `kubectl describe node <node>` (condition), `kubectl top node`.
- Do: Memory: find the biggest pods, raise the node size. Disk: see NodeFilesystemFillingUp. PID: find the forking pod.

### NodeFilesystemFillingUp

- Check: `kubectl debug node/<node>` is not needed: read the Grafana node dashboard; local-path volumes and logs live on /var.
- Do: Free space (old images, big local-path volumes) or enlarge the disk.

### NodeFilesystemFullIn24h

- Check: Same as NodeFilesystemFillingUp, and find what grew in the last day.
- Do: Stop the growth before the node reaches DiskPressure (pods get evicted).

### NodeClockSkew

- Check: Node exporter `node_timex_offset_seconds`; Talos time status `talosctl time`.
- Do: Check the NTP servers are reachable from the node (egress UDP 123).

### NodeClockNotSynchronised

- Check: `talosctl time -n <node>`.
- Do: Same as NodeClockSkew; informational until it persists.
- Reads (#94): `node_timex_sync_status == 0` for 1 hour, severity info. Mocked with `vmalert-tool`, then the VALUE was read on healthy Talos nodes (lab 35, n=1 on each of two clusters): `node_timex_sync_status` was 1 on 9 of 9 nodes, so the rule is kept; no skew was induced and the alert was not seen firing. The series exists on real clusters (the node-exporter timex collector is on by default, no flag turns it off). If every node fires this alert while `talosctl time` shows a synchronised clock, the value is the cause, not the clock: read `node_timex_sync_status` on each node type, and delete this rule, its two `vmrules-unittest.yaml` cases and this entry if a healthy node reads 0.

### PodCrashLooping

- Check: `kubectl -n <ns> logs <pod> --previous`; `kubectl -n <ns> describe pod <pod>`.
- Do: Fix the cause in the log (config, secret, OOM: see ContainerOOMKilled).

### PersistentVolumeFillingUp

- Check: `kubectl -n <ns> exec <pod> -- df -h`.
- Do: Grow the PVC (`spec.resources.requests.storage`, Longhorn expands online) or purge data.

### KubeStateMetricsAbsent

- Check: `kubectl -n services-observability get pods -l app.kubernetes.io/name=kube-state-metrics`.
- Do: Restore kube-state-metrics: every `kube_*` alert is blind until then.

### KubeStateMetricsDuplicated

- Check: `kubectl -n services-observability get pods -l app.kubernetes.io/name=kube-state-metrics` (two pods), then the query `count by (node) (kube_node_info)` and compare the labels of two series of one node: a label that differs (`pod`, `instance`) is the leak.
- Do: the scrape (`vmscapes.yaml`, kube-state-metrics) must drop the target label `pod` and the scraped label `instance`, and vmstorage and vmselect must run `-dedup.minScrapeInterval=30s` (`vmcluster.yaml`). Until fixed, do not trust counts of `kube_*` series.

### Watchdog

- Check: It must always fire. Its absence is detected outside the cluster by the dead-man's-switch service.
- Do: If the external service pages you: see `docs/alert-delivery.md`, section Heartbeat.

## etcd

### EtcdNoLeader

- Check: `talosctl etcd status`; control-plane connectivity (port 2380).
- Do: Restore a quorum of members; do not restart all control planes at once.

### EtcdQuorumLost

- Check: `talosctl etcd members`; how many control planes are up.
- Do: Bring members back; only if two of three are lost for good, `task dr-restore-plan` (last resort, `docs/disaster-recovery.md` of OpenAether-infra). Do not restart the survivors.

### EtcdMemberDown

- Check: `talosctl -n <node> service etcd`; `task cluster-node-state PROVIDER=<provider> NODE=<node>`.
- Do: `task cluster-node-recover` or `task cluster-replace-node` (the replace removes the stale etcd member first). Same as ControlPlaneMemberMissing.

### EtcdLeaderFlapping

- Check: `talosctl etcd status`; network latency and disk fsync (see NodeIoPressure).
- Do: Find the slow disk or network between control planes.

## Platform

### FluxReconciliationStalled

- Check: `flux get all -A | grep -v True`; `kubectl -n flux-system logs deploy/<controller>`.
- Do: Fix the manifest error or the dependency named in the message.

### FluxObjectNotReady

- Check: `flux get ks,hr -A`; `kubectl describe` the object.
- Do: Fix the cause in the status message; a Stalled HelmRelease needs `flux suspend`/`resume`.

### FluxObjectSuspended

- Check: `flux get ks,hr -A | grep -i suspended`.
- Do: Resume it, or remove the suspension from git. The `alloy-audit` HelmRelease is excluded by design.

### FluxSourceNotVerified

- Check: `kubectl -n flux-system describe gitrepository openaether`.
- Do: The commit is not signed by an allowed key: sign it, or fix the keys of the verification (`docs/signed-commits.md`).

### FluxStateMetricsAbsent

- Check: The Flux-only kube-state-metrics release and its scrape.
- Do: Restore them; Flux failure alerts are blind meanwhile (the Flux Alert to Alertmanager still works).

### CiliumPolicyImportFailed

- Check: `kubectl -n kube-system logs ds/cilium | grep -i policy`.
- Do: Fix the rejected CiliumNetworkPolicy named in the log.

### CiliumEndpointRegenerationFailing

- Check: `cilium-dbg status` in the agent pod.
- Do: Restart the agent on that node if it persists.

### CiliumAgentMissing

- Check: `kubectl -n kube-system get ds cilium`.
- Do: Fix the DaemonSet (image pull, node taint); a node without an agent has no networking.

### CiliumPolicyDeniedBurst

- Check: `hubble`-less: agent metric `cilium_drop_count_total{reason="Policy denied"}`, then the agent log.
- Do: Find the denied flow; add the missing policy rule, or ignore a known probe.

### CertificateExpiringSoon

- Check: `kubectl get certificate -A`; `kubectl describe certificate <name>`.
- Do: See why cert-manager did not renew (issuer not Ready, challenge failing).

### CertificateNotReady

- Check: `kubectl describe certificate <name>`; the CertificateRequest and Order.
- Do: Fix the issuer or the challenge.

### KyvernoPolicyViolation

- Check: `kubectl get polr -A` (see `docs/detection.md`).
- Do: Fix the offending object, or decide the policy is wrong.

### KyvernoSecurityContextDenied

- Check: `kubectl get events -n <namespace> --field-selector reason=PolicyViolation`; the namespace carries `kyverno.openaether.io/enforce-require-security-context=true`, so the object was refused, not admitted.
- Do: Give the workload a container-level `securityContext` (drop ALL, `allowPrivilegeEscalation: false`, `runAsNonRoot`, seccomp), or roll the flip back: `kubectl label ns <namespace> kyverno.openaether.io/enforce-require-security-context-` (`docs/kyverno-enforcement.md`).

### KyvernoAdmissionDown

- Check: `kubectl -n kyverno get pods`.
- Do: Restore the admission controller; an Enforce policy with a dead webhook can block deployments.

### KyvernoControllerNotReady

- Check: `kubectl -n kyverno get deploy`.
- Do: Restore the replica (resources, node).

### KyvernoMetricsAbsent

- Check: The `kyverno` VMServiceScrape.
- Do: Restore the scrape.

## Logging

### AlloyNotRunningEverywhere

- Check: `kubectl -n services-observability get ds alloy`.
- Do: Fix the nodes where it does not run (taints, resources).

### AlloyAbsent

- Check: `kubectl -n services-observability get ds alloy`; the `alloy` HelmRelease.
- Do: Restore it: no pod log is collected meanwhile.

### AlloyDroppingLogs

- Check: `kubectl -n services-observability logs ds/alloy | grep -i drop`; Loki health.
- Do: Loki unreachable longer than the buffer: restore Loki; lines already dropped are lost.

### AlloyNotShipping

- Check: Alloy log and Loki readiness.
- Do: Fix the connection to Loki (netpol, Loki replicas).

### AlloyMetricsAbsent

- Check: The `alloy` VMPodScrape.
- Do: Restore the scrape.

### LokiPushErrors

- Check: `kubectl -n services-observability logs sts/loki`; the object store.
- Do: Fix the store credentials or the disk.

### LokiReplicaNotReady

- Check: `kubectl -n services-observability get pods -l app.kubernetes.io/name=loki`.
- Do: Fix the pod (PVC, memory).

### LokiDiscardingLogs

- Check: The `reason` label: rate_limited, line_too_long, too_far_behind...
- Do: Raise the limit or fix the noisy source.

### LokiMetricsAbsent

- Check: The `loki` VMPodScrape.
- Do: Restore the scrape.

### LokiIngestionBurst

- Check: Which namespace logs more: Grafana Explore, `sum by (namespace)(rate({}[5m]))`.
- Do: Fix a log-spamming pod before retention costs grow.

### GrafanaServerErrors

- Check: `kubectl -n services-observability logs deploy/grafana`; the grafana-db.
- Do: Fix the database or the datasource.

### K8sAuditCollectorNotRunning

- Check: `kubectl -n services-observability-audit get ds alloy-audit`.
- Do: Opt-in component: restore it or remove the component.

### K8sAuditLogSilent

- Check: The audit file on the control plane and the collector log.
- Do: Restore the collector.

### K8sAuditLogNeverRead

- Check: The hostPath and capabilities of the collector (lab check needed).
- Do: See `docs/detection.md`; read the collector log.

## Security (OpenBao)

### OpenBaoReplicasMissing

- Check: `kubectl -n foundation-vault get pods -o wide`; `bao operator raft list-peers` from a pod that answers.
- Do: A pod Pending on a dead worker holds a local-path volume that does not move: `task cluster-replace-node PROVIDER=<provider> NODE=<node>`; the new member resyncs from its raft peers. A sealed pod unseals itself from the seal-key Secret: see OpenBaoWorkloadSealed.
- Do not: delete the PVC of a pod whose node is only unreachable (the data is on that node); restore a raft snapshot while two replicas are up.

### OpenBaoRaftNoFailureTolerance

- Check: `bao operator raft list-peers`.
- Do: Bring the missing replica back; one more loss means no quorum.

### OpenBaoRaftApplyLag

- Check: Disk latency of the node (see NodeIoPressure) and raft logs.
- Do: Move or fix the slow volume.

### OpenBaoMetricsDown

- Check: The OpenBao VMServiceScrape (TLS) and the metrics listener.
- Do: Restore the scrape; the seal alerts are blind meanwhile.

### OpenBaoStandbyWithoutActive

- Check: `bao status` on the pod named by the alert: a standby that follows the leader shows its address; this one answers logins with 500 (`local node not active but active cluster node not found`). `kubectl -n foundation-vault logs <pod>`.
- Do: restart the pod (`kubectl -n foundation-vault delete pod <pod>`, the PVC stays). Seen after a raft restore into a rebuilt cluster (lab 28B, INCIDENT: 25+ minutes until a person restarted it); the DR chain restarts such a pod itself (`apps/base/foundation/vault/README.md`, Disaster recovery, step 3).
- How it is seen: an unsealed standby echoes the active node every 5 s (`vault_ha_rpc_client_echo_count`); no echo, or only failed ones (`vault_ha_rpc_client_echo_errors`), for 5 minutes fires it. Mocked on synthetic series; the series names read on a two-node OpenBao in Docker, not on a cluster (`docs/monitoring-0.4.md`).

### After revoking a certificate of the OpenBao PKI (no alert)

- Check: which list the consumer reads. OCSP answers "revoked" at once; the delta CRL is rebuilt every 15 minutes (`configure.sh`; #130 reported about 8 minutes, but the stored evidence of that drill has no check times and the lab 15A results table says the delta CRL was also empty "minutes later"); the full CRL only at its next scheduled rebuild (reported still empty 20 minutes after the revoke; OVH, 3 CP + 2 workers, NOMINAL, one drill, #130). A consumer that reads only the full CRL does not see the revocation yet.
- Do: read OCSP or the delta CRL in the first hours, not the full CRL (OCSP and delta CRL commands: `apps/base/foundation/vault/pki-root-offline-runbook.md`, section 6). For a consumer that reads only the full CRL, force its rebuild with the admin identity: `bao_admin read pki/crl/rotate`. No client of the platform checks revocation anyway, so replace the certificate (`cmctl renew`) rather than wait for a list.

## Alerting chain

### VMAlertNotifierErrors

- Fires when vmalert fails to send to EVERY Alertmanager pod (it sends to each pod itself, `docs/alert-delivery.md`). One pod failing is `VMAlertNotifierPodErrors` (and `AlertmanagerClusterDegraded` when the pod is down), not this alert: the other pod still receives every alert.
- Check: `kubectl -n services-observability get pods -l app.kubernetes.io/name=vmalertmanager`; vmalert log (`failed to send alerts to addr`, one line per pod address); the vmalert CiliumNetworkPolicy; that `vmalertmanager-alertmanager-0.vmalertmanager-alertmanager.services-observability.svc` resolves from a vmalert pod.
- Do: restore Alertmanager or the policy. Meanwhile nothing leaves the cluster, the heartbeat included.

### VMAlertNotifierPodErrors

- Fires when vmalert fails to send to ONE Alertmanager pod for 30 minutes (a pod replaced in less time fires nothing). The other pod still receives every alert, but losing it now loses them. A pod that is down is also `AlertmanagerClusterDegraded`; a pod that is up and that vmalert cannot reach is only this alert (that alert reads the scrape and the gossip, not what vmalert sends).
- Check: `addr` of the alert is the pod; `kubectl -n services-observability get pods -l app.kubernetes.io/name=vmalertmanager`; vmalert log (`failed to send alerts to addr`); that the pod name resolves from a vmalert pod and answers on 9093; the vmalert CiliumNetworkPolicy.
- Do: restore the pod, its name resolution or the policy that drops vmalert's sends.

### VMAlertRuleEvaluationErrors

- Check: `kubectl -n services-observability logs deploy/vmalert-vmalert | grep -i error`; vmselect health.
- Do: fix the datasource or the expression named in the log.

### VMAlertRemoteWriteErrors

- Check: vmalert log, vminsert health.
- Do: restore vminsert; until then a vmalert restart resets all `for:` timers.

### AlertmanagerConfigReloadFailed

- Check: `kubectl -n services-observability logs vmalertmanager-alertmanager-0 -c config-reloader`.
- Do: fix the `configRawYaml` of `vmalert.yaml` in git (`docs/alert-delivery.md`, Routing); the old config stays in force.

### AlertmanagerClusterDegraded

- Check: `kubectl -n services-observability get pods -l app.kubernetes.io/name=vmalertmanager -o wide`; Cilium drops on port 9094 between the two pods; `alertmanager_cluster_members` on each (it stays at 2 on the survivor when a replica is lost; read the pods and `up`).
- Do: A lost replica: the other keeps sending every alert; replace the node if it is dead (Loss of capacity). Both up but not members of one cluster: the gossip is blocked, fix the `vmalertmanager` network policy (ingress and egress 9094 TCP and UDP between the two).

### AlertmanagerAbsent

- Check: `kubectl -n services-observability get vmalertmanager,pods`; the secrets `alertmanager-slack` and `alertmanager-deadmansswitch` (the pod does not start without them).
- Do: seed the two secrets in OpenBao or fix the pod; read the Alertmanager init container log.
- To stop Alertmanager on purpose (a test, a lab): `spec.replicaCount: 0` of the `VMAlertmanager` is ignored by the operator (it stays at its minimum, one). Set `spec.paused: true` first, then `kubectl scale statefulset vmalertmanager-<name> --replicas=0`; undo both. Measured: the alert fires 11 min after the scale-down and clears about 2 min after the restore.

### AlertDeliveryProbe

- Check: not a fault. It fires 10 minutes at 06:00 and 18:00 UTC and reaches the chat once, quietly.
- Do: nothing. If it stops arriving, read AlertDeliveryNotAcknowledged and AlertDeliveryFailing.

### AlertDeliveryFailing

- Check: Alertmanager `alertmanager_notification_requests_failed_total{integration}` and its log (`kubectl -n services-observability logs vmalertmanager-alertmanager-0 -c alertmanager | grep -i 'notify\|error'`).
- Do: `slack`: renew the webhook in OpenBao (`secret/observability/alertmanager-slack`); `webhook`: the heartbeat URL or its host in the egress policy.

### AlertDeliveryNotAcknowledged

- Check: as AlertDeliveryFailing, and whether the chat channel or webhook still exists (a deleted webhook answers 4xx).
- Do: fix the receiver. The heartbeat is stopped meanwhile on purpose; it resumes when this resolves.

## Gateway (RED)

### GatewayErrorBudgetBurnFast

- Check: Grafana, requests by `response_code` and `destination_service_name`; `kubectl -n services-gateway get pods`; the backend named by the 5xx.
- Do: Fix or roll back the failing backend; if the gateway itself fails (503 with no backend), see its pods and the HTTPRoutes.

### GatewayErrorBudgetBurnSlow

- Check: As GatewayErrorBudgetBurnFast, over a longer window.
- Do: Find the intermittently failing backend or route; watch the ratio fall.

### GatewayLatencyP99High

- Check: Grafana, latency by `destination_service_name`; node pressure (NodeIoPressure, NodeCpuThrottled) and the backend's own saturation.
- Do: Find the slow backend or the saturated node; the threshold is a starting value to tune.

### GatewayReplicasLow

- Check: `kubectl -n services-gateway get pods -o wide` (which one is Pending, which node or zone is lost or cordoned?), `kubectl -n services-gateway describe pod <pending>` (the spread is hard: "didn't match pod topology spread constraints" means no room in the zone or on the node that would keep the skew at 1), HPA events.
- Do: Free capacity on the node or zone named by the event, or bring the lost node back (`cluster-node-recover`); check the spread Kyverno policy `spread-gateway-pods`. Two of three still serve meanwhile.

### GatewayMetricsAbsent

- Check: VMAgent targets page for `istio-gateway`; the `openaether-gateway` CiliumNetworkPolicy (port 15090) and vmagent egress.
- Do: Restore the scrape. UNVERIFIED path: the first lab confirms the port and metric names.

## Resources (USE)

### ContainerOOMKilled

- Check: `kubectl -n <ns> describe pod <pod>` (Last State), Grafana memory vs limit.
- Do: Raise the limit (and the request) in git, or fix the leak; the chart values carry measured figures.

### ContainerCpuThrottled

- Check: Grafana CPU usage vs limit for the container.
- Do: Raise the CPU limit or remove it where the chart allows; informational by design.

### NodeIoPressure

- Check: `kubectl debug node` is not needed: Grafana node disk panels, NodeDiskBusy and NodeDiskLatencyHigh on the same node; which pods write (Longhorn rebuild, Loki, etcd).
- Do: Move or throttle the writer, use a faster disk class (sizing in the infra docs); never run an I/O drill on a node that carries etcd.

### NodeMemoryPressureStall

- Check: `kubectl top pods -A --sort-by=memory`; ContainerOOMKilled on the node.
- Do: Reduce requests on the node or add memory.

### NodeDiskBusy

- Check: As NodeIoPressure.
- Do: As NodeIoPressure.

### NodeDiskLatencyHigh

- Check: As NodeIoPressure; etcd fsync latency on control planes.
- Do: As NodeIoPressure.

### NodeMemoryLow

- Check: `kubectl top node`, the biggest pods on it.
- Do: Reduce memory use or enlarge the node.

### NodeNetworkErrors

- Check: Provider status, `talosctl dmesg` on the node, MTU settings.
- Do: Replace or reboot the node if it persists.

### PodPendingTooLong

- Check: `kubectl -n <ns> describe pod <pod>` (Events): Insufficient cpu/memory, volume node affinity, image pull.
- Do: Free or add capacity (see ClusterCpuRequestsHigh), fix the affinity or the image.

### PdbBlocksDisruption

- Check: `kubectl -n <ns> get pdb,pods -o wide`: are replicas missing or unready?
- Do: Bring the missing replica back; do not delete the PDB.

### ClusterCpuRequestsHigh

- Check: `kubectl describe nodes | grep -A8 'Allocated resources'`.
- Do: Add nodes or lower requests; the sizing notes are in the infra docs.

### ClusterMemoryRequestsHigh

- Check: As ClusterCpuRequestsHigh.
- Do: As ClusterCpuRequestsHigh.

## Storage (Longhorn)

### LonghornVolumeDegraded

- Check: `kubectl -n longhorn-system get volumes.longhorn.io,replicas.longhorn.io`; the Longhorn UI is not exposed by default.
- Do: Wait for a running rebuild (Longhorn starts it 10 minutes after a node is lost); if none, check the node and disk of the missing replica (LonghornNodeNotReady) and replace a dead node with `task cluster-replace-node`. Degraded means fewer healthy replicas than wanted: with two wanted, one is left and one more loss faults the volume. Do not reboot or replace a second node meanwhile.

### LonghornVolumeFaulted

- Check: `kubectl -n longhorn-system get volumes.longhorn.io <volume> -o yaml`; restore from backup if replicas are lost.
- Do: Salvage a replica (Longhorn docs) or restore the volume from its backup.

### LonghornNodeNotReady

- Check: `kubectl -n longhorn-system get nodes.longhorn.io`; the manager pod on that node.
- Do: Fix the node (NodeNotReady: `task cluster-node-state`, then `task cluster-node-recover` or `task cluster-replace-node`) or the manager pod.

### LonghornDiskFilling

- Check: `kubectl -n longhorn-system get nodes.longhorn.io -o yaml` (disk status).
- Do: Add disk space or remove unused volumes; do not resize while degraded.

### LonghornBackupFailed

- Check: `kubectl -n longhorn-system get backups.longhorn.io`; the backup target secret and bucket.
- Do: Fix the target (credentials, bucket); the next scheduled backup retries.

### LonghornMetricsAbsent

- Check: VMAgent targets for `longhorn-manager`; the longhorn CiliumNetworkPolicy (port 9500 from vmagent).
- Do: Restore the scrape. UNVERIFIED path until a lab.

## Backup signals

### BackupNotSucceededRecently

- Check: `kubectl -n <ns> get jobs --sort-by=.status.startTime` and the logs of the latest; BackupJobFailed usually fired first.
- Do: Fix the cause named in the log and trigger one run by hand: the RPO of 24 h is already exceeded.

### RestoreTestNotSucceeding

- Check: Latest restore-test Job logs.
- Do: Fix and run the test by hand; treat the backups as unverified meanwhile.

### BackupVerificationStale

- Check: The verifier's CronJob and logs (`backup-verify`, foundation-databases).
- Do: Fix the verifier or the backup it reports on.

### BackupVerificationFailed

- Check: The verifier's logs (`backup-verify`, `-c collect`): which object or checksum failed. A `MISSING` message means a store has no repository or archive while the other store passed: that store was wiped or its prefix deleted (check the bucket, its lifecycle rules and the key pair). A message `its end WAL ... is not archived yet` is NOT a corrupt backup: it is a Backup still waiting for its last WAL segment (force a switch, wait, verify again; `apps/base/backup/README.md`, "A completed Backup is not a restore point yet"). If the forced switch is not archived either, archiving is failing: read `pg_stat_archiver` (`last_failed_wal`, `last_failed_time`) and the `ContinuousArchiving` condition, fix that first (see `CnpgWalArchiveFailing`, and the same README for the steps), destroy nothing meanwhile.
- Do: Otherwise treat the backup as corrupt: run a fresh backup and verify it. For a wiped primary, re-seed it from the replica or from a fresh backup (CNPG: `pg_switch_wal`, a Backup, `pg_switch_wal`, then verify), and keep the replica untouched until then.

### BackupCopyJobFailed

- Check: `kubectl -n <ns> logs job/<job>`; the Job is one of `cnpg-store-replicate`, `etcd-snapshot`, `backup-verify`. `cnpg-store-replicate` prints `the primary lists no object while the replica holds N` when the primary store was wiped (nothing is pruned on the replica then). `etcd-snapshot` prints which stage failed: `discover-controlplane` (`kubectl logs <pod> -c discover-controlplane`: the Kubernetes API listing, or "no control plane answers on port 50000"), then `talos-snapshot`, then `restic-push`.
- Do: Fix what the log names (a store or its key pair, the Talos grant `os:etcd:backup`, restic), then `kubectl -n <ns> create job --from=cronjob/<cronjob> manual-$(date +%s)`. A failed CHECK of the verifier is a metric, not a failed Job. **The alert reads the failed Job objects**: it stays firing after the cause is fixed and later runs succeed, until the failed Jobs are deleted (`kubectl -n <ns> delete job <job>`; lab 22: it cleared two minutes after the delete). Check first that a newer Job of the same CronJob completed.

### CnpgStoreReplicationStale

- Check: `kubectl -n foundation-databases get cronjob,job | grep cnpg-store-replicate` and the log of the last Job.
- Do: Restore the replica store or its key pair (secret `backup/s3-replica`); run one copy by hand. Until then the replica store is behind its stated RPO.

### EtcdSnapshotStale

- Check: `kubectl -n foundation-databases get cronjob etcd-snapshot` and the log of the last Job.
- Do: Fix the Talos access (role `os:etcd:backup`) or the restic destination, then run one snapshot by hand.

### BackupVerifierStale

- Check: `kubectl -n foundation-databases get cronjob backup-verify` and the log of the last Job.
- Do: Fix the verifier, run it by hand; until it runs, no backup is proven readable.

### BackupStoreVerificationFailed

- Check: `kubectl logs -n foundation-databases job/<latest backup-verify job> -c collect`: stage 3 prints PASS or FAIL per dataset and store.
- Do: Treat the copy on that store as unreadable: take a fresh backup, copy it, verify again. `BackupVerificationFailed` (per dataset) fires with it.

## Databases (CNPG)

### CnpgReplicationLagHigh

- Check: `kubectl cnpg status <cluster> -n foundation-databases` (replication section); replica node I/O (NodeIoPressure).
- Do: Find the slow replica node or disk; a replica that cannot catch up is re-cloned by deleting its pod and PVC.

### CnpgReplicaNotStreaming

- Check: `kubectl cnpg status <cluster> -n foundation-databases`; the replica log.
- Do: Fix the network or primary; re-clone the replica if it cannot reconnect.

### CnpgInstanceDown

- Check: `kubectl -n foundation-databases logs <pod> -c postgres`.
- Do: Restart the pod if it is a replica; for a primary prefer a switchover to a healthy replica first.

### CnpgInstanceMissing

- Check: `kubectl cnpg status <cluster> -n foundation-databases`; `kubectl -n foundation-databases get pods -l cnpg.io/cluster=<cluster> -o wide`; Events of a Pending pod (capacity, volume node affinity).
- Do: Free capacity or fix the volume or node so the instance comes back. If the number of instances was lowered on purpose, the alert clears by itself once the day-long reference no longer holds the old count (up to 24 h); silence it meanwhile.

### CnpgSyncReplicaMissing

Critical: the Cluster's writes are BLOCKED, not lost. Both Clusters keep `dataDurability: required` (synchronous replication, any 1 of 2 replicas): with no streaming replica the primary does not acknowledge a commit, so Zitadel logins that write, or Grafana saves, time out until a replica streams again.

- Check: `kubectl cnpg status <cluster> -n foundation-databases` (replicas, "Synchronous replication" section, replication lag); `kubectl -n foundation-databases get pods -l cnpg.io/cluster=<cluster> -o wide`; Events of a Pending pod. Usually a lost worker or zone plus a replica already down (see CnpgInstanceMissing and CnpgReplicaNotStreaming).
- Do: bring one replica back (free capacity, fix the node or the volume; a replica that cannot reconnect is re-cloned by deleting its pod and PVC). Writes resume by themselves within seconds of the first replica streaming. Do NOT turn synchronous replication off to "unblock": that is the one way to lose acknowledged commits. If the primary itself is the lost pod, the operator promotes only a replica that holds every acknowledged commit (`failoverQuorum`); it may wait for a second replica rather than promote a stale one, which is the intended behaviour.

### CnpgWalFilesPiling

- Check: `kubectl cnpg status`; archive log; replication slots.
- Do: Fix the archive (see CnpgWalArchiveFailing) or the lagging slot; grow the volume if time is short.

## Forge (opt-in brick)

### ForgejoScrapeDown

- Check: `kubectl -n services-git get pods` (a pod in `CreateContainerConfigError` waits for the Secret `forgejo-metrics`: `kubectl -n services-git get externalsecret`), then the target's error in vmagent (`unexpected status code 401` is a wrong or rotated token) and `kubectl -n services-observability get secret forgejo-metrics`.
- Do: Pod not Ready: the forge is down or starting, fix that first (`docs/forgejo.md`, "The metrics endpoint and its token"). Pod Ready and 401: the token the forge reads (its environment, set at pod start) and the one vmagent reads (`forgejo-metrics` in `services-observability`) differ; both come from OpenBao `secret/forgejo/metrics`. A rotation needs a new forge pod (`kubectl -n services-git rollout restart deploy/forgejo`) and a vmagent configuration refresh (reading from the manifests, not run).
- Reads: `up{job="services-observability/forgejo"} == 0` for 3 minutes (the label is `<namespace>/<name>` of the VMPodScrape, observed on a cluster). It fires only where a forge target exists: a profile without the forge has no pod, hence no `up` series, hence no alert. **Limits:** a MISSING `forgejo-metrics` Secret makes the operator skip the scrape (error log, no `up` series at all), and a forge at 0 replicas has no target: neither fires. Seen without a rule: `up` was 0 for about 7.5 minutes during an induced upgrade (INCIDENT, one run, Scaleway, 3 CP + 6 W). The alert firing itself has not been seen on a cluster; the rule is mocked with `vmalert-tool` (evaluation every 10 minutes: `for: 3m` is not told from a shorter one).

## Logging retention

### LokiRetentionNotSwept

- Check: `kubectl -n services-observability logs sts/loki | grep -i 'compactor\|retention'`; the compactor ring (only one replica runs it).
- Do: Fix the compactor error named in the log (bucket rights: DeleteObject on objects only, working directory space).

## Loss of capacity

The management cluster does not heal its nodes: OpenTofu built them, OpenTofu rebuilds them, and what Cluster API manages stays Cluster API's. A lost worker or control plane costs no customer interruption (spread, budgets, replicas: `scripts/check-ha.py`), and these alerts tell you that a person has to act. The commands run from the OpenAether-infra checkout, with the provider credentials of the cluster.

Procedure, in this order:

1. `task cluster-node-state PROVIDER=<provider> NODE=<node>` is read-only: what the provider says about the machine, whether the kubelet and the Talos port answer, the etcd membership.
2. The provider says the machine runs but nothing answers (OVH shows it ACTIVE while dead, infra #371): `task cluster-node-recover PROVIDER=<provider> NODE=<node>`, a hard reboot through the provider API with a bounded wait. Read the serial console first if you want the cause: a hard reboot erases it.
3. The machine is stopped, in error, absent, or the reboot did not bring it back: `task cluster-replace-node PROVIDER=<provider> NODE=<node>`. One node at a time, a capacity gate before anything is touched, the etcd member removed first for a control plane, the Node object deleted, the instance replaced through the same OpenTofu path as `task cluster-roll`, then wait for Ready, uncordon and verify.
4. A whole zone is down: `task failure-domain-check PROVIDER=<provider>` says what the loss costs. If the provider reports the zone down, wait; replacing nodes in a zone that is not coming back only helps once the provider is back.
5. Quorum is gone for good (two of three control planes) or the data is lost: `task dr-restore-plan PROVIDER=<provider>`, the last resort (`docs/disaster-recovery.md`).

Do not, whatever the alert:

- start `task cluster-roll` or an upgrade while a node is down (the gates refuse; do not bypass them);
- run `tofu destroy` or `tofu apply -replace` by hand on more than one node, or on a control plane before its etcd member is removed;
- delete a control-plane Node object before its etcd member is removed;
- delete the PVC of a pod whose node is only unreachable: local-path data (OpenBao, VictoriaMetrics, Loki) lives on that node;
- restore a backup to repair a lost replica: the replicas resync on their own.

### ControlPlaneMemberMissing

- Check: `talosctl etcd members` through a healthy control plane; `task cluster-node-state PROVIDER=<provider> NODE=<node>`.
- Do: steps 1 to 3 above. The cluster has quorum with two of three: one more loss stops the API, so do not touch another control plane, roll or upgrade.
- Do not: `task dr-restore-plan` while two members are up.

### FailureDomainLost

- Check: the provider status page and API for the zone; `kubectl get nodes -L topology.kubernetes.io/zone`; `task failure-domain-check PROVIDER=<provider>`.
- Do: step 4 above. The pods of the zone are rescheduled after 5 minutes onto the other zones; `WorkloadReplicasBelowDesired` shows what did not fit (`ClusterCannotLoseWorker` says it will not).
- Do not: replace the nodes of a zone the provider reports down; run `task cluster-roll`.

### WorkloadReplicasBelowDesired

- Check: `kubectl -n <namespace> get pods -o wide`; `kubectl describe` the Pending one (capacity, or a volume pinned to a dead node).
- Do: a dead node: steps 1 to 3 above. Capacity: see ClusterCannotLoseWorker. A rollout that stalls: `kubectl -n <namespace> rollout status`.

### ClusterCannotLoseWorker

- Check: `kubectl top nodes`; the CPU requests per node (`kubectl describe nodes | grep -A8 Allocated`).
- Do: add a worker (the grow-nodes path of OpenAether-infra, `docs/capacity.md`) or lower requests. `task cluster-roll` refuses to start with the same arithmetic.

## Audit sink (opt-in component audit-log-sink)

The audit log is class A: a copy outside the cluster, object-locked and encrypted (infra #318, `docs/audit-sink.md` here and in OpenAether-infra).
While the sink is not receiving, the only copy is the apiserver's own rotated file on each control plane, which the apiserver deletes by its
rotation: treat these as a clock, not as a nuisance. Nothing here has fired on a cluster.

### AuditSinkDown

- Check: `kubectl -n services-observability-audit-sink logs deploy/audit-sink-check` (the failing list call), then from a shipper pod
  `kubectl -n services-observability-audit-sink logs ds/audit-sink-shipper` (`sink:` lines). Causes in order: the ExternalSecret is not Ready
  (`kubectl -n services-observability-audit-sink get externalsecret`), the key pair was revoked or rotated, the egress policy does not name the
  host (`AUDIT_SINK_HOST` in the `cluster-identity` ConfigMap), the provider is down.
- Do: Fix the cause; the next 5-minute check clears it. While it lasts, keep an eye on the size of `/var/log/audit/kube` on the control planes
  (`talosctl -n <cp> ls -l /var/log/audit/kube`) and tell the owner if rotation would delete a file that was not shipped. After a long outage run
  `scripts/ops/audit-sink-check.sh` (infra repository) over the outage window: it reports any gap.

### AuditSinkStale

- Check: which node and sink the alert names; `kubectl -n services-observability-audit-sink get pods -o wide`; the shipper log of that node
  (`NOT shipped` lines name the cause, `cycle incomplete` means it will retry).
- Do: Fix the cause (sink unreachable, restic error, a full `/work` volume, a stuck pod: delete it, the new one reads its position back from the sink).
  A node whose shipper is healthy but whose apiserver writes nothing is not expected: check the audit policy.

### AuditSinkEmpty

- Check: the sink is reachable and has no node under its prefix: `kubectl -n services-observability-audit-sink logs ds/audit-sink-shipper` shows
  why the shipper never wrote (a wrong prefix or bucket in `secret/audit/sink`, a restic password mismatch with an existing repository, no audit
  file on the node).
- Do: Fix `secret/audit/sink` (the seed is create-only: replace it by hand, `docs/admin-access.md` of the infra repository, section 3), then delete the shipper pods.

### AuditSinkShipperUnavailable

- Check: `kubectl -n services-observability-audit-sink describe ds audit-sink-shipper` and the pods on the control planes (Kyverno admission,
  the `audit-sink-credentials` Secret missing, the image, the node taints).
- Do: Fix it; until then that node's audit file is not copied at all.

### AuditSinkCheckAbsent

- Check: `kubectl -n services-observability-audit-sink get deploy audit-sink-check`, and that vmagent scrapes it (port 9101, `VMServiceScrape audit-sink-check`).
- Do: Restore the check. Until it is back a stopped sink would not be seen: run `scripts/ops/audit-sink-check.sh` by hand.
