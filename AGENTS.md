# Claude Context for Homelab

## Git Workflow

Commit directly to main for routine changes. Use PRs for larger changes that benefit from review.

## Project Overview

GitOps-driven Kubernetes homelab running on Talos Linux with Tailscale networking. Tailnet: `catfish-mountain.ts.net`

## GitOps Pattern

Each app in `infra/` or `apps/` is a wrapper Helm chart:
- `Chart.yaml` - Declares upstream chart as dependency
- `values.yaml` - Configuration values (also read by ApplicationSet for metadata)
- `templates/` - Additional resources (e.g., Gateway API routes, Secrets)

The ApplicationSets scan for `values.yaml` files and generate ArgoCD Applications automatically.

### Adding a New App

1. Create directory: `kubernetes/infra/my-app/` or `kubernetes/apps/my-app/`
2. Add `Chart.yaml` with upstream dependency
3. Add `values.yaml` with configuration
4. Commit and push - ArgoCD auto-syncs

### Values.yaml Conventions

```yaml
# Optional: Override namespace (defaults to directory name)
namespace: custom-namespace

# Optional: Enable server-side apply for CRD-heavy charts. `autoSync: false`
# temporarily pauses reconciliation for a planned maintenance window; omit it
# to keep the default automatic sync behavior.
syncPolicy:
  serverSideApply: true
  autoSync: false

# Optional: needed when values.yaml sets a subchart value to null,
# eg `cpu: null` to drop an upstream chart's CPU limit. Helm otherwise ignores
# nulls in a chart's own values.yaml for its subcharts.
honorNulls: true

# Gateway API routing (for public, LAN, or private access)
gateway-route:
  routes:
    - name: main
      access: apps
      hostnames:
        - my-app.fultonhuffman.com  # Public (via Cloudflare Tunnel)
        - my-app.local              # LAN (via mDNS)
      service:
        name: my-app-server
        port: 80

# Upstream chart values nested under chart name
my-upstream-chart:
  key: value
```

## Important Patterns

### Gateway API Routes (Primary Pattern)

**All HTTP services** use the `gateway-route` shared chart with an `access` classification. The shared chart generates explicit Gateway/listener references; apps use optional `listeners` overrides only for special entrances. Administrative routes use `traefik-admin`; household/public routes use `traefik-apps`. See `charts/gateway-route/README.md` and the current gateway app documentation:

```yaml
# Chart.yaml
dependencies:
  - name: gateway-route
    version: 1.0.0
    repository: file://../../../charts/gateway-route

# values.yaml
gateway-route:
  routes:
    - name: public-lan
      access: apps
      hostnames:
        - myapp.fultonhuffman.com  # Public via Cloudflare Tunnel
        - myapp.local              # LAN via mDNS
      service:
        name: my-app-server
        port: 8080
      backends:                    # Lets this route's gateway reach the pods
        - selector:
            app.kubernetes.io/name: my-app
          ports: [8080]            # Container port, behind the Service
      mdns:                        # Optional: mDNS advertisement
        name: My App
```

Routes with `backends` also list the `network-access` chart in `Chart.yaml`.

**Private infrastructure (catfish-mountain.com):**
```yaml
gateway-route:
  routes:
    - name: private
      access: admin
      hostnames:
        - myapp.catfish-mountain.com  # Dedicated admin gateway; requires administrator Tailscale grant
      service:
        name: my-app-server
        port: 80
```

**Multiple routes for different access patterns:**
```yaml
gateway-route:
  routes:
    - name: ui
      access: admin
      hostnames:
        - myapp.catfish-mountain.com  # Private UI
      service:
        name: myapp-server
        port: 80
    - name: webhook
      access: apps
      hostnames:
        - myapp-webhook.fultonhuffman.com  # Public webhook
      service:
        name: myapp-server
        port: 80
```

### mDNS Advertisement

For LAN service discovery (Bonjour/Zeroconf), the central `mdns-advertiser` publishes `.local` names from annotations on the objects being advertised, in the style of external-dns. Addresses come from the objects' status, never from values.

