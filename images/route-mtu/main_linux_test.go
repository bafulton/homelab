package main

import (
	"bytes"
	"errors"
	"io"
	"net"
	"os"
	"path/filepath"
	"testing"

	"github.com/containernetworking/cni/pkg/skel"
	"github.com/vishvananda/netlink"
)

const settings = `{"type":"route-mtu","routes":[{"cidr":"10.244.0.0/16","mtu":1280},{"cidr":"10.96.0.0/12","mtu":1280},{"cidr":"192.0.2.0/24","mtu":1380}]}`

const legacy = `{"type":"route-mtu","mtu":1280,"destinations":["10.244.0.0/16","10.96.0.0/12"]}`

func TestInstall(t *testing.T) {
	bin := t.TempDir()
	dir := filepath.Join(t.TempDir(), "cbr0")
	for range 2 {
		if err := install(bin, dir, []byte(settings)); err != nil {
			t.Fatal(err)
		}
	}
	exe, err := os.Stat(filepath.Join(bin, plugin))
	if err != nil || exe.Mode().Perm() != 0755 {
		t.Fatalf("installer executable %v: %v", exe, err)
	}
	if err := install(bin, dir, []byte("{}")); err == nil {
		t.Fatal("accepted invalid config")
	}
	data, err := os.ReadFile(filepath.Join(dir, plugin+".conf"))
	if err != nil || string(data) != settings {
		t.Fatalf("config %s: %v", data, err)
	}
}

func TestFailedCopyKeepsOriginal(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, plugin)
	if err := os.WriteFile(path, []byte("old"), 0755); err != nil {
		t.Fatal(err)
	}
	reader, writer := io.Pipe()
	go func() {
		writer.Write([]byte("partial"))
		writer.CloseWithError(errors.New("interrupted"))
	}()
	if err := publish(path, 0755, reader); err == nil {
		t.Fatal("expected copy failure")
	}
	data, err := os.ReadFile(path)
	if err != nil || string(data) != "old" {
		t.Fatalf("corrupted original %q: %v", data, err)
	}
	files, err := os.ReadDir(dir)
	if err != nil || len(files) != 1 {
		t.Fatal("temporary file leaked")
	}
}

func TestRejectInvalidConfig(t *testing.T) {
	for _, bad := range []string{"0.0.0.0/0", "::/0", "10.0.0.1/16", "bad"} {
		data := bytes.ReplaceAll([]byte(settings), []byte("10.244.0.0/16"), []byte(bad))
		if _, _, err := parse(data); err == nil {
			t.Errorf("accepted %s", bad)
		}
	}
	if err := configure(&skel.CmdArgs{StdinData: []byte(settings)}, false); err == nil {
		t.Fatal("missing previous result")
	}
}

func TestInvalidRoutes(t *testing.T) {
	for _, bad := range []string{
		`"routes":[]`,
		`"routes":[{"cidr":"10.0.0.0/8"}]`,
		`"routes":[{"cidr":"10.0.0.0/8","mtu":1279}]`,
		`"routes":[{"cidr":"10.0.0.0/8","mtu":65536}]`,
		`"routes":[{"cidr":"10.0.0.0/8","mtu":1280},{"cidr":"10.0.0.0/8","mtu":1380}]`,
		`"routes":[{"cidr":"10.0.0.0/8","mtu":1280}],"mtu":1380,"destinations":["192.0.2.0/24"]`,
		`"destinations":["192.0.2.0/24"]`,
	} {
		if _, _, err := parse([]byte(`{"type":"route-mtu",` + bad + `}`)); err == nil {
			t.Errorf("accepted %s", bad)
		}
	}
}

func TestPlan(t *testing.T) {
	_, want, err := parse([]byte(settings))
	if err != nil {
		t.Fatal(err)
	}
	link := &netlink.LinkAttrs{Name: "eth0", Index: 7, MTU: 1450}
	gw := net.IPv4(10, 244, 0, 1)
	initial := []netlink.Route{{Gw: gw}}
	changes, err := plan(initial, link, want)
	if err != nil || len(changes) != 3 {
		t.Fatalf("initial plan %v: %v", changes, err)
	}
	for i, mtu := range []int{1280, 1280, 1380} {
		r := changes[i]
		if r.MTU != mtu || r.LinkIndex != 7 || !r.Gw.Equal(gw) {
			t.Errorf("unexpected route %v", r)
		}
	}
	current := append(initial, changes...)
	if diff, err := plan(current, link, want); err != nil || len(diff) != 0 {
		t.Fatalf("repeated plan %v: %v", diff, err)
	}
	_, old, err := parse([]byte(legacy))
	if err != nil || len(old) != 2 {
		t.Fatalf("legacy config %v: %v", old, err)
	}
	if diff, err := plan(current[:3], link, old); err != nil || len(diff) != 0 {
		t.Fatalf("legacy plan %v: %v", diff, err)
	}
	current[3].MTU = 1280
	diff, err := plan(current, link, want)
	if err != nil || len(diff) != 1 || diff[0].Dst.String() != "192.0.2.0/24" || diff[0].MTU != 1380 {
		t.Fatalf("drift plan %v: %v", diff, err)
	}
	for _, bad := range [][]netlink.Route{current[1:], append(current, current[0]), {{Gw: gw}, {Dst: want[2].Dst}}} {
		if diff, err := plan(bad, link, want); err == nil || len(diff) > 0 {
			t.Errorf("accepted conflicting routes %v", bad)
		}
	}
	link.MTU = 1300
	if diff, err := plan(initial, link, want); err == nil || len(diff) > 0 {
		t.Errorf("accepted oversized route %v", diff)
	}
}
