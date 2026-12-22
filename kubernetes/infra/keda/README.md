# keda

[KEDA](https://keda.sh) scales workloads on events, including to and from
zero replicas. A `ScaledObject` names a target with a scale subresource
(a Deployment, a StatefulSet, or a custom resource such as a Slurm NodeSet)
and one or more triggers. KEDA polls each trigger, sets the target to
`minReplicaCount` as soon as any trigger is active, and to `idleReplicaCount`
(0) once every trigger has been inactive for `cooldownPeriod`.

| Component | Role |
|---|---|
| `keda-operator` | Polls triggers and scales between zero and one replica itself |
| `keda-operator-metrics-apiserver` | Serves `external.metrics.k8s.io`, which the HPA KEDA creates for each ScaledObject reads above one replica |
| `keda-admission-webhooks` | Validates ScaledObjects; rejects a second scaler for a target that already has one |

No Prometheus is involved: triggers query their source directly (for
example, the `metrics-api` scaler reads a JSON endpoint).

## Users

| ScaledObject | Target | Trigger |
|---|---|---|
| `slurm/slurm-worker-gpu` | NodeSet `slurm-worker-gpu` | Slurm jobs, from slurmrestd; see [apps/slurm](../../apps/slurm/README.md#autoscaling) |

## Writing a ScaledObject

- The target's replica count belongs to KEDA. Don't set it in Git, or add an
  `ignoreDifferences` for `/spec/replicas` in the app's `values.yaml`, so Argo CD
  doesn't reset it.
- When a trigger fails (its source is down or returns something
  unparseable), nothing is reported to the HPA. Set `fallback` with
  `behavior: currentReplicas` so a failing trigger holds the current replica
  count rather than letting the target scale to zero.
- Credentials go in a `TriggerAuthentication` in the ScaledObject's
  namespace.

## Observability

The operator pushes its metrics over OTLP to SigNoz
(`signoz-otel-collector.signoz:4318`): whether each scaler is active, its
errors, and scale-loop latency. The **KEDA Dashboard** in SigNoz
(`infra/signoz/dashboards/keda.json`, SigNoz's own template) shows them. Its
logs are JSON.

## Gotchas

- **The metrics API server is cluster-wide.** It registers
  `v1beta1.external.metrics.k8s.io` with the API server. While it is down,
  API discovery reports that group as unavailable, and deleting a namespace
  can hang until it returns.
- **Certificates are self-generated.** The operator creates its serving
  certificates at startup and patches their CA into the APIService and the
  ValidatingWebhookConfiguration; `ignoreDifferences` in `values.yaml` keeps
  Argo CD from reverting that.
- **CRDs** (ScaledObject, ScaledJob, TriggerAuthentication,
  ClusterTriggerAuthentication, CloudEventSource, ClusterCloudEventSource)
  come from this chart's templates, so this app is their only owner. They are
  too large for client-side apply, hence `serverSideApply`.
