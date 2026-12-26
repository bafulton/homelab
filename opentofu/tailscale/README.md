# Tailnet policy

The tailnet policy file and both split DNS routes (`catfish-mountain.com` and `slurm.fultonhuffman.com`),
applied from the cluster. The policy is
[`policy.hujson.tftpl`](policy.hujson.tftpl); its group members come from
Pocket ID. The admin console's policy editor is locked, and changes made
there or through the API are reverted within the hour.

| Resource | Manages |
|---|---|
| `tailscale_acl.policy` | The whole policy file |
| `tailscale_dns_split_nameservers.cluster` | `catfish-mountain.com` → the `cluster-dns` proxy’s tailnet IPv4 address, read from that device |
| `tailscale_dns_split_nameservers.research` | `slurm.fultonhuffman.com` → the `research-dns` proxy's tailnet IPv4 address, read from that device |

Every other DNS setting (MagicDNS, global
nameservers, search paths) stays as set in the admin console.

## Access model

People are authorized by group and endpoints are identified by tag. A tailnet
member in no group reaches only their own devices.

| Group | Members | Purpose |
| --- | --- | --- |
| `autogroup:admin` | the tailnet's admins and Owner | Operate the cluster |
| `group:role-household` | Pocket ID `role-household` | Household apps and one another's devices |
| `group:role-storage` | Pocket ID `role-storage` | SMB to family storage |
| `group:role-researchers` | Pocket ID `role-researchers` | SSH to the Slurm login node |

