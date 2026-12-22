# slurm-operator

[Slinky](https://slinky.schedmd.com/)'s operator. It turns the Slurm cluster
resources in `kubernetes/apps/slurm` (Controller, LoginSet, NodeSet,
Accounting) into slurmctld, login and slurmd pods on the research worker.

- **CRDs** are owned by `kubernetes/infra/slurm-operator-crds`, never pruned:
  deleting a CRD deletes every Slurm resource of that kind.
- **Webhook certificate** comes from cert-manager through the chart's own
  Issuer and Certificate.
- **Upgrades:** Renovate bumps this chart, the CRDs chart, the
  `kubernetes/apps/slurm` cluster chart and the login and worker bases
  (`images/slurm`) in one PR. Merging it publishes both images.
  Update deployed tags separately after publication. Minor and patch
  updates automerge after CI; for a major, read Slinky's upgrade notes before
  merging: CRD changes ship in the CRDs chart.