**Web apps** - `mdns` on the gateway-route route that serves the `.local` hostname (published at the Gateway's address):
```yaml
gateway-route:
  routes:
    - name: public-lan
      access: apps
      hostnames:
        - myapp.local
      mdns:
        name: My App
```

**Anything with its own LoadBalancer** (MQTT, SMB, game servers) - annotate the Service (published at its load balancer address):
```yaml
service:
  annotations:
    metallb.io/loadBalancerIPs: "192.168.1.202"
    mdns.homelab.io/hostname: myapp        # becomes myapp.local
    mdns.homelab.io/name: My App
    mdns.homelab.io/types: _mqtt._tcp
```

See `charts/README.md` ("mDNS Advertisement") and `kubernetes/infra/mdns-advertiser/README.md` for every annotation, including TXT records.

### IP addresses and service discovery

- Use Kubernetes Service DNS for in-cluster clients, MagicDNS for routine tailnet access and mDNS for LAN clients that support it. Pin storage writers to the site-specific Service name.
- Discover assigned addresses from Service or Node status or infrastructure outputs. Avoid embedding pod IPs, DHCP leases or assigned tailnet addresses in clients.
- Numeric addresses belong in allocations, routing and policy, bootstrap, local listeners, protocol endpoints and recovery paths. Explain any DNS-independent client and the failure it must survive.
- When an address crosses chart or workspace boundaries, derive it from its owner or extend `.github/scripts/check_network.py` to verify agreement. The Network consistency workflow warns on new IP literals and CIDRs and groups test addresses into notices. Review each annotation. Inconsistent configuration fails CI.

### Network Access

Every new workload declares who may reach it and what it may reach with the `network-access` shared chart. The gateway path comes from the route's `backends` (above), and shared charts such as oauth2-proxy ship their own workloads' policies. Rules are allow-only. Default deny and DNS come from the cluster-wide baseline, so never declare DNS and never add a deny or a blanket same-namespace rule. Egress rules always list their ports, and the chart rejects port 53 there.

```yaml
network-access:
  workloads:
    server:                        # policy <release>-server
      selector:                    # stable labels only, never pod-template-hash
        app.kubernetes.io/name: myapp
      ingress:
        - from: [apps-gateway]     # also admin-gateway, metrics
          ports: [8080]
        - from: [worker]           # a workload of this release, by name
          ports: [8080]
      egress:
        - to: [kube-apiserver]
          ports: [6443]
        - to:
            - fqdns: [api.example.com]  # exact external hostnames
          ports: [443]
    worker:
      selector:
        app.kubernetes.io/name: myapp-worker
      egress:
        - to: [server]             # both sides declare a path between workloads
          ports: [8080]
```

Peers are this release's workloads by name, shared peers (`kube-apiserver`, `home-node-tailnet`, `admin-gateway`, `apps-gateway`, `metrics`, `internet`), `pods` with a `selector` (optionally in another `namespace`), `entities` (`host`, `remote-node`, `kube-apiserver`), `cidrs`, or `fqdns`. For external egress, list exact hostnames with `fqdns` (a single leading `*.` label covers per-request hosts under one provider's domain); fall back to the `internet` peer only when the hosts cannot be listed, and say why in a comment. An `fqdns` peer opts the workload into Cilium's DNS proxy, which the chart wires up, so still never declare DNS. Find the real ports with `kubectl get svc,pod` and the upstream chart before writing a rule. Infrastructure that needs other Cilium features ships a direct `CiliumNetworkPolicy` in `templates/`. See `charts/network-access/README.md`.

- **Webhooks and aggregated APIs** admit the API server with `from: [kube-apiserver, home-node-tailnet]`. On ocifree or research, its calls arrive from beelink's tailnet address.
- **Every route that serves pods lists `backends`.** Each backend also renders the gateway's egress to those pods, so a route without backends can't reach them. Host-network backends (Home Assistant) are named in the gateway's own policy instead.
- **Job and CronJob pods** need a stable label to select them by. If the chart gives them only per-run job names, add `app.kubernetes.io/name` to the pod template.
- **Pre-sync hooks run before their own policy.** Argo CD runs Helm `pre-install`/`pre-upgrade` and `PreSync` hooks before applying the rest of the sync, so a new app whose pre-sync hook needs the network gets a temporary exception for that hook's ServiceAccount for its first sync. See `kubernetes/infra/network-baseline/README.md` ("Recovery").
- **No workload runs under a temporary exception.** `temporaryExceptions` in network-baseline is for recovery only. Add an entry when a missed path takes a workload down, and remove it in a later sync than the one that adds the policy.