Administrators are Tailscale's own admin role, never a synced group, so admin
access works with Pocket ID down or on a new tailnet. Pocket ID's
`role-admins` grants application access only (see the
[Pocket ID README](../../kubernetes/infra/pocket-id/README.md#groups)); the
identity tests below check that it lists the same people. `app-*` groups never
reach network policy.

| Source | Destination | Permission |
| --- | --- | --- |
| every member | their own devices (`autogroup:self`) | all |
| `group:role-household` | `group:role-household` devices | all |
| `autogroup:admin` | `tag:k8s-admin` | TCP 443 |
| `autogroup:admin` | nodes, operator, CoreDNS's `tag:k8s`, edge, games, research proxies | operations access |
| `group:role-household` | `tag:k8s-apps` | TCP 80 |
| `group:role-household`, cluster nodes | CoreDNS's existing `tag:k8s` | TCP/UDP 53 |
| `group:role-researchers` | `tag:k8s-research` (Slurm login proxy) | TCP 22 |
| `group:role-storage` | `tag:k8s-archive` (family storage file servers) | TCP 445 |
| `group:role-researchers` | `tag:k8s-research-dns` | TCP/UDP 53 |
| `tag:edge` | `tag:k8s-apps` | TCP 8443 |
| `tag:edge` | `tag:k8s-games` | the forwarded game ports |

Tailscale SSH to nodes and the edge is `autogroup:admin` only.

Node and pod subnet grants, subnet route approvals and tag owners are static
and never depend on Pocket ID. The operator owns every proxy tag so it can
provision them; ownership grants it no access. Do not also tag a restricted
proxy `tag:k8s`: grants are additive, and the broader tag would bypass the
restriction.

`tag:edge` reaches only the apps gateway's TCP 8443 and the game ports. Private
DNS is convenience, not access control: only `autogroup:admin` has a grant to
`tag:k8s-admin`, so any other member has no path to the admin proxy whatever
names they resolve. Network access does not replace application authentication.

To give someone access, invite them to the tailnet as a member and add them to
the narrowest Pocket ID `role-*` group that fits. Their tailnet login must be
the email address on their Pocket ID account. A new member's access is exactly
their groups' grants, from the next run.

## Research access

Researchers get one network path into the cluster: ordinary OpenSSH on TCP 22 to
the Slurm login Service, exposed by the operator as
`slurm.catfish-mountain.ts.net` under `tag:k8s-research`. Slurm daemon ports,
Talos and Kubernetes APIs, dashboards, the household gateway and game servers
stay unreachable from that group, and there is no public SSH listener, tunnel or
edge forwarding. Tailnet grants stop at the proxy; isolating shell and job
traffic inside the cluster is a network-policy concern.

`slurm.fultonhuffman.com` is a private name for the same proxy:

- **Split DNS.** This module sends exactly `slurm.fultonhuffman.com` to the
  `research-dns.catfish-mountain.ts.net` device, a resolver that answers for
  that one name and refuses everything else (see
  [research-dns](../../kubernetes/infra/research-dns/README.md)). Researchers
  get port 53 to that resolver only, never to the shared `cluster-dns`, and
  nobody else but administrators can query it. Split DNS applies tailnet-wide,
  so on anyone else's device the name simply goes unanswered. The
  plan fails unless that device is authorized, tagged `tag:k8s-research-dns`
  and has one tailnet IPv4 address.
- **SSH alias.** Works without DNS, for SSH, scp and rsync:

  ```sshconfig
  Host slurm slurm.fultonhuffman.com
      HostName slurm.catfish-mountain.ts.net
  ```

The public `*.fultonhuffman.com` wildcard sends `slurm.fultonhuffman.com` to
Cloudflare, which proxies only HTTP(S), so the public name never reaches SSH.

## Family storage access

The family storage file servers are two tailnet endpoints, one per site:
`archive-home.catfish-mountain.ts.net` and
`archive-university.catfish-mountain.ts.net`, both `tag:k8s-archive`, SMB on
TCP 445 only (see
[family-storage](../../kubernetes/apps/family-storage/README.md#file-sharing)).
Only explicit members of Pocket ID's `role-storage` can connect. The cluster
permits this role to be empty, including before first enrollment. Create
the group and review membership before enabling access. Being a researcher,
household member or administrator alone grants no SMB access. Samba checks
per-person drive grants separately. Neither endpoint is a LAN or public listener, and the archive tag
reaches nothing itself. The tests also check that no other proxy tag can
reach the archive, so a Service given the wrong tag gains no access to it.

## Membership sync

Before every run, the runner pod's `people-sync` init container
([`people_sync.py`](../../kubernetes/infra/opentofu/files/people_sync.py))
signs in as Pocket ID's People Sync client (client credentials, `users:read`),
reads every user and writes `/people/memberships.json` to a memory-backed
volume: the email addresses of enabled members of `role-admins`,
`role-household`, `role-researchers` and `role-storage`, and nothing else. Raw user records,
claims and tokens never leave the container, and nothing from Pocket ID is
kept in state except the members written into the policy.

It follows every page and fails the run without writing on an HTTP error, a
page that disagrees with the first page's totals, a short page, a duplicate
ID or email, a record missing its ID, disabled flag or groups, or a synced
member with no valid email. Disabled users are left out.

The module then refuses to plan when the file is missing, malformed, more than
an hour old, or lacks a group; when a group is empty without being listed in
`allowed_empty_groups`; or on a large removal (below). It compares against the
live policy's groups, read in the same plan. Its preconditions report only
group names and counts, never identities.

### Identity tests

The policy's static tests use group sources, which Tailscale evaluates as a
representative member of that group alone. The generated tests at the end of
the policy test each synced person as themselves, against their real tailnet
role: every `role-admins` member must reach every administrative path, and
every other synced member must be denied them. Tailscale runs these tests on
every plan, so a Pocket ID administrator who is not a tailnet admin, or a
household member or researcher who is one, fails the plan. Test failures name
the user, so runner logs can contain tailnet login names.

### Removals

One person may leave the synced groups per plan. More than that fails the
plan until the removal is reviewed: confirm in Pocket ID that it is intended,
then set the exact per-group counts in the workspace's `vars` in
[`values.yaml`](../../kubernetes/infra/opentofu/values.yaml):

```yaml
        - name: removal_authorizations
          value:
            role-household: 2
            role-researchers: 2
```

While set, every synced group's removals must match it exactly, so remove it
once the change has applied; a leftover entry fails the next plan. Keep
removal reasons out of Git.

## Alerts

A failed plan, sync or apply fires **OpenTofu Workspace Failing**. A
workspace that stops running at all - controller down, stuck lock, left
suspended - fires **OpenTofu Workspace Stale** after three hours without a
successful run, so a silently stuck sync is noticed too.

## Revoking access in an emergency

The fastest revocation needs no policy change, so nothing can undo it:

1. In the Tailscale admin console, **Users**, suspend the user (or remove
   them). Their devices lose access immediately.
2. In Pocket ID, disable the user or remove them from their `role-*` groups,
   so the next run drops them from the policy too.

If the policy itself must change faster than a commit, freeze the controller
first so it cannot revert the correction:

1. Set `spec.suspend: true` and `approvePlan: ""` for `tailscale` in
   [`values.yaml`](../../kubernetes/infra/opentofu/values.yaml), push, and
   wait for Argo CD to sync and any runner pod to exit
   (`kubectl -n opentofu get terraform tailscale` shows it suspended).
2. Correct the policy through the API (the console editor is locked) or a
   workstation run (below).
3. Commit the same correction to the template, resume with manual approval,
   and approve only a plan with no changes before returning to `auto`.

## Workstation runs

`opentofu/workspace` runs this module outside the cluster. Load the
OpenTofu Tailscale trust credential (`TAILSCALE_OAUTH_CLIENT_ID`,
`TAILSCALE_OAUTH_CLIENT_SECRET`, `TAILSCALE_TAILNET=catfish-mountain.ts.net`)
in the environment, and write the memberships file with the same script into a
private directory:

```bash
umask 077
POCKET_ID_CLIENT_ID=79405ae8-1ff4-41ee-86b2-dddf676760fb \
POCKET_ID_CLIENT_SECRET=... \
PEOPLE_SYNC_GROUPS=role-admins,role-household,role-researchers,role-storage \
PEOPLE_SYNC_OUTPUT="$recovery/memberships.json" \
  python3 -I ../kubernetes/infra/opentofu/files/people_sync.py
./workspace tailscale --offline "$recovery" -- plan -var memberships_file="$recovery/memberships.json"
```

Plans and their output contain the policy, including members: keep them in the
private directory. Write only with the controller suspended, as in
[`recovery.md`](../recovery.md).

### Bootstrap

`bootstrap = true` renders the policy with empty synced groups, no identity
tests and no split DNS, and never contacts Pocket ID or Kubernetes. It is for
a new tailnet, whose admins can then bring up the cluster:

```bash
./workspace tailscale --offline "$recovery" -- plan -var bootstrap=true
```

Never apply bootstrap to the live tailnet: it would empty the household and
research groups. Once the cluster and Pocket ID are up, run the workspace
normally.

## Tests

Credential-free, with synthetic identities, in CI and locally:

```bash
tofu init -backend=false && tofu test     # access boundaries and the removal guard
python3 -m unittest discover -s ../../kubernetes/infra/opentofu/files
python3 ../../.github/scripts/check_game_ports.py
```

The live checks run in every plan: Tailscale validates the rendered policy,
including all its tests, against the real tailnet before anything is written.

## Rollback

Suspend the workspace as in the emergency steps above and wait for runners to
exit. Restore the last good policy and split DNS entries from a private backup
through the API, verify access, then fix the template and resume with manual
approval, approving only a plan with no changes before returning to `auto`.
Keep one writer at a time. Never apply a default or reset policy, and never
destroy these resources to recover; both have `prevent_destroy`.
