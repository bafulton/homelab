# Slurm

A small Slurm cluster on the research node, for multi-hour and multi-day
simulations. Researchers SSH to the login node and use the standard Slurm
tools (`sbatch`, `srun`, `squeue`, `scancel`, `sacct`).

The Slurm cluster is named `anticommute` (`ClusterName`, and the cluster in
`sacct` and `sacctmgr`).

Slinky's [slurm-operator](../../infra/slurm-operator/README.md) turns the
resources this chart's `slurm` dependency renders into pods. Everything here
runs on `research`, pinned there by `nodeSelector`:

| Component | What it is |
|---|---|
| `slurm-controller` | slurmctld, the scheduler. State on `slurm-state` |
| `slurm-worker-gpu` | One slurmd with the GPU and [scientific tools](../../../images/README.md#slurm-images). Scaled to zero while idle |
| `slurm-login-main` | SSH, Slurm clients and the same scientific tools as the worker |
| `slurm-accounting` + `slurm-mariadb` | slurmdbd and its database: job history for `sacct` |
| `slurm-restapi` | slurmrestd, which the operator talks to |

## Compute

One Slurm node, partition `main` (the default, no time limit):

- **16 CPUs.** The slurmd container has no CPU limit, so Slurm offers every
  CPU thread. Its 13-CPU request is what the node has left after the pods
  that stay while the worker runs (node agents, Longhorn, the Slurm control
  plane), with room for one of them to roll over.
- **25.5 GiB for jobs.** The container's memory request and limit are 26 GiB.
  Slurm offers jobs 25.5 GiB of it (`RealMemory=26112` in the NodeSet's
  `extraConf`) and leaves the rest to slurmd and slurmstepd, so a job asking
  for more is rejected at submission rather than killed at the container's
  limit. A job that doesn't ask for memory gets 1 GiB per CPU.

Adding a pod to research that runs at or above `research-compute` (a node
agent, say) takes from that headroom: check that the worker still fits
(`kubectl describe node research`, "Allocated resources") and lower its
requests if not.
- **1 GPU**, a Quadro P400 (Pascal, 2 GiB): enough for light CUDA work,
  too small for most deep learning (`--gres=gpu:1`). cgroups confine every job to what it was
  allocated, so a job that didn't ask for the GPU can't open it.

### Threads and parallelism

Math libraries start with one thread per process. The worker's TaskProlog
(`files/task-prolog.sh`) sets `OMP_NUM_THREADS`, `OPENBLAS_NUM_THREADS` and
`MKL_NUM_THREADS` to 1 in every task that doesn't already set them. A job
that runs one process per CPU (a multiprocessing pool, a job array,
`srun -n`) so never starts a thread per CPU in each process; 16 processes of
16 BLAS threads each run more than ten times slower here. A threaded job
sets its own, for example `export OMP_NUM_THREADS=$SLURM_CPUS_PER_TASK`.

The 16 CPUs are 8 cores with two hardware threads each (i7-7820X, 11 MiB
L3), and memory bandwidth runs out before cores do. Memory-heavy NumPy work
stops scaling at about 4 processes and slows past 8; compute-bound work
scales to about 8. Measure a short run at 4, 8 and 16 before asking for all
16 CPUs.

A job asking for more than is free waits in the queue (`squeue` shows
`Resources`). One asking for more than the node has (CPUs, memory or GPUs)
is rejected at submission, whether or not the worker is running.

### A first job

```bash
#!/bin/bash -l
#SBATCH --job-name=test
#SBATCH --cpus-per-task=4
#SBATCH --mem=8G
#SBATCH --output=%x-%j.out

mkdir -p /research/results/my-project/$SLURM_JOB_ID
cd /research/results/my-project/$SLURM_JOB_ID
python3 ~/my-project/simulation.py
```

`sbatch my-job.sh` submits it, `squeue` shows it, `scancel <jobid>` stops it
and `sacct` lists finished jobs. The first job after an idle spell waits a few
minutes for the worker to start (see [Cold start](#autoscaling)). The
bundled tools and Python setup are in
[the image README](../../../images/README.md#slurm-images).

For an interactive shell on the worker, run `interact`. It asks for 4 CPUs,
8 GiB and 4 hours unless told otherwise (`interact -c 8 -m 16G -t 8:00:00 -g`;
`-g` adds the GPU) and passes any other option to `sbatch`.

The session keeps running when the connection drops or the login pod
restarts. `interact` submits a batch job named `interact` whose script runs a
tmux server on the worker, then attaches to it through an overlapping
`srun --pty` step. Running `interact` again rejoins the open session, and
`interact -j <jobid>` picks one when there are several. The login notice
lists the researcher's running and waiting jobs (`squeue --me`), with the
command that rejoins each `interact` session, and `interact -l` lists just
the sessions. Ctrl-b d detaches, and Ctrl-b c opens another shell.
The job ends, freeing the worker, when the last shell exits or at the time
limit. It is submitted with `--no-requeue`, so a worker failure ends it
rather than starting an empty session. Job output goes to
`~/.cache/interact/<jobid>.log`.

A job placed on `gpu-0` while the worker is scaled to zero keeps the
address of the worker's previous pod, so no `srun` step can reach it (Slurm
26.11's `SlurmctldParameters=dynamic_node_dns` resolves the node name
instead). The batch script itself still runs, since slurmctld starts it.
When a session `interact` just submitted can't take steps, it cancels it and
submits a new one, which gets the running worker's address. When it can't
reach a session it is rejoining, it prints srun's error and the `scancel`
that ends it.

`interact` and the login notice are in `files/` and reach the running login
pod through its ConfigMap directory mount, so changing them doesn't restart
it.

### JupyterLab

JupyterLab runs inside an interactive session, so notebooks get exactly the
CPUs, memory and GPU the session asked for. In `tmux` on the login node:

```bash
interact -c 8 -m 16G -t 8:00:00   # add -g for the GPU
jupyterlab
```

`jupyterlab` picks a free port in 8800-8899 on the worker and prints two
lines: an `ssh -N -L 8888:<worker>:<port> ...` command to run on the laptop,
and the `http://localhost:8888/lab?token=...` address to open there. The
tunnel goes laptop → login node → worker; the worker admits the login node on
that port range and nothing else. Kernels get one math-library thread per
session CPU instead of the TaskProlog's one. Ctrl-C stops JupyterLab, and
exiting the shell frees the worker; until then the session holds it like any
other.

## Autoscaling

The worker runs only while there is work for it. Between jobs the research
node is an ordinary worker that any workload can use, and the worker takes it
back when a job arrives.

[KEDA](../../infra/keda/README.md) (`templates/autoscaling.yaml`) polls
slurmrestd every 30 seconds and counts the busy jobs in `main`:

- **running**, including a job whose node is still starting;
- **completing**, while slurmd cleans up after a job;
- **pending**, unless the job is held, waiting on a dependency or a start
  time (`--begin`), or over an account, QOS or partition limit
  (`PartitionConfig`, for example): jobs a worker wouldn't start.

When any count is above zero, the NodeSet has one replica. When all have read
zero for 1,800 seconds (`autoscaling.idleSeconds`), it goes to zero; a job in
that time resets the wait. If the queue can't be read (slurmrestd down, an
unreadable response, an expired token), KEDA holds the current replica count
rather than treating the silence as idle.

**Cold start.** A job submitted with no worker waits in the queue with reason
"Nodes required for job are DOWN, DRAINED or reserved for jobs in higher
priority partitions" while the worker starts. The worker pod
runs at the `research-compute` priority (all Slurm pods do; see
[priority-classes](../../infra/priority-classes/README.md)), so the scheduler
evicts whatever ordinary workloads are on the node to fit it. The job starts
once they have shut down, within their termination grace periods, and slurmd
has registered.

**Scale-down.** The operator drains `gpu-0` and waits for it to be idle
before deleting the pod. `pruneSlurmNodeRecords: Never` keeps `gpu-0`
defined while there are zero replicas, so a job asking for more than the node
has is still rejected at submission.

**Powered down between jobs.** Once the NodeSet is at zero and the pod is
gone, the `slurm-power-down` CronJob (`templates/power-down.yaml`, every two
minutes) marks `gpu-0` powered down through slurmrestd and clears the
operator's DOWN, leaving it `idle~` in `sinfo`. slurmctld then stops pinging
the last worker pod's address, which Kubernetes can give to another pod (the
pings would show up as Network Policy Drops). A job submitted now is
allocated to `gpu-0` at once and waits in CONFIGURING; KEDA counts it as
running and starts the worker, and the job starts when slurmd registers.
Slurm's suspend and resume programs are no-ops, since KEDA does the real
work.

A worker whose slurmd registered just before the record was powered down
never registers again, and a job allocated to it would wait in CONFIGURING
for good. If a job waits on a powered-down `gpu-0` while a worker has been
ready for five minutes (`powerDown.stuckSeconds`), the CronJob replaces the
worker, and the new slurmd registers. It rechecks Slurm and deletes only
the single ready pod it inspected. If the pod changed, Kubernetes rejects
the deletion and the next run checks again.

**Manual drains.** The CronJob cannot distinguish an operator drain from
an administrative drain. Before manually draining or marking `gpu-0` down,
set `powerDown.suspend: true` in `values.yaml`, sync through Argo CD, and
wait for any active `slurm-power-down` Job to finish. Suspension only stops
new runs. Restore `false` when it is safe to clear DOWN and DRAIN again.

KEDA owns the NodeSet's replica count: `values.yaml` sets none, and Argo CD
ignores `/spec/replicas`. Its JWT for slurmrestd is a slurm-operator `Token`
for `nobody`, rotated daily into the `slurm-token-keda` Secret.

To see what KEDA sees:

```sh
kubectl -n slurm get scaledobject slurm-worker-gpu   # READY, ACTIVE, FALLBACK
kubectl -n slurm get nodeset slurm-worker-gpu        # DESIRED, IDLE, ALLOCATED
```

## Login endpoint

The login node is for editing, compiling, setting up environments and
submitting jobs. Computations go through `sbatch` or `srun`: the login pod has
a 3 GiB memory limit shared by every connected researcher's shells, editors
and VS Code Remote servers, and the scheduler can't see the CPU it uses. A
test of a few seconds is fine; anything longer belongs on the worker.

The login node is `anticommute.fultonhuffman.com`:

```sh
ssh <username>@anticommute.fultonhuffman.com
```

The name is a public DNS record for the login's tailnet address, so it
resolves anywhere but connects only from the tailnet. It is the
`slurm-login-tailscale` Service, the `anticommute` tailnet device tagged
`tag:k8s-research`, which forwards TCP 22 to the login pods' SSH port. Only
`group:role-researchers` (and administrators) can reach it; see
[the tailnet policy README](../../../opentofu/tailscale/README.md#research-access).
The record follows the device's address on its own.

The Service lives in this chart, separate from the Slurm chart's own login
Service, so its tailnet device and address stay the same across Slurm
upgrades. Recreating it (renaming the Service, or deleting the namespace)
creates a new device with a new address, which the DNS record picks up within
about two hours (the tailscale and cloudflare workspaces' hourly runs).

Its selector targets the `slurm-login-main` LoginSet, the Slurm chart's
`loginsets.main`. Keep `login.loginSetName` in `values.yaml` matching that key.

## Accounts and SSH

Researchers are the members of Pocket ID's `role-researchers` group. Their
username is their Pocket ID username, and their UID is the `uid` custom claim
(2001-2999, never reused); everyone's primary group is `role-researchers`
(GID 2000).

The [`slurm-accounts`](../../../opentofu/slurm-accounts/README.md) OpenTofu
workspace writes the accounts into the `slurm-accounts` Secret every 15
minutes; this chart owns the Secret and a Role that lets the workspace patch
only it. In the login pod, `files/apply-accounts.sh` applies it every 30
seconds:

- **`/etc/passwd`, `/etc/group` and `/etc/shadow`** get one entry per
  researcher (shadow's is `*`: no password, but not locked, which PAM's
  account check needs). Only lines of the expected shape are applied, so the
  Secret can never change a system account. A researcher whose username or UID the image already uses (`slurm`,
  say) is skipped and logged, and never joins `slurm-login`: the name would
  resolve to the system account.
- **Home directories** are created once (`/home/<username>`, mode 700) and
  never touched after.
- **Keys:** sshd reads the researcher's own `~/.ssh/authorized_keys`, then the
  starter key from their Pocket ID `ssh_keys` claim, which the sync keeps in
  `/etc/ssh/homelab-authorized-keys/` (root-owned, outside the home). Add
  someone with a starter key; they add their own keys from there.
- **Revocation:** sshd only admits the `slurm-login` group, the *enabled*
  researchers. Disabling someone in Pocket ID, or removing them from
  `role-researchers`, takes them out of it within about 15 minutes, whatever
  keys their home directory still holds. A disabled account keeps its UID, so
  its files keep their owner. Sessions already open are not ended. Removing
  the last researcher takes one more step; see
  [Revocation](../../../opentofu/slurm-accounts/README.md#revocation).

The controller resolves researchers too. When a job is submitted from inside
another job, its token is signed by the worker's slurmd, which has no
accounts, so it carries no identity, and slurmctld looks the user up itself to
build the job's launch credential. An `accounts` sidecar in the controller pod
runs the same script with `ACCOUNTS_NSS_DIR`, writing only `passwd` and
`group` (the image's entries plus the researchers) every 30 seconds, and
slurmctld mounts them as its `/etc/passwd` and `/etc/group`.

The Slinky images also start sssd, for directory-backed accounts. With no
directory, the controller, login and worker images (`images/slurm`) drop it,
and `files/no-sssd.conf` keeps it off in the login pod as well.

Compute pods need no accounts: Slurm hands each job its user's details
(`LaunchParameters=enable_nss_slurm`).

The SSH host keys are generated on the first start into `slurm-state`
(`files/10-homelab.sh`) and reused after that, so clients never see the host
key change. Passwords and root login are off.

## Storage

Paths are the same in the login and compute pods:

| Path | Volume | Backed up |
|---|---|---|
| `/home/<username>` | `research` volume, `home/` | daily, to the Backups drive's Anticommute folder |
| `/research/archive` | University SMB Archive, shared by all researchers | Syncthing and local snapshots |
| `/research/results` | `research` volume, `results/`, shared by `role-researchers` | daily, to the Backups drive's Anticommute folder |
| `/scratch` | NVMe scratch, `slurm/` | no |
| slurmctld state, MariaDB dump, SSH host keys | `slurm-state` volume | daily, to Garage |

**Archive access.** All Slurm researchers (GID 2000), including new members,
can read, change and delete files in Emilie's Archive. Review that grant
before onboarding another person. The same path is mounted on login and
in every GPU worker. It corresponds to Finder's `Archive/Archive`. Use scratch
for high-IO jobs and copy finished datasets to the archive. Deletions
replicate. The two Samba servers do not coordinate file locks.

The SMB CSI node plugin on research resolves
`family-storage-samba-university.family-storage.svc.cluster.local` when
staging the share with a dedicated account. Both pods mount only its
`Files` subdirectory. Jobs get neither the SMB password nor the backing
disk. Home is never a fallback. New mounts require working cluster DNS.
For mount failures inspect `kubectl describe pod -n slurm`, the research
SMB node plugin and the university Samba deployment. To detach, finish
jobs and remove the archive volume and mount from both pod templates.
The retained claim and PV do not own the files.

`/research/results` is group-writable with the setgid bit, so everything in it
belongs to `role-researchers`, and researchers' umask is 002 (set in
`/etc/login.defs` for `pam_umask`), so other researchers can edit it too. `/scratch` works like `/tmp`: anyone can create
a directory, only its owner can remove it.

The volume layout, scratch policy and backup scope are in
[docs/research-node-storage.md](../../../docs/research-node-storage.md).

## Backups

This app backs up the cluster's own state, not research data. Home
directories and results are backed up daily to the Anticommute folder of the
Backups drive by [anticommute-backup](../anticommute-backup/values.yaml) (see
[docs/research-node-storage.md](../../../docs/research-node-storage.md#backups)),
and `files/login-notice.sh` tells researchers so at every interactive login.

VolSync backs up `slurm-state` to Garage with restic, daily, keeping 3 daily
and 2 weekly snapshots:

| Time (UTC) | What |
|---|---|
| 06:30 | `slurm-mariadb-dump` writes `mariadb-dump/slurm_acct_db.sql.gz` |
| 06:45 | `slurm-state` backup (the live MariaDB files are skipped) |

The live database files are excluded (their directory holds a `CACHEDIR.TAG`),
because a copy taken mid-write may not restore. The dump is a consistent
snapshot. The mover runs as root to read directories owned by slurm, mysql
and root, which the namespace allows (`namespaceAnnotations` in
`values.yaml`). Its restic cache is on scratch. The "VolSync Backup Out Of Sync" alert fires when
a backup fails or falls behind.

To restore the database, load the dump into an empty MariaDB:

```sh
gunzip -c slurm_acct_db.sql.gz | kubectl -n slurm exec -i deploy/slurm-mariadb -- \
  sh -c 'mariadb -u slurm -p"$MARIADB_PASSWORD" slurm_acct_db'
```

## Maintenance and outages

Planned maintenance never stops a running job: it drains Slurm and waits.

- **Talos upgrades** of `research` run through tuppr's `talos-slurm` plan,
  and manual reboots through `talos/scripts/safe-reboot-node.sh`. Both cordon
  the node, which makes the slurm-operator drain `gpu-0`, then wait with no
  time limit for its jobs to finish before rebooting. See "Slurm node" in
  [the tuppr README](../../infra/tuppr/README.md#slurm-node).
- **Chart and config changes** that replace the worker pod wait the same
  way: the operator drains `gpu-0` and deletes the pod only once it is idle.
  A worker pod that is already unhealthy is replaced straight away.

While `gpu-0` drains, new jobs wait in the queue and start once it returns.
Researchers see why with `sinfo -R` and in their pending jobs' reason.

What a running job survives:

| Event | Batch jobs | `interact` sessions | Other interactive work (`ssh` shells, `srun --pty`, `salloc`) |
|---|---|---|---|
| Planned maintenance (above) | Run to completion first | Run to their time limit first; login restarts detach them | Login restarts end them |
| Laptop sleeps or disconnects | Keep running | Keep running; `interact` rejoins | End |
| Login pod restart | Keep running | Keep running; `interact` rejoins | End |
| slurmctld, slurmdbd or MariaDB restart | Keep running; `sacct` catches up | Keep running | Keep running |
| Control-plane or WAN outage | Keep running | Keep running over the tailnet if it still reaches research | Keep running over the tailnet if it still reaches research |
| research crashes or loses power, or the worker pod is killed | Requeued and rerun from the start | Lost | Lost |

The Slurm pods tolerate the node being unreachable or not ready, and
cluster-maintenance's out-of-service taint, with no time limit, so an outage
of any length leaves them running.

**Requeue.** Slurm's default `JobRequeue=1` applies: a batch job whose node
fails goes back in the queue and runs again from the beginning, under the
same job ID. A job that must not run twice (it appends to files, or isn't
idempotent) should be submitted with `--no-requeue`; it then ends as
`NODE_FAIL` instead. Long jobs should checkpoint, and write to a per-job
directory (`$SLURM_JOB_ID`) so a rerun can't mix its output with the first
attempt's.

**Resubmitting by hand.** `sacct` keeps every job's history:

```sh
sacct -j <jobid> --format=JobID,JobName,State,ExitCode,Start,End,NodeList
sbatch my-job.sh   # resubmit from your own copy of the script
```

The controller forgets a finished job after five minutes (`MinJobAge`), and
batch scripts are not stored in the accounting database, so keep your job
scripts. Within those five minutes, `scontrol requeue <jobid>` reruns a
failed batch job.

## Monitoring

SigNoz scrapes slurmctld's OpenMetrics (`MetricsType=metrics/openmetrics`,
`/metrics/jobs` and `/metrics/nodes` on port 6817) and alerts on:

| Alert | Fires when |
|---|---|
| Slurm Queue Stalled | Jobs pending with none running for 30 minutes: the worker can't start, or `gpu-0` was drained by hand |
| Slurm Job Lost To Node Failure | A job ended in `NODE_FAIL` |
| Slurm Jobs Stuck Completing | A job has been completing for 15 minutes |
| Slurm Controller Down | slurmctld not ready for 10 minutes |

`gpu-0` is normally powered down while the worker is scaled to zero,
so node states alone are not alerted on. Disk, memory and temperatures on
research come from node-exporter and smartctl-exporter like every node.

To read the metrics directly:

```sh
kubectl get --raw /api/v1/namespaces/slurm/services/slurm-controller:6817/proxy/metrics/jobs
```

## Network traffic

Every flow the cluster needs, declared by role with network-access in
`values.yaml`:

| From | To | Port |
|---|---|---|
| Tailscale proxy | login | 22 |
| login, compute, slurmdbd, slurmrestd, operator (`slinky`), SigNoz | slurmctld | 6817 |
| slurmctld, login (`srun` launches its steps) | slurmd | 6818 |
| slurmctld, login (`sacct`), slurmrestd | slurmdbd | 6819 |
| operator, KEDA operator (`keda`) | slurmrestd | 6820 |
| slurmdbd, dump job | MariaDB | 3306 |
| slurmctld, compute | login (interactive `srun`) | 60001-60100 |
| login (SSH tunnels to `jupyterlab`) | compute | 8800-8899 |
| login, compute | the internet (software and data) | 80, 443 |
| VolSync movers | Garage | 3900 |

The shell and jobs reach nothing else: no other workloads, the API server,
the LAN or the tailnet. The `internet` peer excludes those ranges.