### PodSecurity

Kubernetes enforces PodSecurity standards. Most namespaces use "baseline" but some require "privileged":
- `longhorn` - Storage operations require privileged access
- `metallb` - Speaker needs NET_RAW, hostNetwork for L2/ARP

Declare the required modes in the wrapper's values.yaml. Omit audit and
warn to inherit Talos defaults. Only one app per namespace owns the policy
(see kubernetes/README.md). The ApplicationSets manage the namespace labels,
so avoid adding a Namespace template.

```yaml
# The DaemonSet needs host networking.
podSecurity:
  enforce: privileged
```

## Domain Strategy

**Domain usage patterns:**
- `*.catfish-mountain.ts.net` → Tailscale network resources (gateway, DNS, physical devices)
- `*.catfish-mountain.com` → Infrastructure (dashboards, webhooks, etc.) - **not publicly routed by default**
  - Administrative names resolve to the dedicated `cluster-admin` proxy and require a tailnet admin (`autogroup:admin`); the apps LAN VIP cannot serve them
  - Specific public exceptions defined in `opentofu/cloudflare/variables.tf` (`public_subdomains`)
- `*.fultonhuffman.com`, `*.yak-shave.com`, `*.benfulton.me` → Public services
  - Exception: `anticommute.fultonhuffman.com` is tailnet-only SSH to the Slurm login. A DNS-only Cloudflare record points it at the Slurm login proxy's tailnet address (`tag:k8s-research`), published by the tailscale workspace. See `opentofu/tailscale/README.md` ("Research access")

**Cloudflare Tunnel routing** is explicitly controlled:
- Wildcard routing for public domains only
- Specific subdomain exceptions for catfish-mountain.com (e.g., argocd-webhook)
- All other catfish-mountain.com requests → 404

## Certificate Management

**Public domains** (*.fultonhuffman.com, *.yak-shave.com, *.benfulton.me):
- Managed by **Cloudflare Universal SSL** (automatic, Cloudflare terminates TLS)
- No configuration needed in Kubernetes
- **Exception - `media.fultonhuffman.com`**: served via the OCI edge forwarder
  (`opentofu/oci-forwarder/`), which passes TLS through without terminating, so
  the cluster terminates it and needs a real certificate for that name. That is
  why `letsencrypt-production`'s dns01 solver covers `fultonhuffman.com` as
  well. It terminates on Traefik's shared `edge` listener (`:8443`), never
  `websecure`: the forwarder checks an exact media/games SNI allowlist, while
  `edge`'s public-domain hostname excludes private routes regardless of Host.
  Jellyfin bypasses the tunnel because video through Cloudflare's CDN is outside their
  Service-Specific Terms.

**Private domain** (*.catfish-mountain.com):
- Managed by **Let's Encrypt** via cert-manager
- Configured in: `kubernetes/infra/cert-manager/templates/letsencrypt-cloudflare-issuer.yaml`
- Uses Cloudflare DNS-01 challenge (API token from Bitwarden)
- Auto-renews 30 days before 90-day expiration
- Browser-trusted certificates (no self-signed warnings)

**Internal cluster services** (.svc.cluster.local):
- Managed by **homelab-ca** (internal PKI)
- Self-signed root CA, 10-year validity
- Used for pod-to-pod communication, webhooks

**Certificate hierarchy:**
```
# Public
Let's Encrypt (production) → *.catfish-mountain.com

# Internal
selfsigned-bootstrap → homelab-root-ca → homelab-ca → service certs
```

See `kubernetes/infra/cert-manager/README.md` for details.

## Secrets Management

