# slurm-operator

[Slinky](https://slinky.schedmd.com/)'s operator. It turns the Slurm cluster
resources in `kubernetes/apps/slurm` (Controller, LoginSet, NodeSet,
Accounting) into slurmctld, login and slurmd pods on the research worker.

- **CRDs** are owned by `kubernetes/infra/slurm-operator-crds`, never pruned:
  deleting a CRD deletes every Slurm resource of that kind.
- **Webhook certificate** comes from cert-manager through the chart's own
  Issuer and Certificate.
- **Upgrades:** bump both apps' `slurm-operator` chart version together, and
  read Slinky's upgrade notes first: CRD changes ship in the CRDs chart.
