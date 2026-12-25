# priority-classes

Cluster-wide PriorityClasses. A pod's priority decides two things: the order
in which pending pods are scheduled, and which pods the scheduler may evict
(preempt) to make room for a higher-priority pod that doesn't fit.

| Class | Value | Used by |
|---|---|---|
| `system-node-critical`, `system-cluster-critical` | 2000001000, 2000000000 | Built in: Cilium, metrics-server, tuppr, the NVIDIA device plugin |
| `longhorn-critical` | 1000000000 | Longhorn's own components (created by the Longhorn chart) |
| `node-agent` | 1000000 | Per-node agents: node-exporter, smartctl-exporter, goldpinger, node-health, the SigNoz agent |
| `node-bound` | 500000 | Workloads that can run only on one node's hardware: family storage's drive consumers and each site's tailnet file-sharing proxy, which serves from that node ([apps/family-storage](../../apps/family-storage/README.md)) |
| `research-compute` | 100000 | The Slurm cluster ([apps/slurm](../../apps/slurm/README.md)) |
| (none) | 0 | Everything else |

## How the research node uses them

The research node is an ordinary worker: any workload can run there. Slurm
pins its pods to it with a `nodeSelector` and runs at `research-compute`.
When the Slurm worker scales up for a job, it needs nearly the whole node, so
the scheduler preempts the ordinary (priority 0) pods there. Each gets its
own termination grace period, and its controller recreates it on another
node. The per-node agents sit above `research-compute`, so they stay, and so
do `node-bound` workloads, which have no other node to go to. Their requests
come out of the worker's budget, so check `kubectl describe node research`
against the worker's size after adding one.

A new per-node DaemonSet should use `node-agent`. A workload pinned to one
node's hardware (a drive, a USB device) uses `node-bound`. An ordinary
workload needs no class.

## Changing a class

A PriorityClass's `value` can't be changed in place, and a pod naming a
missing class is rejected. To change a value, add a class under a new name,
move its users to it, then remove the old one by hand: Argo CD never prunes
these (`syncPolicy.prune: false`).