**Bootstrap secrets** (created during `bootstrap.sh`):
- **ArgoCD admin password** - `argocd-secret` in `argocd` namespace
- **Bitwarden access token** - `bitwarden-access-token` in `external-secrets` namespace

**Bitwarden-managed secrets** (via External Secrets Operator):
- **Tailscale OAuth** - `operator-oauth` in `tailscale` namespace
- **Cloudflare API token** - `cloudflare-api-token` in `cert-manager` namespace (for Let's Encrypt)
- **Cloudflare API token** ("Homelab Terraform": DNS, tunnel and zone settings edit) - `cloudflare-credentials` in `opentofu` namespace, for the `cloudflare` workspace. Distinct from cert-manager's DNS-only token

**Workstation credentials** (macOS keychain, read by `opentofu/oci-forwarder/env.sh`):
- **Tailscale OAuth client** - `auth_keys` scope, `tag:edge` only; mints the edge's tailnet key
- **Healthchecks.io API key** - the project's single read-write key, shared with node-health

**Cloudflare workstation recovery** - the same Homelab Terraform token in the macOS keychain, read by `opentofu/cloudflare/env.sh`. Use it only with the controller suspended (see `opentofu/recovery.md`).

**Talos secrets** (gitignored):
- `secrets.yaml` - Cluster PKI (`talosctl gen secrets`), read by `generate-configs.sh`
- `.env` - Tailscale auth key for Talos extension

## Gotchas

- **Check upstream chart values first**: Before adding configuration to an app's `values.yaml`, always run `helm show values <repo>/<chart>` to verify the correct parameter names. Different charts use different conventions (e.g., `extraVolumes` vs `additionalVolumes` vs `volumes`). Don't assume parameter names.
- **Node reboots with Longhorn**: NEVER use `talosctl reboot` directly on nodes with Longhorn volumes. Always use `talos/scripts/safe-reboot-node.sh` which drains the node and waits for volumes to detach. Direct reboots cause filesystem corruption. See `talos/README.md` for details.
- **Longhorn volumes: replicated, or pinned**: a single-replica volume in use on a node other than its replica's holds Longhorn's instance-manager PDB and hangs every drain - tuppr Talos upgrades included. So every class keeps 2 replicas with `best-effort` locality, and workloads run on any node: pin one only for hardware a single node has (beelink's iGPU, a USB drive). Pick the class by what the data is. See "The rule" in `kubernetes/infra/longhorn/README.md`.
- **Metrics-server TLS**: Uses `--kubelet-insecure-tls` because kubelet certs don't include Tailscale IP SANs
- **Chart.lock files**: ArgoCD is the only app with a Chart.lock. All other apps don't need one because ArgoCD runs `helm dependency build` at sync time. Don't suggest adding Chart.lock to apps.
- **Chart tarballs (.tgz)**: The `charts/` subdirectories contain `.tgz` files from `helm dependency build`. These are gitignored - don't suggest cleaning them up or committing them.
- **Stale .tgz files make local renders lie**: those vendored tarballs are not refreshed automatically, so `helm template` locally can disagree with what ArgoCD renders - ArgoCD resolves dependencies fresh at sync time. This has produced three separate wrong conclusions: a `local-storage` edit that appeared not to apply, a `volsync` chart that appeared broken, and a vendored `longhorn-1.11.1` masking a flag that only exists in the `1.13.0` required by Chart.yaml. Run `helm dependency update` (not `build`) in the app directory before trusting any local render, especially after editing a `file://` chart or bumping a dependency version.
- **`helm template` hides `crds/`**: Helm omits a chart's `crds/` directory unless `--include-crds` is passed; ArgoCD always includes it. So a chart can be shipping CRDs that a local render shows as zero - which is how two apps ended up both owning the Traefik CRDs and self-healing against each other ~130 times in two hours. Always render with `--include-crds` before concluding an app does or doesn't manage a CRD. Set `skipCrds: true` in an app's `values.yaml` when a companion chart should be the sole CRD owner.
- **DaemonSet retry backoff**: After fixing a failing DaemonSet, may need `kubectl rollout restart` to clear backoff
- **Tailscale proxy pods**: Named `ts-<service>-<hash>-0` in the `tailscale` namespace
