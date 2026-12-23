# oauth2-proxy

Puts an app's routes behind Pocket ID sign-in. For each hostname it creates an
oauth2-proxy Deployment and Service, a Traefik `forwardAuth` Middleware that
asks the proxy about every request, and an HTTPRoute for the host's `/oauth2/`
paths (the sign-in callback and sign-out), which reach the proxy without the
filter. A valid session cookie gets a 202
and the request continues to the app; anything else gets a 302 to Pocket ID,
which Traefik passes back to the browser. Pocket ID refuses the sign-in unless
the user is in the client's allowed groups, so group membership is the whole
access policy.

This is our own chart, not the upstream oauth2-proxy Helm chart. It is
named for the proxy rather than the provider: oauth2-proxy speaks any OIDC
provider, so replacing Pocket ID means changing `issuerUrl` and the client,
not this chart.

## Usage

```yaml
# Chart.yaml
dependencies:
  - name: oauth2-proxy
    version: 1.0.0
    repository: file://../../../charts/oauth2-proxy
  - name: network-access
    version: 1.0.0
    repository: file://../../../charts/network-access
```

```yaml
# values.yaml
oauth2-proxy:
  clientId: "<pocket id client id>"
  instances:
    - name: oauth2-proxy
      middleware: sso-auth
      host: myapp.fultonhuffman.com
      cookieName: _myapp_auth
      # listeners: [web, edge]   # if the app's route overrides its listeners

bitwarden-secret:
  secrets:
    - name: oauth2-proxy
      data:
        OAUTH2_PROXY_CLIENT_SECRET: "<bitwarden id>"
        # openssl rand -base64 32 | tr -- '+/' '-_'
        OAUTH2_PROXY_COOKIE_SECRET: "<bitwarden id>"

gateway-route:
  routes:
    - name: public
      access: apps
      hostnames: [myapp.fultonhuffman.com]
      rules:
        - matches:
            - path: { type: PathPrefix, value: / }
          filters:
            - type: ExtensionRef
              extensionRef:
                group: traefik.io
                kind: Middleware
                name: sso-auth
          backendRefs:
            - name: myapp
              port: 80
```

The app needs the `gateway-route` dependency too, as any app with a route has:
the chart builds its callback route's parents with that chart's helper, so it
is validated exactly like the app's own routes.

The app also needs the `network-access` dependency: the chart renders each
proxy's network policy with that chart's `network-access.policy` template.

## Network Access

Each instance gets a `CiliumNetworkPolicy` named after it. The proxy accepts
TCP 4180 only from Traefik on the apps gateway, which sends both the
Middleware's checks and the `/oauth2/` route there. Its only egress is to
Pocket ID's `issuerUrl` on TCP 443, which `issuerAccess` allows one of two
ways:

- `internet` (the default) allows any public address.
- `issuer` allows only the addresses the issuer's hostname resolves to. The
  policy names that hostname as a network-access `fqdns` peer, so the proxy's
  DNS goes through Cilium's DNS proxy. The issuer must be `https` on the
  default port.

An `issuerUrl` on a private or tailnet address needs its own egress rule.

## Callback Route

Each instance gets an HTTPRoute `<release>-<instance name>` for `<host>` +
`/oauth2/`, straight to the proxy's Service with no filter: the browser arrives
there from the identity provider before it has a session. Gateway API merges it
with the app's route for the same host and listener, and the longer path prefix
wins, so `/oauth2/` reaches the proxy and everything else the app's
filtered rules. Set `listeners` to match the app's route when that route
overrides them; the default is the apps entrance, `web`.

## Pocket ID Client

In Pocket ID, **OIDC Clients → Add**, with one callback per instance
(`https://<host>/oauth2/callback`), **Public Client** off (oauth2-proxy
refuses to start without a client secret), **PKCE** on, and the app's group
under **Allowed User Groups**.

## Naming

Apps name their Middlewares `sso-auth` (and `sso-auth-local` for a second,
LAN instance), for what the filter does rather than who does it, so no route
names the identity provider. Replacing Pocket ID means changing `issuerUrl`
here and each app's OIDC client and secrets, not its routes. (Routes do name
the proxy: `/oauth2/` goes to the instance's Service.)

## Instances

The callback URL and the cookie are bound to a hostname, so each hostname gets
its own instance. BottleShip runs two, `games.fultonhuffman.com` and
`games.local`, sharing one Pocket ID client and one Secret.

## Values

| Key | Description | Default |
|-----|-------------|---------|
| `clientId` | Pocket ID OIDC client ID (not secret) | Required |
| `instances[].name` | Deployment and Service name; route `/oauth2/` here, port 4180 | Required |
| `instances[].middleware` | Middleware name for the route's `ExtensionRef` filter | Required |
| `instances[].host` | Hostname; the callback is `https://<host>/oauth2/callback` | Required |
| `instances[].cookieName` | Session cookie name, unique per instance | Required |
| `instances[].listeners` | Listeners for the callback route; match the app's route | `[web]` |
| `cookieExpire` | How long a sign-in lasts, and how long a group removal takes to apply | `12h` |
| `secretName` | Secret with `OAUTH2_PROXY_CLIENT_SECRET` and `OAUTH2_PROXY_COOKIE_SECRET` | `oauth2-proxy` |
| `issuerUrl` | Pocket ID issuer | `https://auth.fultonhuffman.com` |
| `issuerAccess` | `internet` or `issuer`; see [Network Access](#network-access) | `internet` |
| `image.repository` / `image.tag` | oauth2-proxy image, bumped here by Renovate for every app | `quay.io/oauth2-proxy/oauth2-proxy` |
| `nodeSelector` / `tolerations` | Proxy placement; usually beside the app | `{}` / `[]` |
| `resources` | Proxy resources | 32Mi/10m requests, 96Mi limit |
