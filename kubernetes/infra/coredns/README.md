# Tailnet split DNS

This CoreDNS deployment is exposed as `cluster-dns.catfish-mountain.ts.net` through
a Tailscale LoadBalancer Service. The [Tailscale workspace](../../../opentofu/tailscale/)
uses its tailnet IPv4 address as the restricted nameserver for
`catfish-mountain.com`. This deployment is separate
from Kubernetes' built-in `kube-dns` service.

Explicit administrative records (`argocd`, `longhorn`, `garage`, `signoz`,
`goldpinger`, `traefik-admin`, `traefik-apps`) point to `cluster-admin`. The zone
apex and wildcard point to `cluster-apps`. These are two shared proxy identities;
each application remains an ordinary Kubernetes backend.

The private SMB names bypass both web proxies. `storage` selects the default
site (home). `storage-home` and `storage-university` always select one site.
All three use the existing Samba proxies with `tag:k8s-archive`. These are
private A records only. Keep the default pointed at a single site and
coordinate a change with writers after checking replication. DNS changes
do not move an open SMB session.

The hourly split DNS check and the generator share [the proxy mapping](../cluster-maintenance/files/split-dns.json).
Update that mapping when adding names or moving a name to another proxy.
The check compares the deployed zone against the tagged Services, including
missing, duplicate, unexpected and misdirected A records.

Run `./scripts/update-ingress-dns.py --check` from the repository root to verify
that the committed records match the current Tailscale Service addresses. When a
proxy identity changes, regenerate the values with the helper, review the diff,
and sync CoreDNS through GitOps. The helper validates Service identity, tag and
address and only edits the local values file. Explicit A records avoid client
portability problems with [CNAMEs into MagicDNS](https://github.com/tailscale/tailscale/issues/7650).

DNS is not authorization. The admin proxy has only `tag:k8s-admin` and accepts
TCP 443 from `autogroup:admin`; ordinary LAN clients cannot use the apps VIP
with an admin hostname. The DNS proxy retains `tag:k8s`, with TCP/UDP 53 grants
for `group:role-household` and cluster nodes. It does not acquire the admin tag. Keep
the DNS proxy's identity and exposure separate from the admin proxy.

## Proxy PodSecurity

Operator proxy pods run in namespace `tailscale`, which requires privileged
PodSecurity for interface/sysctl/forwarding setup. This existing namespace setting
is retained:

```sh
kubectl label namespace tailscale pod-security.kubernetes.io/enforce=privileged --overwrite
```

## Verification

From a Tailscale client, resolve each dashboard and confirm its final address is
the **admin** proxy, then test authorized/unauthorized connections separately.
Check DNS over both UDP and TCP 53. Verify public `argocd-webhook` resolution and
GitHub delivery remain functional; external DNS is managed by Cloudflare.
