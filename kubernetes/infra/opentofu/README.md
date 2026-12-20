# OpenTofu

Plans and applies the OpenTofu workspaces under
[`opentofu/`](../../../opentofu/) from the cluster, the way Argo CD applies
`kubernetes/`.

## Components

| Component | Role |
|---|---|
| **tofu-controller** | Reconciles each `Terraform` object: starts a runner pod that runs `tofu plan` and, when the plan has changes, `tofu apply` |
| **source-controller** | Fetches the repo (narrowed to `opentofu/`) and serves it to tofu-controller as a tarball. The only Flux component installed; Argo CD does the rest of Flux's job |
| **branch planner** | Plans each PR that changes a workspace and posts the plan as a PR comment |

All three run in the `opentofu` namespace, alongside the `Terraform` objects,
their runner pods and their state.

## How a change flows

1. **PR:** the branch planner sees a PR that changes files under a workspace's
   path, plans it in the cluster against the live state, and comments the plan
   on the PR. Commenting `!replan` reruns it.
2. **Merge:** within a minute source-controller picks up the new commit, and
   tofu-controller plans and applies (`approvePlan: auto`).
3. **Drift:** every workspace re-plans every hour and applies any difference,
   so changes made outside OpenTofu are reverted.

A failed run changes nothing beyond what OpenTofu itself applied before
failing, retries with backoff (1m doubling to 1h), and fires the **OpenTofu
Workspace Failing** alert in SigNoz.

Commits that change nothing under `opentofu/` produce the same artifact, so
they don't trigger a run.

## State

Each workspace's state is a Secret in this namespace, `tfstate-default-<name>`,
locked by a Lease: tofu-controller's default Kubernetes backend. Talos encrypts
Secrets at rest, and the daily etcd snapshot copies them to Garage, so a
cluster restore brings the state back without OpenTofu.

Workspaces therefore have no `backend` block; tofu-controller supplies one.

Deleting the `opentofu` namespace deletes every workspace's state. Deleting a
`Terraform` object does not destroy anything it created
(`destroyResourcesOnDeletion: false`).

To read a workspace's state from a workstation:

```bash
kubectl -n opentofu get secret tfstate-default-<name> -o jsonpath='{.data.tfstate}' \
  | base64 -d | gunzip | jq .
```

## Adding a workspace

1. Put the module under `opentofu/<name>/`, with no `backend` block.
2. Add it to `workspaces` in `values.yaml`:

   ```yaml
   workspaces:
     - name: <name>
       path: ./opentofu/<name>
       spec:          # optional: merged over workspaceDefaults
         vars:
           - name: example
             value: something
   ```

3. Credentials go in through the runner pod, from Secrets in this namespace
   (add them to `bitwarden-secret` in `values.yaml`):

   ```yaml
       spec:
         runnerPodTemplate:
           spec:
             envFrom:
               - secretRef:
                   name: <name>-credentials
   ```

`spec` accepts any field of the
[Terraform object](https://flux-iac.github.io/tofu-controller/References/terraform/),
for example `writeOutputsToSecret` to publish outputs for other apps.

## Branch planner

The branch planner authenticates as the **bafulton-homelab-opentofu** GitHub
App, installed on this repository only, with **Pull requests: read and write**
(plus the mandatory **Metadata: read**). The App ID and installation ID are
literals in `values.yaml`; the private key is the Bitwarden secret
`opentofu-github-app-private-key`.

Only branches pushed to this repository are planned. A PR from a fork has no
branch here, so its code never runs with this cluster's credentials. A plan
runs the PR's code with the workspace's real credentials, so anyone with write
access to the repository can run code with those credentials.

Plan-only copies of the workspaces (labeled
`infra.weave.works/branch-planner: "true"`) live in this namespace while the
PR is open. They are excluded from the alert.

## Alerting

tofu-controller exports no condition metrics, so kube-state-metrics publishes
`gotk_resource_info` for each `Terraform` and `GitRepository` object, with
labels `name`, `exported_namespace`, `ready` and `branch_planner` (see
[its values](../kube-state-metrics/values.yaml)). The alert fires when any
non-branch-planner object here reports `ready="False"`.

To test the alert end to end, add a throwaway workspace whose plan fails, for
example a `terraform_data` resource with a `lifecycle` precondition that is
always false. The alert fires within a few minutes of the plan failing, and
resolves once the workspace plans cleanly or is removed.

## Troubleshooting

```bash
kubectl -n opentofu get terraform,gitrepository     # Ready status and message
kubectl -n opentofu describe terraform <name>       # full conditions and events
kubectl -n opentofu get cm tfplan-default-<name> -o jsonpath='{.data.tfplan}'  # last plan
kubectl -n opentofu logs deploy/opentofu-tofu-controller
```

Runner pods are named `<name>-tf-runner` and are removed after each run.
