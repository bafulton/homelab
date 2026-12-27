# Research split DNS

A CoreDNS that answers for exactly `anticommute.fultonhuffman.com`, the Slurm
login, and refuses every other query. It is exposed as the `research-dns`
tailnet device through a Tailscale LoadBalancer Service tagged
`tag:k8s-research-dns`.

The shared `cluster-dns` resolver serves every `catfish-mountain.com` name and
forwards everything else to public resolvers. A dedicated resolver lets
researchers look up the Slurm name without being granted that. The
[tailnet policy](../../../opentofu/tailscale/README.md) gives
`group:role-researchers` TCP/UDP 53 to this tag only; administrators reach it
through their operations grant.

## Record

The zone apex is an A record for the Tailscale IPv4 address of the Slurm login
proxy, the `anticommute` tailnet device (`tag:k8s-research`). It is an A record
rather than a CNAME because clients resolve [CNAMEs into MagicDNS](https://github.com/tailscale/tailscale/issues/7650)
inconsistently.

The address comes from the `slurm/slurm-login-tailscale` Service's status
(`kubectl -n slurm get svc slurm-login-tailscale -o jsonpath='{.status.loadBalancer.ingress[*].ip}'`).
To change it, edit the A record in `values.yaml`, bump the serial, and commit.

The proxy keeps its address while its Service exists, including across pod
restarts and a change of its tailnet hostname. Recreating the Service creates a
new tailnet device with a new address, so update the record whenever that
happens. The hourly split DNS check in cluster-maintenance fires the Split DNS
Zone Stale alert when the record no longer matches.

## Tailnet DNS setting

The [`opentofu/tailscale`](../../../opentofu/tailscale/README.md) workspace
restricts a custom nameserver to the domain `anticommute.fultonhuffman.com` and
sets it to this proxy's Tailscale IPv4 address, read from the `research-dns`
device on every run, so it follows the proxy if the Service is recreated.

## Verification

From a household device and from a researcher device:

```sh
dig +short anticommute.fultonhuffman.com          # the login proxy's 100.x address
dig +tcp +short anticommute.fultonhuffman.com     # same, over TCP
dig +short games.fultonhuffman.com                # public answer, unchanged
ssh anticommute.fultonhuffman.com
```

From an administrator device, the resolver refuses any other name:

```sh
dig @"$(tailscale ip -4 research-dns)" argocd.catfish-mountain.com   # REFUSED
```
