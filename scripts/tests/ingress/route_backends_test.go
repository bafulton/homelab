package ingress

import (
	"bytes"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"

	"gopkg.in/yaml.v3"
)

// Every policy gateway-route renders for a route's backends admits only the
// Traefik pods of that route's own gateway, on explicit ports.
func TestRouteBackendPoliciesFollowAccess(t *testing.T) {
	root, _ := filepath.Abs("../../..")
	paths, _ := filepath.Glob(filepath.Join(root, "kubernetes/*/*/values.yaml"))
	count := 0
	for _, values := range paths {
		data, _ := os.ReadFile(values)
		var v map[string]any
		if err := yaml.Unmarshal(data, &v); err != nil {
			t.Fatal(err)
		}
		if _, ok := v["gateway-route"]; !ok {
			continue
		}
		chart := filepath.Dir(values)
		ns := filepath.Base(chart)
		if custom, ok := v["namespace"].(string); ok {
			ns = custom
		}
		docs := renderChart(t, chart, ns)
		access := map[string]string{}
		for _, o := range docs {
			if o["kind"] == "HTTPRoute" {
				m := meta(o)
				access[m["name"].(string)] = m["labels"].(map[string]any)["homelab.io/access"].(string)
			}
		}
		prefix := filepath.Base(chart) + "-route-"
		for _, o := range docs {
			name, _ := meta(o)["name"].(string)
			if o["kind"] != "CiliumNetworkPolicy" || !strings.HasPrefix(name, prefix) {
				continue
			}
			count++
			// <release>-route-<route>[-n] belongs to HTTPRoute <release>-<route>.
			route := filepath.Base(chart) + "-" + strings.TrimPrefix(name, prefix)
			class, ok := access[route]
			if !ok {
				trimmed := route[:strings.LastIndex(route, "-")]
				if class, ok = access[trimmed]; !ok {
					t.Fatalf("%s: no HTTPRoute for policy", name)
				}
			}
			spec := o["spec"].(map[string]any)
			if _, ok := spec["egress"]; ok {
				t.Fatalf("%s: route policy has egress", name)
			}
			rules := spec["ingress"].([]any)
			if len(rules) != 1 {
				t.Fatalf("%s: want one ingress rule, got %v", name, rules)
			}
			rule := rules[0].(map[string]any)
			if len(rule) != 2 || rule["toPorts"] == nil {
				t.Fatalf("%s: want fromEndpoints with ports only, got %v", name, rule)
			}
			peers := rule["fromEndpoints"].([]any)
			labels := peers[0].(map[string]any)["matchLabels"].(map[string]any)
			if len(peers) != 1 || labels["k8s:io.kubernetes.pod.namespace"] != "traefik-"+class ||
				labels["app.kubernetes.io/name"] != "traefik" {
				t.Fatalf("%s: %s route admits %v", name, class, peers)
			}
		}
	}
	if count == 0 {
		t.Fatal("expected at least one route backend policy")
	}
	t.Logf("Validated %d route backend policies", count)
}

func TestRejectInvalidRouteBackends(t *testing.T) {
	root, _ := filepath.Abs("../../..")
	route := "routes: [{name: invalid, access: admin, hostnames: [invalid.catfish-mountain.com], service: {name: example, port: 80}, "
	for _, tc := range []struct{ name, backends string }{
		{"not a list", `backends: {selector: {app: a}, ports: [80]}`},
		{"no ports", `backends: [{selector: {app: a}}]`},
		{"other namespace", `backends: [{selector: {app: a}, ports: [80], namespace: other}]`},
		{"extra peers", `backends: [{selector: {app: a}, ports: [80], from: [apps-gateway]}]`},
	} {
		t.Run(tc.name, func(t *testing.T) {
			file := filepath.Join(t.TempDir(), "values.yaml")
			if err := os.WriteFile(file, []byte(route+tc.backends+"}]"), 0600); err != nil {
				t.Fatal(err)
			}
			cmd := exec.Command("helm", "template", "invalid", filepath.Join(root, "charts/gateway-route"), "-f", file)
			if out, err := cmd.CombinedOutput(); err == nil {
				t.Fatalf("invalid backends rendered: %s", out)
			} else if !bytes.Contains(out, []byte("gateway-route:")) {
				t.Fatalf("unexpected Helm failure: %s", out)
			}
		})
	}
}
