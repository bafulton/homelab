# bitwarden-secret

A reusable Helm chart for creating ExternalSecret resources that pull from Bitwarden Secrets Manager.

## Features

- Create multiple ExternalSecrets per app
- Global defaults with per-secret overrides
- Support for Merge or Owner creation policies
- Custom annotations/labels on ExternalSecret and target Secret

## Usage

Add as a dependency in your `Chart.yaml`:

```yaml
dependencies:
  - name: bitwarden-secret
    version: 1.0.0
    repository: file://../../../charts/bitwarden-secret
```

Configure in your `values.yaml`:

```yaml
bitwarden-secret:
  secrets:
    # Simple secret with multiple keys
    - name: operator-oauth
      data:
        client_id: "bitwarden-uuid-1"
        client_secret: "bitwarden-uuid-2"

    # Merge into existing secret
    - name: argocd-secret
      creationPolicy: Merge
      data:
        webhook.github.secret: "bitwarden-uuid-3"

    # With annotations (e.g., for ArgoCD sync-wave)
    - name: early-secret
      annotations:
        argocd.argoproj.io/sync-wave: "-1"
      data:
        api-key: "bitwarden-uuid-4"

    # Custom target secret name and labels
    - name: my-external-secret
      target:
        name: actual-secret-name
        labels:
          app: my-app
      data:
        password: "bitwarden-uuid-5"
```

## Literal Values

The chart automatically detects whether a value is a Bitwarden UUID or a literal string:

- **UUID format** (`xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`): Fetched from Bitwarden
- **Any other format**: Used as a literal value in the secret

This allows mixing sensitive data from Bitwarden with non-sensitive configuration:

```yaml
bitwarden-secret:
  secrets:
    - name: garage-s3-credentials
      data:
        AWS_ACCESS_KEY_ID: "GKexample0123456789abcdef"            # Literal value (not sensitive)
        AWS_SECRET_ACCESS_KEY: "00000000-0000-0000-0000-000000000000"  # Bitwarden UUID (placeholder)
```

In this example, `AWS_ACCESS_KEY_ID` is stored directly in the Secret as a literal string, while `AWS_SECRET_ACCESS_KEY` is fetched from Bitwarden using the UUID.

## Image Pull Secrets

`dockerConfig` builds a `kubernetes.io/dockerconfigjson` Secret, for pulling a
private image, from a single Bitwarden secret that holds the registry
password or token as is:

```yaml
bitwarden-secret:
  secrets:
    - name: ghcr-pull
      dockerConfig:
        registry: ghcr.io
        username: my-github-user
        password: "00000000-0000-0000-0000-000000000000"  # Bitwarden UUID of the token
```

ESO writes the `.dockerconfigjson` key, with the `auth` field `docker login`
would write. Rotating the token only means updating it in Bitwarden. A secret
sets either `data` or `dockerConfig`, not both. Reference the Secret from the
pod's `imagePullSecrets`.

## Values

| Key | Description | Default |
|-----|-------------|---------|
| `defaults.refreshInterval` | Global refresh interval | `1m` |
| `defaults.creationPolicy` | Global creation policy | `Owner` |
| `secrets` | List of ExternalSecret configurations | `[]` |
| `secrets[].name` | ExternalSecret name (and default target name) | Required |
| `secrets[].refreshInterval` | Override refresh interval | - |
| `secrets[].creationPolicy` | `Owner` or `Merge` | - |
| `secrets[].namespace` | Namespace for the ExternalSecret and its Secret, for an app whose workloads run outside its own namespace | release namespace |
| `secrets[].annotations` | Annotations on ExternalSecret | - |
| `secrets[].labels` | Labels on ExternalSecret | - |
| `secrets[].target.name` | Override target Secret name | - |
| `secrets[].target.annotations` | Annotations on generated Secret | - |
| `secrets[].target.labels` | Labels on generated Secret | - |
| `secrets[].data` | Map of secretKey to Bitwarden secret ID | Required unless `dockerConfig` |
| `secrets[].dockerConfig.registry` | Registry host for an image pull Secret, e.g. `ghcr.io` | - |
| `secrets[].dockerConfig.username` | Registry username | - |
| `secrets[].dockerConfig.password` | Bitwarden secret ID holding the password or token | - |

## Advanced Options

Per-secret strategy overrides (optional):

```yaml
bitwarden-secret:
  secrets:
    - name: my-secret
      conversionStrategy: Default  # or Unicode
      decodingStrategy: None       # or Base64, Base64URL, Auto
      metadataPolicy: None         # or Fetch
      nullBytePolicy: Ignore       # or Error
      data:
        key: "bitwarden-uuid"
```

These settings apply to **all data entries** within the secret.

> **Note:** ESO's admission webhook injects `nullBytePolicy: Ignore` as a default on all ExternalSecrets. The chart renders it explicitly to match, preventing ArgoCD from seeing a persistent spec diff.

## Resources Created

For each entry in `secrets`:

- **ExternalSecret**: `<name>` referencing ClusterSecretStore `bitwarden-secretsmanager`
- **Secret** (managed by ESO): `<name>` or `<target.name>` if specified; type `kubernetes.io/dockerconfigjson` with `dockerConfig`
