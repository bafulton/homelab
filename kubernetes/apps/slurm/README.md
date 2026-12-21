# Slurm

A small Slurm cluster on the research node, for multi-hour and multi-day
simulations. Researchers SSH to the login node and use the standard Slurm
tools (`sbatch`, `srun`, `squeue`, `scancel`).

## Login endpoint

The login node is `slurm.catfish-mountain.ts.net`, a Tailscale Service tagged
`tag:k8s-research` that forwards TCP 22 to the login pods' SSH port. Only
`group:role-researchers` (and administrators) can reach it; see
[the tailnet policy README](../../../opentofu/tailscale/README.md#research-access).

`slurm.fultonhuffman.com` names the same proxy on the tailnet through
[research-dns](../../infra/research-dns/README.md), which publishes this
Service's Tailscale IPv4 address. The Service lives in this chart, separate
from the Slurm chart's own login Service, so its tailnet device and address
stay the same across Slurm upgrades. Recreating it (renaming it, or deleting
the namespace) creates a new device: update the research-dns record to match.

Its selector targets the `slurm-login-main` LoginSet, the Slurm chart's
`loginsets.main`. Keep `login.loginSetName` in `values.yaml` matching that key.

Researchers can also connect by the MagicDNS name directly, for example with:

```sshconfig
Host slurm slurm.fultonhuffman.com
    HostName slurm.catfish-mountain.ts.net
```

## Storage

The research node's volumes (home, results, controller state and scratch),
what is backed up and how scratch is cleaned up are described in
[docs/research-node-storage.md](../../../docs/research-node-storage.md).
