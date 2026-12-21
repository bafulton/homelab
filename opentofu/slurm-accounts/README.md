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
- no enabled member of `role-researchers` (never write an empty account list)
- a member with no `uid` claim, or one outside 2001-2999
- a UID shared by any two users, members or not, so a UID still claimed by
  someone who left the group is never handed out again
- a username that is not a Unix login name (lowercase, starting with a letter
  or `_`, at most 32 characters)
- an `ssh_keys` line that is not exactly one OpenSSH public key (options such
  as `command=` are refused)
- an accounts file more than an hour old

## Adding or removing a researcher

In Pocket ID: add them to `role-researchers`, give them a `uid` custom claim
(the next unused number from 2001) and, to let them in the first time, an
`ssh_keys` claim with their public key. Their home directory is created on the
next sync. They add their own keys to `~/.ssh/authorized_keys` after that.

To revoke access, disable them or remove them from the group. Keep their `uid`
claim while their files exist, so the UID is never reused.

## Tests

```sh
tofu init -backend=false && tofu test
```

checks the rendered files and every guard against `tests/fixtures`.
`python3 -m unittest discover -s kubernetes/infra/opentofu/files` tests
`people_sync.py`.
