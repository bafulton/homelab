# Container Images

Images built from this repo and published to GHCR by
[`.github/workflows/build-images.yaml`](../.github/workflows/build-images.yaml).

| Image | Contents | Used by |
|-------|----------|---------|
| `homelab-toolbox` | alpine + `curl`, `jq`, `git`, `kubectl`, `iproute2` | node-health, signoz dashboard-sync, cluster-maintenance, subnet-route-steering |
| `btrbk` | alpine + `btrbk`, `btrfs-progs`, GNU `coreutils`, `python3` | family-storage (snapshot runner) |
| `collector` | alpine + `rsync`, OpenSSH client, `git`, `olcli` (with its git remote helper), `rclone` and `python3` | anticommute-backup (via charts/collector), overleaf-backup, google-drive-backup, google-takeout-backup |
| `samba` | alpine + `samba` (with the `fruit`, `streams_xattr` and `catia` modules) and its admin tools | family-storage (file sharing) |
| `nextcloud` | the official Nextcloud image + the PHP `smbclient` extension and the `user_oidc` app | nextcloud |
| `mdns-advertiser` | python + `zeroconf`, `kubernetes` + `advertiser.py` | mdns-advertiser |
| `geyser-standalone` | Java 25 JRE + a pinned Geyser Standalone build | minecraft-gateway |
| `game-ports` | python + `kubernetes` + `game_ports.py` | game-ports |
| `route-mtu` | static Go CNI plugin and installer | Cilium agent init container |
| `slurm-login` | Slinky login with rsync and scientific tools, without sssd startup | slurm (login node) |
| `slurm-worker` | Slinky slurmd with the same scientific tools, without sssd startup | slurm (compute node) |
| `slurm-controller` | Slinky slurmctld with the PMIx library its MPI plugins load, without sssd startup | slurm (controller) |

## Slurm images

Both images share [one Dockerfile](slurm/Dockerfile) and `slurm/VERSION`.
Changing that directory builds both roles in CI. To test locally from the repo root:

```sh
docker build --build-arg ROLE=login -t slurm-login:test images/slurm
docker build --build-arg ROLE=worker -t slurm-worker:test images/slurm
docker build --build-arg ROLE=controller -t slurm-controller:test images/slurm
```

Use the system Python for the bundled NumPy and SciPy. For isolated projects
install dependencies with uv or use `python3 -m venv --system-site-packages .venv`
to include the bundled packages.

The bundled tools are on PATH without loading a module. Environment Modules
provides `module avail` and `module use ~/modulefiles` for personal modules.
Use a login shell for batch scripts so the command is available even with
a clean submission environment.

Jobs start with one OpenMP, OpenBLAS and MKL thread per process (see
[Threads and parallelism](../kubernetes/apps/slurm/README.md#threads-and-parallelism)).
A threaded job sets its own count:

```bash
#!/bin/bash -l
#SBATCH --cpus-per-task=8
export OMP_NUM_THREADS=$SLURM_CPUS_PER_TASK OPENBLAS_NUM_THREADS=$SLURM_CPUS_PER_TASK
srun python3 simulation.py
```

On the login node, `interact` opens a session on a worker that survives
disconnects; it comes from the Slurm chart (see
[the Slurm README](../kubernetes/apps/slurm/README.md#compute)).

`jupyterlab`, run inside an `interact` shell, starts the bundled JupyterLab
on the worker and prints the `ssh -L` tunnel to run on a laptop. JupyterLab
lives in `/opt/jupyterlab` over the system NumPy and SciPy; a project venv
becomes a kernel with `python -m ipykernel install --user --name my-project`
after installing `ipykernel` into it.

The `single-threaded` module sets the same one-thread default in a login
shell, for running code on the login node.

On the first of each month at 06:17 UTC the version bot bumps the shared
patch version on main. The normal release workflow pulls the bases again and
builds both images without Docker layer cache so Ubuntu packages refresh.
CI checks the image release series
against the cluster chart. Review chart and base updates together.

Renovate groups the custom image tags once both are in the chart. Merge
deployment PRs manually when maintenance is safe for running jobs.

Publish both tags and verify anonymous pulls before updating the Slurm chart.
The worker package needs public visibility on its first release.

## Why These Exist

These workloads used to run a generic base image and install their dependencies
at container start (`apk add curl jq`, `pip install zeroconf ...`). That makes
every pod boot depend on Alpine's CDN or PyPI being reachable, and resolves
versions at runtime where failures land in the cluster instead of in CI.

Both failure modes already happened:

- **node-health** died with `DNS: transient error` → `curl (no such package)`,
  silently stopping the thing that reports whether a node is alive.
- **mdns-advertiser** OOM-looped ~300 times after Renovate bumped its base image
  to `python:3.15-alpine`: PyYAML ships no cp315 musl wheel, so pip compiled it
  from source inside a 128Mi limit, taking every `.local` record down with it.

Baking the dependencies moves both classes of failure to build time, where a bad
bump fails a red CI check rather than production.

## Versioning

Each image directory holds a `VERSION` file. The workflow tags the build
`:<VERSION>` plus `:sha-<commit>`, and Renovate tracks the semver tag in the
consuming `values.yaml`. **Bump `VERSION` whenever you change a Dockerfile or
its scripts** — otherwise the new build overwrites an existing tag and nodes
with `imagePullPolicy: IfNotPresent` keep serving the cached layer while a
freshly provisioned node pulls different content under that same tag.

A guard step in the workflow enforces this: if anything under `images/<name>/`
changes without `images/<name>/VERSION` changing, the build fails. That matters
because `renovate.json` automerges minor and patch updates once CI is green, and
a base-image bump edits the Dockerfile without touching `VERSION` — so the guard
is what turns that into a red check you have to resolve deliberately.

Renovate cannot edit `VERSION`, so `bump-image-versions.yaml` does it: on a
`renovate/*` PR that changes an image without bumping it, the workflow pushes a
patch bump to the PR branch, and CI re-runs with the guard satisfied. It pushes
with the `VERSION_BUMP_TOKEN` secret (a pushed `GITHUB_TOKEN` commit would not
re-trigger CI) as `homelab-version-bot`, which `renovate.json` lists under
`gitIgnoredAuthors` so Renovate keeps rebasing the PR. Once the bump makes CI
green, image PRs automerge like any other minor or patch update.

Pinned versions in `ARG <NAME>_VERSION=` lines are tracked by a `customManager`
in `renovate.json`, keyed off the `# renovate: datasource=... depName=...`
comment directly above each one. Keep that comment attached or the pin silently
stops receiving updates. `geyser-standalone` is the exception: Geyser isn't in
any registry Renovate knows, so its own customManager and a custom datasource
read GeyserMC's build API, and update `GEYSER_RELEASE` and its `GEYSER_SHA256`
together.

The images are built for `linux/amd64` and `linux/arm64` (beelink is amd64;
rpi5 and ocifree are arm64).

## Package Visibility

Every package must be **public** in GHCR. New packages default to private even
from a public repo, so this is a manual step in each package's settings after
the first build; the symptom of missing it is `ImagePullBackOff` everywhere.

Public is the right default here: the repo is already public, so the images
disclose nothing new, and a private registry would need an `imagePullSecret` in
every consuming namespace. For core networking infra that means a pull
credential behind External Secrets behind the Bitwarden token — a cold-start
cycle where the advertiser can't pull its own image. Anonymous pulls have no
such ordering requirement, which also matters because rpi5 is re-provisioned by
reflashing its SD card.

Never bake a secret into these images, and never pass one as a build arg (they
persist in layers). Config belongs in ConfigMaps and Secrets at runtime.
