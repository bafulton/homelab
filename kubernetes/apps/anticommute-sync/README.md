# anticommute-sync

Two-way sync of Emilie's working files on anticommute, the Slurm cluster on
the research node ([slurm](../slurm/README.md)), with the Anticommute folder
of her Clusters drive in Finder (family-storage drive `hpc-anticommute`). It uses
the shared [hpc-sync chart](../../../charts/hpc-sync/README.md), which covers
how runs work, the safety behavior and operations.

anticommute is reached the way any other cluster would be: SSH to the login
node as `emiliehuffman`, with a key limited to SFTP, through the same sshd,
group and key checks as every researcher. The runner dials the login's
in-cluster Service, and Slurm's login network rules admit it on TCP 22. The
drive side is the `svc-anticommutesync` share at the university site, on the
same machine.

Only the disposable `pilot` pair is configured: `~/hpc-sync-pilot` on
anticommute and `pilot/` in the drive. The real directories, exclusions and
deletion behavior are Emilie's to agree before they are added.
