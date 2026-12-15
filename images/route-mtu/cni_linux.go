package main

import (
	"fmt"
	"net"
	"os"
	"runtime"

	"github.com/containernetworking/cni/pkg/skel"
	"github.com/containernetworking/cni/pkg/version"
	"github.com/containernetworking/plugins/pkg/ns"
	"github.com/vishvananda/netlink"
)

func runCNI() {
	runtime.LockOSThread()
	// Routes live only on the pod interface. Its removal also removes the routes.
	noop := func(*skel.CmdArgs) error { return nil }
	skel.PluginMainFuncs(skel.CNIFuncs{
		Add:   func(a *skel.CmdArgs) error { return configure(a, false) },
		Check: func(a *skel.CmdArgs) error { return configure(a, true) },
		Del:   noop, GC: noop, Status: noop,
	}, version.PluginSupports("1.0.0", "1.1.0"), "Set pod route MTUs for cluster destinations")
}

func configure(a *skel.CmdArgs, check bool) error {
	c, desired, err := parse(a.StdinData)
	if err != nil {
		return err
	}
	if len(c.PrevResult) == 0 || c.PrevResult[0] != '{' {
		return fmt.Errorf("route-mtu requires a previous CNI result")
	}
	target, err := os.Stat(a.Netns)
	if err != nil {
		return err
	}
	host, err := os.Stat("/proc/self/ns/net")
	if err != nil {
		return err
	}
	if os.SameFile(target, host) {
		return fmt.Errorf("refusing to change the host network namespace")
	}
	err = ns.WithNetNSPath(a.Netns, func(ns.NetNS) error {
		link, err := netlink.LinkByName(a.IfName)
		if err != nil {
			return err
		}
		routes, err := netlink.RouteList(link, netlink.FAMILY_V4)
		if err != nil {
			return err
		}
		changes, err := plan(routes, link.Attrs(), desired)
		if err != nil {
			return err
		}
		for _, r := range changes {
			if check {
				return fmt.Errorf("missing route to %s via %s with MTU %d", r.Dst, r.Gw, r.MTU)
			}
			if err := netlink.RouteReplace(&r); err != nil {
				return fmt.Errorf("setting route to %s: %w", r.Dst, err)
			}
		}
		return nil
	})
	if err != nil {
		return err
	}
	if !check {
		// Preserve addresses, DNS, interfaces and any fields from earlier plugins.
		_, err = os.Stdout.Write(c.PrevResult)
	}
	return err
}

// Validate every destination before changing any routes. ADD and CHECK use
// the same comparison, including each prefix's own MTU.
func plan(routes []netlink.Route, link *netlink.LinkAttrs, desired []netlink.Route) ([]netlink.Route, error) {
	var gw net.IP
	for _, r := range routes {
		if r.Dst == nil || r.Dst.String() == "0.0.0.0/0" {
			if gw != nil {
				return nil, fmt.Errorf("ambiguous IPv4 default on %s", link.Name)
			}
			gw = r.Gw.To4()
		}
	}
	if gw == nil {
		return nil, fmt.Errorf("missing IPv4 gateway on %s", link.Name)
	}
	var changes []netlink.Route
	for _, want := range desired {
		if want.MTU > link.MTU {
			return nil, fmt.Errorf("route to %s requires MTU %d, above %s MTU %d", want.Dst, want.MTU, link.Name, link.MTU)
		}
		found := false
		for _, r := range routes {
			if r.Dst == nil || r.Dst.String() != want.Dst.String() {
				continue
			}
			if !r.Gw.Equal(gw) || r.Priority != 0 {
				return nil, fmt.Errorf("conflicting route to %s", want.Dst)
			}
			found = r.MTU == want.MTU
		}
		if !found {
			want.Gw = gw
			want.LinkIndex = link.Index
			changes = append(changes, want)
		}
	}
	return changes, nil
}
