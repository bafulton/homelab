# slurm-accounts

The Slurm login node's researcher accounts, from Pocket ID. It fills in the
`slurm-accounts` Secret in the `slurm` namespace, which the login pod applies
to its `passwd`, `group` and starter keys; see
[the Slurm README](../../kubernetes/apps/slurm/README.md#accounts-and-ssh).

## How it runs

Before every plan, the runner's `people-sync` init container
([`people_sync.py`](../../kubernetes/infra/opentofu/files/people_sync.py),
`PEOPLE_SYNC_MODE=slurm-accounts`) reads every Pocket ID user as the People
Sync client (`users:read`) and writes `/people/accounts.json`: each member of
`role-researchers`, enabled or not, with their username, `uid` claim and, for
enabled members, their `ssh_keys` claim. Nothing else from Pocket ID reaches
the runner, and neither the claims nor the keys are logged.

OpenTofu renders the files from it and patches them into the Secret as the
only field manager of its data. The Secret itself belongs to the slurm app,
and a Role there lets this workspace's runner get and patch that one Secret
and nothing else.

It runs every 15 minutes, so a new researcher, a new starter key or a
revocation reaches the login node within about 15 minutes.

## When the data is wrong

Any doubt fails the run, and the last applied accounts stay in place: logins
keep working, and the "OpenTofu Workspace Failing" alert fires. That covers:

- Pocket ID unreachable, or an inconsistent or malformed user list
- nobody in `role-researchers`, unless `allow_no_researchers` is set (an
  empty group may be a bad read). Members who are all disabled are applied:
  that is how the last researcher is revoked
- a member with no `uid` claim, or one outside 2001-2999
- a UID shared by any two users, members or not, so a UID still claimed by
  someone who left the group is never handed out again
- a username that is not a Unix login name (lowercase, starting with a letter
  or `_`, at most 32 characters), or that is a system account's or one of the
  researcher groups' (`slurm`, `root`, `slurm-login`, ...)
- an `ssh_keys` line that is not exactly one OpenSSH public key: options such
  as `command=` are refused, and the encoded key must be complete and of the
  type it names (RSA at least 2048 bits)
- an accounts file more than an hour old

## Adding or removing a researcher

In Pocket ID: add them to `role-researchers`, give them a `uid` custom claim
(the next unused number from 2001) and, to let them in the first time, an
`ssh_keys` claim with their public key. Their home directory is created on the
next sync. They add their own keys to `~/.ssh/authorized_keys` after that.

To revoke access, see below. Keep their `uid` claim while their files exist,
so the UID is never reused.

## Revocation

Disable the researcher in Pocket ID (or remove them from `role-researchers`).
Within about 15 minutes this workspace takes them out of `slurm-login` and
removes their starter key, so sshd refuses them whatever keys their home
holds, and the `tailscale` workspace drops them from `group:role-researchers`,
so the SSH proxy is no longer reachable. Sessions already open are not ended.

Revoking the **last** researcher leaves `role-researchers` with no enabled
member, which the `tailscale` workspace refuses by default (an empty group may
be a bad read). Authorize it in the same commit, in the workspaces' `vars` in
[`values.yaml`](../../kubernetes/infra/opentofu/values.yaml):

- `tailscale`: add `role-researchers` to `allowed_empty_groups`.
- `slurm-accounts`: nothing if they were disabled. If they were removed from
  the group instead, set `allow_no_researchers` to `true`.

```yaml
        - name: allowed_empty_groups
          value: [role-researchers]
```

Remove both settings once someone joins the group again, so an empty read is
caught again. To cut access before the next run, suspend the user in the
Tailscale admin console first (see the tailscale README, "Revoking access in
an emergency").

To check that it applied, on the login node:

```sh
getent group slurm-login                     # no members
ls /etc/ssh/homelab-authorized-keys          # no file for them
```

and in the Tailscale policy, `group:role-researchers` no longer lists them.

## Tests

```sh
tofu init -backend=false && tofu test
```

checks that revoking the last researcher removes every login and key.
`python3 -m unittest discover -s kubernetes/infra/opentofu/files` tests
`people_sync.py`.

## Public PR plans

The branch planner posts this workspace's PR plans as comments on the public
repository. Mark any new value that shouldn't be public `sensitive`, and check
the provider schema: plans print every attribute it doesn't mark sensitive.

The Secret data is wrapped in `sensitive()`, because the kubernetes provider
doesn't mark it sensitive.
