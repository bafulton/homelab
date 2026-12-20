"""Exercise both backends with real tofu, a synthetic module and a loopback API."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading


class Kubernetes(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        path = self.path.split("?")[0]
        self.server.paths.append(path)
        if path.endswith("/secrets"):
            self.respond(200, {"kind": "SecretList", "apiVersion": "v1", "items": []})
        elif path in self.server.objects:
            self.respond(200, self.server.objects[path])
        else:
            self.respond(404, {"kind": "Status", "apiVersion": "v1", "status": "Failure",
                               "reason": "NotFound", "code": 404})

    def do_POST(self):
        # Echo each object in its original wire format (JSON or Kubernetes protobuf).
        path = self.path.split("?")[0]
        if self.command == "POST":
            path += "/lock-tfstate-default-sample" if path.endswith("/leases") else "/tfstate-default-sample"
        payload = self.headers["Content-Type"], self.rfile.read(int(self.headers["Content-Length"]))
        if payload[0] == "application/json":
            payload = dict(json.loads(payload[1]), kind="Secret", apiVersion="v1")
        self.server.objects[path] = payload
        self.respond(201 if self.command == "POST" else 200, payload)

    do_PUT = do_POST

    def respond(self, status, payload):
        if isinstance(payload, dict):
            payload = "application/json", json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", payload[0])
        self.end_headers()
        self.wfile.write(payload[1])


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    module = root / "repo/opentofu/sample"
    module.mkdir(parents=True)
    script = shutil.copy(Path(__file__).with_name("workspace"), module.parent)
    (module / "main.tf").write_text('output "example" { value = "isolated" }\n')
    original = module / "terraform.tfstate"
    original.write_text("untouched")
    offline = ["--offline", root / "recovery"]

    def run(*args, success=True):
        result = subprocess.run([script, "sample", *args], capture_output=True, text=True,
                                env=dict(os.environ, TF_WORKSPACE="wrong", TF_CLI_ARGS="-bad"))
        assert (result.returncode == 0) == success, result.stderr
        return result.stdout

    run("--validate")
    run(*offline, "--", "apply", "-auto-approve")
    assert run(*offline, "--", "output", "-raw", "example") == "isolated"
    assert (root / "recovery/sample.tfstate").is_file()
    run(*offline, "--", "state", "list", "-state=other", success=False)
    run("--offline", module, "--", "state", "pull", success=False)

    with HTTPServer(("127.0.0.1", 0), Kubernetes) as api:
        api.paths = []
        state = (root / "recovery/sample.tfstate").read_bytes()
        api.objects = {}
        threading.Thread(target=api.serve_forever, daemon=True).start()
        kube = root / "config"
        kube.write_text(json.dumps({
            "apiVersion": "v1", "kind": "Config",
            "clusters": [{"name": "test", "cluster": {"server": f"http://127.0.0.1:{api.server_port}"}}],
            "contexts": [{"name": "test", "context": {"cluster": "test", "user": "test"}}],
            "users": [{"name": "test", "user": {}}],
        }))
        cluster = ["--cluster", "test", "--kubeconfig", kube]
        run(*cluster, "--", "state", "pull", success=False)
        assert not api.objects
        run(*cluster, "--seed", "--", "state", "push", root / "recovery/sample.tfstate")
        pulled = run(*cluster, "--", "state", "pull")
        for key in ("lineage", "outputs", "resources"):
            assert json.loads(pulled)[key] == json.loads(state)[key]
        assert any(path.endswith("/leases/lock-tfstate-default-sample") for path in api.objects)
        api.shutdown()
        assert "/api/v1/namespaces/opentofu/secrets/tfstate-default-sample" in api.paths
    assert original.read_text() == "untouched"
    assert not (module / ".terraform").exists()
