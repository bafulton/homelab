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
)

const plugin = "route-mtu"

type config struct {
	Type         string          `json:"type"`
	MTU          int             `json:"mtu"`
	Destinations []string        `json:"destinations"`
	PrevResult   json.RawMessage `json:"prevResult,omitempty"`
}

func parse(data []byte) (config, []*net.IPNet, error) {
	var c config
	if err := json.Unmarshal(data, &c); err != nil {
		return c, nil, err
	}
	if c.Type != plugin || c.MTU < 1280 || c.MTU > 65535 || len(c.Destinations) == 0 {
		return c, nil, fmt.Errorf("expected type %s, MTU 1280..65535 and IPv4 destinations", plugin)
	}
	var networks []*net.IPNet
	for _, s := range c.Destinations {
		ip, n, err := net.ParseCIDR(s)
		if err != nil || len(n.Mask) != 4 || n.String() == "0.0.0.0/0" || !ip.Equal(n.IP) {
			return c, nil, fmt.Errorf("expected a non-default IPv4 network, got %q", s)
		}
		networks = append(networks, n)
	}
	return c, networks, nil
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
