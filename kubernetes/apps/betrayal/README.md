# Betrayal

Betrayal at House on the Hill as a browser game: Solo, Hot Seat and Remote
Multiplayer rooms, served by one Node process. The image is built and
published privately by the game's own repository; this chart only covers how
it runs in the cluster.

## Access

| Method | URL | Notes |
|--------|-----|-------|
| Public | `https://betrayal.fultonhuffman.com` | Via Cloudflare Tunnel → Traefik, signed in through Pocket ID (group `app-betrayal`) |

No LAN route and no mDNS. Everything sits behind sign-in, oauth2-proxy's own
`/oauth2/` endpoints aside: the game has no accounts of its own, and its
content is not ours to publish.

Saves made with **Save** live in each player's browser, scoped to this exact
origin. Changing the hostname loses everyone's saves; **Export save** in the
game makes a JSON copy that can be imported anywhere.

## Pocket ID Client

In Pocket ID, **OIDC Clients → Add**:

- **Callback URLs**: `https://betrayal.fultonhuffman.com/oauth2/callback`
- **Public Client**: off. oauth2-proxy needs a client secret
- **PKCE**: on
- **Allowed User Groups**: `app-betrayal` (create the group first)

Put the client ID in `oauth2-proxy.clientId`, and the client secret and a new
cookie secret in Bitwarden, referenced in `values.yaml`.

## Image Pull Secret

The image is private, so the `ghcr-pull` Secret holds a classic GitHub token
with only `read:packages` (Bitwarden secret `ghcr-read-packages`), built into
a `dockerconfigjson` by `bitwarden-secret`'s `dockerConfig`. The token works
because its owner can read the game repository, whose permissions the GHCR
package inherits.

When the token expires, image pulls fail with `ImagePullBackOff`, and only on
a new pod, so a running server keeps going until its next restart. Regenerate
the token in GitHub and paste it into the Bitwarden secret. ESO picks it up
within a minute, and no change here is needed.

## Rooms live in memory

The server holds every remote room in memory and nothing persists them. A
restart (an image bump, a node drain, an OOM kill) ends every game in progress.
Players' browsers keep their seat credentials but have no room to rejoin, so
the host creates a new one. Hence one replica, `Recreate`, and no
PodDisruptionBudget: a budget could only block a drain, not save the room.

A seat whose browser misses 15 seconds of polls is taken over by a computer
player until the browser returns. A lapsed sign-in looks the same to the game:
the polls are redirected to Pocket ID, which a background request cannot
follow. Reloading the page signs in again and reclaims the seat.
`oauth2-proxy.cookieExpire` is 24h so this does not happen mid-game.

## Playtest Comments

**Playtest comments** in the game saves a note, a screenshot and the matching
save to the `betrayal-playtest-comments` volume. To collect them:

```sh
kubectl -n betrayal exec deploy/betrayal -- ls /app/Playtest_comments
kubectl -n betrayal cp betrayal/$(kubectl -n betrayal get pod -l app.kubernetes.io/name=betrayal -o name | cut -d/ -f2):/app/Playtest_comments ./Playtest_comments
```

## Updating

Renovate opens a PR when the game repository publishes a new version, and it
is never automerged. Merge it when no remote game is running.
