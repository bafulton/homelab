# Anticommute backup

The daily collector writes to the university Samba Service on research.
See [collector operations](../../../charts/collector/README.md) for routine runs.

## One-time migration to Service DNS

The CSI source of a bound PV is immutable. The replacement PV and PVC
(`anticommute-backup-storage-dns`) use a distinct CSI handle and point at
the **same** share, credential and `Files` directory. No data copy is needed.
Keep the new binding name after the migration.

### Before merging

Work between daily runs (03:00 America/New_York). Confirm there are no
active or pending jobs, including manual runs. Verify the old claim is
bound to the expected static SMB PV with reclaim policy `Retain`.
Check that neither object has an existing sync-options annotation that
would need preserving. Protect both from Argo CD pruning before merging.

```sh
ns=anticommute-backup
old=anticommute-backup-storage
new=anticommute-backup-storage-dns
kubectl -n "$ns" get jobs,pods,pvc
kubectl get pv "$old"
kubectl annotate pv "$old" argocd.argoproj.io/sync-options=Prune=false
kubectl -n "$ns" annotate pvc "$old" argocd.argoproj.io/sync-options=Prune=false
kubectl get pv "$old" -o jsonpath='{.metadata.annotations.argocd\\.argoproj\\.io/sync-options}'
kubectl -n "$ns" get pvc "$old" -o jsonpath='{.metadata.annotations.argocd\\.argoproj\\.io/sync-options}'
```

Stop unless both report `Prune=false`. The old pair may show as extra
resources in Argo CD until cleanup. Do not force a prune.

### After sync

```sh
kubectl -n "$ns" get pvc "$old" "$new"
kubectl get pv "$new" -o jsonpath='{.spec.csi.volumeAttributes.source}'
kubectl -n "$ns" get cronjob "$ns" -o jsonpath='{.spec.jobTemplate.spec.template.spec.volumes[?(@.name=="storage")].persistentVolumeClaim.claimName}'
kubectl -n "$ns" get jobs,pods
```

Both claims should be Bound. Check the PV points to the university
Service FQDN and the CronJob uses the new claim. Let the next scheduled
run finish. Check the pod mounted the new claim, the Job completed, both
paths succeeded and the expected files are present on the university drive.
Never run two collectors against this share concurrently.

**Rollback before cleanup.** Wait for any active job to finish. Apply the
same prune protection to the new pair, then revert the migration in Git.
Confirm the CronJob is using the original bound claim. Remove the temporary
sync-options annotations from the restored pair after reconciliation.

**Cleanup after verification.** Confirm no pod uses the retired claim and
its PV still has `Retain`. Delete only the retired PVC, wait for the
corresponding PV to become Released, then remove that PV object. Keep
the Samba share, files and credential. Verify the active pair remains
Bound and Argo CD reports Synced.
