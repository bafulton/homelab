# Tailscale ACL GitOps

Tailscale ACLs are managed via GitOps. The web editor is locked.

## Access model

People are authorized by group and endpoints are identified by tag. Group
membership is independent of Tailscale admin-console roles, and a tailnet member
who is in no group reaches only their own devices. Each group has the name of
a Pocket ID `role-*` group and the same members; see
the [Pocket ID README](../kubernetes/infra/pocket-id/README.md).

| Group | Members | Purpose |
| --- | --- | --- |
| `group:role-admins` | Ben | Operate the cluster |
| `group:role-household` | Ben, Emilie | Household apps and one another's devices |
| `group:role-researchers` | Ben, Emilie | SSH to the Slurm login node |

| Source | Destination | Permission |
| --- | --- | --- |
| every member | their own devices (`autogroup:self`) | all |
| `group:role-household` | `group:role-household` devices | all |
| `group:role-admins` | `tag:k8s-admin` | TCP 443 |
| `group:role-admins` | nodes, operator, CoreDNS's `tag:k8s`, edge, games, research proxies | operations access |
| `group:role-household` | `tag:k8s-apps` | TCP 80 |
| `group:role-household`, cluster nodes | CoreDNS's existing `tag:k8s` | TCP/UDP 53 |
| `group:role-researchers` | `tag:k8s-research` (Slurm login proxy) | TCP 22 |
| `group:role-household`, `group:role-researchers` | `tag:k8s-research-dns` | TCP/UDP 53 |
| `tag:edge` | `tag:k8s-apps` | TCP 8443 |
| `tag:edge` | `tag:k8s-games` | the forwarded game ports |

Node and pod subnet grants stay separate from human authorization. The operator
owns every proxy tag so it can provision them; ownership grants it no access. Do
not also tag a restricted proxy `tag:k8s`: grants are additive, and the broader
tag would bypass the restriction.

`tag:edge` reaches only the apps gateway's TCP 8443 and the game ports. Private
DNS is convenience, not access control: only `group:role-admins` has a grant to
`tag:k8s-admin`, so any other member has no path to the admin proxy whatever
names they resolve. Network access does not replace application authentication.

To add someone, invite them as a member and add them to the narrowest group that
fits. A new group member's access is exactly that group's grants. Add an
`accept`/`deny` test for them before inviting, so CI proves the boundary first.

## Research access

Researchers get one network path into the cluster: ordinary OpenSSH on TCP 22 to
the Slurm login Service, exposed by the operator as
`slurm.catfish-mountain.ts.net` under `tag:k8s-research`. Slurm daemon ports,
Talos and Kubernetes APIs, dashboards, the household gateway and game servers
stay unreachable from that group, and there is no public SSH listener, tunnel or
edge forwarding. Tailnet grants stop at the proxy; isolating shell and job
traffic inside the cluster is a network-policy concern (CAT-6).

`slurm.fultonhuffman.com` is a private name for the same proxy:

- **Split DNS.** The tailnet's DNS settings send exactly `slurm.fultonhuffman.com`
  to `research-dns.catfish-mountain.ts.net`, a resolver that answers for that one
  name and refuses everything else (see
  [research-dns](../kubernetes/infra/research-dns/README.md)). Researchers get
  port 53 to that resolver only, never to the shared `cluster-dns`.
- **SSH alias.** Works without DNS, for SSH, scp and rsync:

  ```sshconfig
  Host slurm slurm.fultonhuffman.com
      HostName slurm.catfish-mountain.ts.net
  ```

The public `*.fultonhuffman.com` wildcard sends `slurm.fultonhuffman.com` to
Cloudflare, which proxies only HTTP(S), so the public name never reaches SSH.

## How it works

1. Edit `policy.hujson` and open a PR
2. GitHub Actions tests the ACL changes
3. On merge, the ACL is applied to the tailnet

## Authentication

Uses [workload identity federation](https://tailscale.com/kb/1581/workload-identity-federation) - GitHub's OIDC token is exchanged for a short-lived Tailscale API token. No static secrets stored in GitHub.

## Setup

### 1. Configure Tailscale workload identity

Go to [Tailscale Admin → Settings → Trust credentials](https://login.tailscale.com/admin/settings/trust):

1. Click **New credential** → **OpenID Connect**
2. Issuer: **GitHub**
3. Subject: `repo:<owner>/<repo>:*` (e.g., `repo:bafulton/homelab:*`)
4. Scopes: Select **policy_file** (read + write)
5. Save and note the **Client ID** and **Audience**

### 2. Add GitHub variables

Go to repo **Settings → Variables → Actions** and add:

| Variable | Description |
|----------|-------------|
| `TS_CLIENT_ID` | Client ID from step 1 |
| `TS_AUDIENCE` | Audience from step 1 |
| `TS_TAILNET` | Your tailnet name (e.g., `catfish-mountain.ts.net`) |

These are not secrets - the security comes from GitHub's signed OIDC tokens.

### 3. Export initial policy

Download your current ACL from [Admin Console → Access Controls](https://login.tailscale.com/admin/acls) and save as `policy.hujson`.

### 4. Lock the web editor

Go to [Admin Console → Settings → General](https://login.tailscale.com/admin/settings/general), scroll to **Policy file management**, and select **GitOps** or **Locked**.

## Resources

- [Tailscale ACL documentation](https://tailscale.com/kb/1018/acls)
- [Tailscale GitOps with GitHub Actions](https://tailscale.com/kb/1306/gitops-acls-github)
- [Workload identity federation](https://tailscale.com/kb/1581/workload-identity-federation)
- [HuJSON format](https://github.com/tailscale/hujson)
