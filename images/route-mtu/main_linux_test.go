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

const settings = `{"type":"route-mtu","mtu":1280,"destinations":["10.244.0.0/16","10.96.0.0/12"]}`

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

func TestCheck(t *testing.T) {
	c, nets, err := parse([]byte(settings))
	if err != nil {
		t.Fatal(err)
	}
	link := &netlink.LinkAttrs{Name: "eth0", MTU: 1450}
	gw := net.IPv4(10, 244, 0, 1)
	routes := []netlink.Route{{Gw: gw}, {Dst: nets[0], Gw: gw, MTU: 1280}, {Dst: nets[1], Gw: gw, MTU: 1280}}
	if err := apply(routes, link, nets, c.MTU, true); err != nil {
		t.Fatal(err)
	}
	for _, bad := range [][]netlink.Route{routes[:2], routes[1:], append(routes, routes[0])} {
		if err := apply(bad, link, nets, c.MTU, true); err == nil {
			t.Errorf("accepted %v", bad)
		}
	}
	routes[2].MTU = 1450
	if err := apply(routes, link, nets, c.MTU, true); err == nil {
		t.Fatal("missed MTU drift")
	}
	routes[1].Gw = nil
	if err := apply(routes, link, nets, c.MTU, false); err == nil {
		t.Fatal("overwrote connected route")
	}
}
