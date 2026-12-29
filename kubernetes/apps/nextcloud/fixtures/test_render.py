"""Run after helm dependency update, with PyYAML installed."""
from pathlib import Path
import json
import subprocess
import yaml


def render(*settings, failure=None):
    args = ["helm", "template", "nextcloud", ".", "-n", "nextcloud", "--include-crds"]
    result = subprocess.run(args + list(settings), cwd=Path(__file__).resolve().parents[1],
                            text=True, capture_output=True)
    if failure:
        assert result.returncode and failure in result.stderr, result.stderr
        return
    assert result.returncode == 0, result.stderr
    return [obj for obj in yaml.safe_load_all(result.stdout) if obj]


fixture = ["-f", "fixtures/enabled.yaml"]
stopped = render("--set", "enabled=false,publicRoute=false,longhorn-storage.enabled=true")
assert len([o for o in stopped if o["kind"] == "PersistentVolumeClaim"]) == 3
assert len([o for o in stopped if o["kind"] == "ExternalSecret"]) == 3
assert not any(o["kind"] in ("Deployment", "HTTPRoute", "Service") for o in stopped)
private = render(*fixture, "--set", "publicRoute=false")
assert not any(o["kind"] == "HTTPRoute" for o in private)
assert not any("traefik-apps" in str(o) for o in private if o["kind"] == "CiliumNetworkPolicy")
public = render(*fixture, "--set", "publicRoute=true")
route, = [o["spec"] for o in public if o["kind"] == "HTTPRoute"]
assert route["hostnames"] == ["files.fultonhuffman.com"]
assert route["parentRefs"] == [{"name": "traefik-apps", "namespace": "traefik-apps", "sectionName": "edge"}]
render(*fixture, "--set", "enabled=false,publicRoute=true", failure="enabled")
render(*fixture, "--set", "longhorn-storage.enabled=false", failure="enable longhorn-storage")
render(*fixture, "--set-string", "bitwarden-secret.secrets[0].name=nextcloud-oidc,bitwarden-secret.secrets[0].data.clientSecret=literal", failure="Bitwarden UUID")

bootstrap = render(*fixture, "--set", "smb.enabled=false,publicRoute=false")
assert not any(o["kind"] in ("HTTPRoute", "SecretStore", "ServiceAccount") for o in bootstrap)
assert not any(o["metadata"]["name"] == "nextcloud-smb" for o in bootstrap)
config, = [o for o in bootstrap if o["metadata"]["name"] == "nextcloud-reconcile"]
assert json.loads(config["data"]["desired.json"])["people"] == []
render(*fixture, "--set", "smb.enabled=false,publicRoute=true", failure="private bootstrap")

# One password per configured drive, with no unrelated Secret references.
desired, = [o for o in private if o["metadata"]["name"] == "nextcloud-reconcile"]
people = json.loads(desired["data"]["desired.json"])["people"]
logins = [mount["login"] for person in people for mount in person["mounts"]]
assert len(logins) == len(set(logins))
if logins:
    smb, = [o["spec"] for o in private if o["metadata"]["name"] == "nextcloud-smb"]
    assert smb["secretStoreRef"] == {"name": "family-storage-smb", "kind": "SecretStore"}
    assert sorted((d["secretKey"], d["remoteRef"]["key"], d["remoteRef"]["property"])
                  for d in smb["data"]) == sorted(
        (login, "family-storage-smb-" + login, "password") for login in logins)
