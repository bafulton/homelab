package ingress

import (
	"path/filepath"
	"reflect"
	"slices"
	"testing"
)

func TestLANHTTPSBoundary(t *testing.T) {
	root, _ := filepath.Abs("../../..")
	docs := renderChart(t, filepath.Join(root, "kubernetes/infra/traefik-apps"), "traefik-apps")
	gateway := findResource(t, docs, "Gateway", "traefik-apps")
	count := 0
	for _, raw := range spec(gateway)["listeners"].([]any) {
		l := raw.(map[string]any)
		if l["port"] != 443 {
			continue
		}
		count++
		if l["name"] != "local" || l["hostname"] != "*.local" || l["protocol"] != "HTTPS" {
			t.Fatalf("unexpected LAN listener: %v", l)
		}
		tls := l["tls"].(map[string]any)
		if tls["mode"] != "Terminate" || !reflect.DeepEqual(tls["certificateRefs"], []any{map[string]any{"name": "household-local-tls"}}) {
			t.Fatalf("wrong local TLS configuration: %v", tls)
		}
	}
	if count != 1 {
		t.Fatalf("expected one shared local listener, got %d", count)
	}
	// :443 is published only on the LAN Service, never the tailnet Service.
	for _, name := range []string{"traefik-apps", "traefik-apps-tailscale"} {
		svc := findResource(t, docs, "Service", name)
		has443 := false
		for _, raw := range spec(svc)["ports"].([]any) {
			if raw.(map[string]any)["port"] == 443 {
				has443 = true
			}
		}
		if has443 != (name == "traefik-apps") {
			t.Fatalf("unexpected :443 exposure on %s", name)
		}
	}
}

func TestLocalRedirectsAndAuth(t *testing.T) {
	root, _ := filepath.Abs("../../..")
	for _, tc := range []struct {
		app, route, host, listener, scheme string
		port                               int
	}{
		{"bottleship", "local-http", "games.local", "web", "https", 443},
		{"home-assistant", "local-https-to-http", "home.local", "local", "http", 80},
		{"jellyfin", "local-https-to-http", "media.local", "local", "http", 80},
	} {
		docs := renderChart(t, filepath.Join(root, "kubernetes/apps", tc.app), tc.app)
		route := findResource(t, docs, "HTTPRoute", tc.app+"-"+tc.route)
		if !reflect.DeepEqual(spec(route)["hostnames"], []any{tc.host}) {
			t.Fatal("redirect hostname widened")
		}
		parents := spec(route)["parentRefs"].([]any)
		if len(parents) != 1 || parents[0].(map[string]any)["sectionName"] != tc.listener {
			t.Fatal("wrong redirect entrance")
		}
		rules := spec(route)["rules"].([]any)
		if len(rules) != 1 {
			t.Fatal("unexpected redirect rules")
		}
		rule := rules[0].(map[string]any)
		if _, ok := rule["backendRefs"]; ok {
			t.Fatal("redirect must never forward to a backend")
		}
		filters := rule["filters"].([]any)
		redirect := filters[0].(map[string]any)["requestRedirect"].(map[string]any)
		// No path or hostname rewrite: Gateway API preserves the original path/query.
		if !reflect.DeepEqual(redirect, map[string]any{"scheme": tc.scheme, "port": tc.port, "statusCode": 302}) {
			t.Fatalf("wrong redirect: %v", redirect)
		}
	}
	docs := renderChart(t, filepath.Join(root, "kubernetes/apps/bottleship"), "bottleship")
	for _, tc := range []struct{ name, host, cookie string }{
		{"oauth2-proxy", "games.fultonhuffman.com", "_games_auth"},
		{"oauth2-proxy-local", "games.local", "_games_local_auth"},
	} {
		proxy := findResource(t, docs, "Deployment", tc.name)
		pod := spec(proxy)["template"].(map[string]any)["spec"].(map[string]any)
		container := pod["containers"].([]any)[0].(map[string]any)
		args := container["args"].([]any)
		for _, want := range []string{"--redirect-url=https://" + tc.host + "/oauth2/callback", "--cookie-secure=true", "--cookie-name=" + tc.cookie, "--code-challenge-method=S256"} {
			if !slices.Contains(args, any(want)) {
				t.Fatalf("%s missing %s", tc.name, want)
			}
		}
		if tc.name == "oauth2-proxy-local" && pod["nodeSelector"].(map[string]any)["homelab.io/location"] != "local" {
			t.Fatal("local sessions must run at home")
		}
		svc := findResource(t, docs, "Service", tc.name)
		if spec(svc)["selector"].(map[string]any)["app.kubernetes.io/name"] != tc.name {
			t.Fatal("proxy services overlap")
		}
	}
	local := findResource(t, docs, "HTTPRoute", "bottleship-local-https")
	parents := spec(local)["parentRefs"].([]any)
	if len(parents) != 1 || parents[0].(map[string]any)["sectionName"] != "local" {
		t.Fatal("BottleShip must use shared local listener")
	}

	// The sign-in callback is the oauth2-proxy chart's own route, on the same
	// listener and host, so it is reachable before there is a session.
	callbackRoute := findResource(t, docs, "HTTPRoute", "bottleship-oauth2-proxy-local")
	if !reflect.DeepEqual(spec(callbackRoute)["parentRefs"], parents) ||
		!reflect.DeepEqual(spec(callbackRoute)["hostnames"], []any{"games.local"}) {
		t.Fatal("local callback must share the local route's listener and host")
	}
	callbackRules := spec(callbackRoute)["rules"].([]any)
	if len(callbackRules) != 1 {
		t.Fatal("callback route must only carry the callback")
	}
	callback := callbackRules[0].(map[string]any)
	if _, ok := callback["filters"]; ok {
		t.Fatal("callback must be reachable before authentication")
	}
	if path := callback["matches"].([]any)[0].(map[string]any)["path"].(map[string]any); path["value"] != "/oauth2/" {
		t.Fatalf("callback route matches %v, not /oauth2/", path["value"])
	}
	if callback["backendRefs"].([]any)[0].(map[string]any)["name"] != "oauth2-proxy-local" {
		t.Fatal("local callback went to public proxy")
	}
	// Every application rule is behind the local Middleware.
	for _, raw := range spec(local)["rules"].([]any) {
		filters, _ := raw.(map[string]any)["filters"].([]any)
		if len(filters) == 0 {
			t.Fatal("local application rule lacks authentication")
		}
		auth := filters[0].(map[string]any)["extensionRef"].(map[string]any)
		if auth["name"] != "sso-auth-local" {
			t.Fatal("local application lacks local authentication")
		}
	}
	// The mDNS advertiser publishes the route's games.local at its Gateway's
	// address, so no IP is copied into the annotations.
	mdns, _ := meta(local)["annotations"].(map[string]any)
	if mdns["mdns.homelab.io/advertise"] != "true" || mdns["mdns.homelab.io/port"] != "443" ||
		mdns["mdns.homelab.io/types"] != "_https._tcp" || mdns["mdns.homelab.io/ip"] != nil ||
		!slices.Contains(spec(local)["hostnames"].([]any), any("games.local")) {
		t.Fatalf("wrong games discovery: %v", mdns)
	}
}
