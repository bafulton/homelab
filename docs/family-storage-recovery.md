# Family storage recovery

Keep this page offline with the separate recovery passphrases. A copy lives
at the top level of each encrypted disk as RECOVERY.md. No passwords belong
on this page. The two drives share live files. Each has its own history.
An administrator with access to the cluster or unlocked disk can read both
users' files.

## Find an earlier copy on a Mac

1. Turn on Tailscale. In Finder press Command-K and enter
   `smb://storage.catfish-mountain.com`. Use your own SMB login.
   Emilie can select Archive, Clusters and Backups. Ben sees Backups.
   Backups are private and read-only. Open Archive → Files for live files.
   Clusters contains Anticommute and DEAC. Those folders do not by themselves
   establish a connection to an HPC account.
2. Open **Earlier Versions** on the same share. Pick the folder, then a
   timestamp in UTC. Copy the file to a local folder outside cloud sync.
   Open the local copy to check it. Restore it to a writable folder under
   a new name. For Backups, keep the local copy and check the export
   manifest before using it.
3. For the other history, close files and eject the shares first. Connect
   to `smb://storage-university.catfish-mountain.com`. The explicit home
   name is `smb://storage-home.catfish-mountain.com`. The default goes home.
   If a connection drops, reconnect and verify partial transfers before
   retrying. Keep the source. Avoid editing at both sites during an outage.
   Deletions replicate too. Save both versions of a conflict before merging.

## Read a detached disk without the cluster

Use a Linux computer with automount disabled and an independent destination.
If you suspect hardware damage, stop and preserve the original for imaging.
Never initialize, repair or reformat it. The home disk belongs to gmktec,
the university disk to research. Each has its own LUKS2 recovery passphrase
in the household's offline records. The SMB login cannot unlock the disk.

Identify the external partition by serial and LUKS type. Replace the example
device path below with the verified partition. Use an unused mapper name and
an empty mount directory. Enter the matching recovery key at the prompt.

```sh
lsblk -o NAME,SERIAL,SIZE,FSTYPE,UUID,MOUNTPOINTS
sudo cryptsetup open --readonly /dev/disk/by-id/REPLACE-WITH-PARTITION family-rescue
sudo mkdir -p /mnt/family-rescue
sudo mount -t btrfs -o ro,nologreplay,subvolid=5 /dev/mapper/family-rescue /mnt/family-rescue
sudo cat /mnt/family-rescue/.archive-identity
sudo ls /mnt/family-rescue/data /mnt/family-rescue/snapshots
```

Stop on any failure or identity mismatch. Read the current Archive in
`data/archive`, cluster folders in `data/hpc`, and private backups under
`data/backups/<user>`. Dated copies live under `snapshots/<same-relative-path>`.
Ignore hidden control files, staging, incoming data and `data/state`. Copy
selected files to the independent destination and verify them before use.
A read-only mount with log replay disabled can omit the most recent writes.
When finished, leave the mount directory, then run these in order.

```sh
sudo umount /mnt/family-rescue
sudo cryptsetup close family-rescue
```

References for [read-only unlock](https://man7.org/linux/man-pages/man8/cryptsetup-open.8.html)
and [Btrfs log replay](https://btrfs.readthedocs.io/en/latest/btrfs-man5.html).

## Return to service

Keep a questionable disk disconnected. For a healthy disk returning to its
original node, verify the device and guard state before using the repository's
`talos/scripts/recover-archive-drive.sh home` or `university`. That command
is for the **same replugged disk**. A blank replacement needs a new identity
and a controlled seed from a verified good copy. Keep writers stopped until
both copies match. Never mirror an empty directory over surviving data.
