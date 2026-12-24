// route-mtu runs once as an installer, then as a chained CNI plugin.
package main

import (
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
}

func parse(data []byte) (config, []netlink.Route, error) {
	var c config
	if err := json.Unmarshal(data, &c); err != nil {
		return c, nil, err
	}
	if c.Type != plugin {
		return c, nil, fmt.Errorf("expected type %s", plugin)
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
		if err := install("/host/bin", []byte(os.Args[2])); err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		return
	}
	runCNI()
}

// Validate the configuration the conflist will carry, so a bad one fails the
// init container instead of every pod's network setup, then copy this binary
// into the CNI plugin directory.
func install(bin string, data []byte) error {
	if _, _, err := parse(data); err != nil {
		return err
	}
	self, err := os.Open("/proc/self/exe")
	if err != nil {
		return err
	}
	defer self.Close()
	return publish(filepath.Join(bin, plugin), 0755, self)
}
