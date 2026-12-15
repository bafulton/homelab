# Research split DNS

A CoreDNS that answers for exactly `slurm.fultonhuffman.com` and refuses every
other query. It is exposed as `research-dns.catfish-mountain.ts.net` through a
Tailscale LoadBalancer Service tagged `tag:k8s-research-dns`.

The shared `cluster-dns` resolver serves every `catfish-mountain.com` name and
forwards everything else to public resolvers. A dedicated resolver lets
researchers look up the Slurm name without being granted that. The
[tailnet policy](../../../tailscale/policy.hujson) gives `group:household` and
`group:researchers` TCP/UDP 53 to this tag only.

## Record

The zone apex is an A record for the Tailscale IPv4 address of the Slurm login
proxy, `slurm.catfish-mountain.ts.net` (`tag:k8s-research`). It is an A record
rather than a CNAME because clients resolve [CNAMEs into MagicDNS](https://github.com/tailscale/tailscale/issues/7650)
inconsistently.

To set it, read the address from the login Service's status, add it to the zone
in `values.yaml`, bump the serial, and commit:

```text
        @       60 IN A 100.x.y.z
```

The proxy keeps its address while its Service exists, including across pod
restarts. Recreating the Service creates a new tailnet device with a new
address, so update the record whenever that happens.

## Tailnet DNS setting

In [Admin Console → DNS](https://login.tailscale.com/admin/dns), add a custom
nameserver set to this proxy's Tailscale IPv4 address and restrict it to the
domain `slurm.fultonhuffman.com`. Leave every other DNS setting unchanged.

## Verification

From a household device and from a researcher device:

```sh
dig +short slurm.fultonhuffman.com                # the login proxy's 100.x address
dig +tcp +short slurm.fultonhuffman.com           # same, over TCP
dig +short games.fultonhuffman.com                # public answer, unchanged
dig @research-dns.catfish-mountain.ts.net argocd.catfish-mountain.com   # REFUSED
ssh slurm.fultonhuffman.com
```
