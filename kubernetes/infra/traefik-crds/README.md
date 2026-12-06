# traefik-crds

Owns the **Gateway API** and **Traefik** CRDs as a standalone ArgoCD
Application, decoupled from the two Traefik controllers (`traefik-admin`,
`traefik-apps`).

## Why this exists

Every Gateway and HTTPRoute in the cluster is an instance of a Gateway API
CRD. If an Application that owned those CRDs pruned them - because a chart
stopped shipping them, or the app was deleted - Kubernetes would
cascade-delete every route and take down all ingress. So the CRDs live in an
app of their own that never prunes, and the controllers set `skipCrds: true`.

## Where the CRDs come from

Two upstream charts, no vendored files:

- **Gateway API** - k3s's `gateway-api-crd` chart (`https://k3s.io/k3s-charts`),
  which packages the upstream release unchanged: the standard channel CRDs plus
  the bundle's `safe-upgrades` ValidatingAdmissionPolicy. Its version is the
  upstream version with a chart revision appended (`1.7.1` is upstream
  `v1.7.0`, revision 1; `1.6.301` was `v1.6.3`, revision 1). The experimental
  channel stays off.
- **Traefik** - the main `traefik` chart, with every resource it would render
  switched off in `values.yaml`, so only its `crds/` directory is applied: the
  10 `traefik.io` CRDs, plus 15 `hub.traefik.io` CRDs that Hub would use.
  Hub isn't used, but `crds/` can't be filtered, so they are carried.

Traefik used to publish these in a `traefik-crds` chart. It was deprecated in
Traefik chart v38.0.2 and removed in May 2026; its last release, 1.18.0, is
frozen at Traefik v3.7 and Gateway API v1.5.1. Traefik's README now says to
install the Gateway API CRDs from the upstream project, which the k3s chart
does.

## Upgrades

- **Traefik CRDs** follow the controllers: keep this app's `traefik`
  dependency at the version `traefik-admin` and `traefik-apps` use. Renovate
  updates all three in one PR, so CRDs and controllers land together.
- **Gateway API CRDs** get their own Renovate PR and are never automerged
  (`renovate.json`). A Traefik major can require a newer Gateway API than the
  cluster has; merge that bump first. Before merging, read the upstream
  release notes for changes to the standard channel - tighter validation on
  HTTPRoutes, or an API version leaving `served` - and check the live routes.
  The `safe-upgrades` policy refuses a downgrade of these CRDs.

## Ownership

This Application is the sole owner of the Gateway API and Traefik CRDs:

- `prune: false`, and the k3s chart's `helm.sh/resource-policy: keep`, so a
  removal from Git can never delete a CRD and cascade-delete its resources.
- `serverSideApply: true` - the Gateway API CRDs exceed the client-side
  last-applied annotation size limit.
- The controller apps set `skipCrds: true`. Two apps applying different
  copies of a CRD's schema self-heal against each other indefinitely.
