// route-mtu runs once as a Flannel installer, then as a chained CNI plugin.
package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"os"
	"path/filepath"

	"github.com/vishvananda/netlink"
)

const plugin = "route-mtu"

type destination struct {
	CIDR string `json:"cidr"`
	MTU  int    `json:"mtu"`
}

type config struct {
	Type       string          `json:"type"`
	Routes     []destination   `json:"routes"`
	PrevResult json.RawMessage `json:"prevResult,omitempty"`

	// Keep reading v1.0 drop-ins while the binary and config roll out separately.
	MTU          *int     `json:"mtu,omitempty"`
	Destinations []string `json:"destinations,omitempty"`
}

func parse(data []byte) (config, []netlink.Route, error) {
	var c config
	if err := json.Unmarshal(data, &c); err != nil {
		return c, nil, err
	}
	if c.Type != plugin {
		return c, nil, fmt.Errorf("expected type %s", plugin)
	}
	if c.MTU != nil || c.Destinations != nil {
		if c.Routes != nil || c.MTU == nil || len(c.Destinations) == 0 {
			return c, nil, fmt.Errorf("use either routes or the legacy mtu and destinations pair")
		}
		for _, cidr := range c.Destinations {
			c.Routes = append(c.Routes, destination{CIDR: cidr, MTU: *c.MTU})
		}
	}
	if len(c.Routes) == 0 {
		return c, nil, fmt.Errorf("expected at least one IPv4 route")
	}
	seen := map[string]bool{}
	var routes []netlink.Route
	for _, r := range c.Routes {
		ip, n, err := net.ParseCIDR(r.CIDR)
		if err != nil || len(n.Mask) != 4 || n.String() == "0.0.0.0/0" || !ip.Equal(n.IP) {
			return c, nil, fmt.Errorf("expected a non-default IPv4 network, got %q", r.CIDR)
		}
		if seen[n.String()] {
			return c, nil, fmt.Errorf("duplicate route to %s", n)
		}
		seen[n.String()] = true
		if r.MTU < 1280 || r.MTU > 65535 {
			return c, nil, fmt.Errorf("expected MTU 1280..65535 for %s, got %d", n, r.MTU)
		}
		routes = append(routes, netlink.Route{Dst: n, MTU: r.MTU})
	}
	return c, routes, nil
}

// Rename within the same mount. Existing plugin processes can finish on the old inode.
func publish(path string, mode os.FileMode, src io.Reader) error {
	f, err := os.CreateTemp(filepath.Dir(path), ".route-mtu-*")
	if err != nil {
		return err
	}
	defer os.Remove(f.Name())
	_, err = io.Copy(f, src)
	if err == nil {
		err = f.Chmod(mode)
	}
	if closeErr := f.Close(); err == nil {
		err = closeErr
	}
	if err != nil {
		return err
	}
	return os.Rename(f.Name(), path)
}

func main() {
	if len(os.Args) == 3 && os.Args[1] == "install" {
		if err := install("/host/bin", "/host/net.d/cbr0", []byte(os.Args[2])); err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		return
	}
	runCNI()
}

func install(bin, dir string, data []byte) error {
	if _, _, err := parse(data); err != nil {
		return err
	}
	self, err := os.Open("/proc/self/exe")
	if err != nil {
		return err
	}
	defer self.Close()
	if err := publish(filepath.Join(bin, plugin), 0755, self); err != nil {
		return err
	}
	if err := os.MkdirAll(dir, 0755); err != nil {
		return err
	}
	return publish(filepath.Join(dir, plugin+".conf"), 0644, bytes.NewReader(data))
}
