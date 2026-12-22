{{/*
Health checks every Talos plan evaluates before each node, so the next node
waits until the previous one is back and Longhorn has reattached its volumes.
*/}}
{{- define "tuppr.talosHealthChecks" -}}
- apiVersion: v1
  kind: Node
  expr: status.conditions.exists(c, c.type == "Ready" && c.status == "True")
- apiVersion: longhorn.io/v1beta2
  kind: Volume
  namespace: longhorn
  # Detached volumes report "unknown", which is fine.
  expr: '!(status.robustness in ["degraded", "faulted"])'
# The storage rule (kubernetes/infra/longhorn/values.yaml): a volume either
# has a second replica or is strict-local. A single-replica volume that
# could run on another node would hold beelink's instance-manager PDB and
# hang the drain; this makes the upgrade wait visibly instead.
- apiVersion: longhorn.io/v1beta2
  kind: Volume
  namespace: longhorn
  expr: object.spec.numberOfReplicas >= 2 || object.spec.dataLocality == "strict-local"
{{- end }}

{{/*
Nodes the main Talos plan skips: newly joined nodes, and the Slurm node,
which has its own plan.
*/}}
{{- define "tuppr.mainPlanExcludedNodes" -}}
{{- $nodes := .Values.talos.excludeNodes | default list -}}
{{- if .Values.talos.slurm.enabled -}}
{{- $nodes = append $nodes .Values.talos.slurm.node -}}
{{- end -}}
{{- toYaml (uniq $nodes) -}}
{{- end }}
