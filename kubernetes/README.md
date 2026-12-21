# Kubernetes GitOps

This directory contains all Kubernetes manifests managed by ArgoCD.

## Structure

```
kubernetes/
├── applications.yaml   # Root app-of-apps (applied during bootstrap)
├── appsets/            # ApplicationSets that generate ArgoCD Applications
│   ├── infra.yaml      # Generates apps for each chart in infra/
│   └── apps.yaml       # Generates apps for each chart in apps/
├── infra/              # Infrastructure Helm charts
└── apps/               # User application Helm charts
```

## How It Works

1. During bootstrap, `applications.yaml` is applied - this creates a root ArgoCD Application
2. The root app watches `appsets/` and applies the ApplicationSets
3. Each ApplicationSet scans its target directory (`infra/` or `apps/`) and generates an ArgoCD Application for each Helm chart found
4. ArgoCD syncs each Application, deploying the Helm charts to the cluster

## Namespace Pod Security

Use the wrapper chart's top-level `podSecurity` mapping for exceptions to the
cluster defaults. For example, a DaemonSet that needs host networking can run
with privileged enforcement while retaining Talos audit and warning defaults.

```yaml
# The DaemonSet uses hostNetwork for LAN discovery.
podSecurity:
  enforce: privileged
```

Each of `enforce`, `audit` and `warn` independently accepts `privileged`,
`baseline` or `restricted`. Set only the modes the namespace needs. A
privileged audit or warning level silences that mode for the whole namespace.
Keep the reason for each exception next to the setting.

Both ApplicationSets set these labels through `managedNamespaceMetadata`
with `CreateNamespace=true`. Only one application per destination namespace
should declare the policy. For example, `signoz-k8s-infra` owns the policy
for both applications in `signoz`. Avoid explicit Namespace manifests in
these charts, including dependencies, since they override the generated
metadata. The labels appear in the generated Argo CD Application, outside
the Helm render.

`namespaceAnnotations` works the same way for annotations an operator reads
from the namespace, with the same single owner. For example, VolSync only
runs its movers as root in a namespace that allows it:

```yaml
# VolSync backs up home directories owned by many users.
namespaceAnnotations:
  volsync.backube/privileged-movers: "true"
```

Generated namespaces survive application removal. Review any remaining
labels and other occupants when retiring an app or moving policy ownership.
Before replacing an existing tracked Namespace manifest, protect it against
pruning and verify server-side apply on the live namespace in a separate
sync. Removing a tracked manifest with automatic pruning can delete every
resource in the namespace.

## Sync Waves

The ApplicationSets put a `sync-wave` annotation on generated Applications,
using `syncWave` from each app's `values.yaml` or `0` by default. The root
Application syncs the ApplicationSet resources; it does not wait for each
generated Application to become healthy before creating the next one. Thus
these annotations do not enforce an inter-Application deployment order.

**Philosophy**: Avoid sync waves unless strictly necessary. Most apps should use the default (wave 0) and rely on ArgoCD's automatic retry for dependency resolution.

No app currently sets `syncWave`, so all generated Applications carry wave 0
and sync independently. cert-manager, external-secrets, and tailscale-operator
have dependencies, but the repository does not enforce that sequence with
ApplicationSet waves. If a dependency is unavailable at first, the affected
Application must recover on a later sync.

### Setting Sync Waves

Apps can set their sync wave in `values.yaml`:

```yaml
syncWave: "-1"  # Deploy in wave -1 (before wave 0)
```

The ApplicationSet reads this field and converts it to the
`argocd.argoproj.io/sync-wave` annotation. The annotation alone does not make
the root Application wait for the generated Application's health.

**Note**: Both `infra/` and `apps/` ApplicationSets sync simultaneously. There is no ordering between infrastructure and user applications at the ApplicationSet level.

## Adding a New Application

1. Create a new directory under `apps/` with a Helm chart:
   ```
   apps/
   └── my-app/
       ├── Chart.yaml
       ├── values.yaml
       └── templates/
   ```
2. Commit and push - ArgoCD will automatically detect and deploy it
