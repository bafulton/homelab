"""IPv4 selection for Talos discovery and direct LAN management."""
import ipaddress
import sys


def subnet(address, mask=None):
    if mask is not None:  # macOS ifconfig prints a hexadecimal mask
        address = f"{address}/{ipaddress.IPv4Address(int(mask, 16))}"
    elif "/" not in address:
        raise ValueError("Expected an IPv4 address with a prefix length")
    return ipaddress.IPv4Network(address, strict=False)


def local_ip(network, addresses):
    matches = [ip for ip in map(ipaddress.ip_address, addresses) if ip in network]
    if len(matches) > 1:
        raise ValueError("Multiple LAN InternalIPs")
    return matches[0] if matches else ""


if __name__ == "__main__":
    try:
        action, address, *args = sys.argv[1:]
        if action == "subnet":
            print(subnet(address, *args))
        elif action == "hosts":
            for host in subnet(address).hosts():
                print(host)
        elif action == "local":
            print(local_ip(subnet(address), sys.stdin.read().split()))
        else:
            raise ValueError("Unknown network action")
    except ValueError as exc:
        sys.exit(str(exc))
