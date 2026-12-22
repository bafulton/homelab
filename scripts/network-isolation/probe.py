"""Runs inside disposable Python pods. Only a TCP connect timeout counts as a drop."""
import concurrent.futures
import json
import os
import selectors
import socket
import sys
import time


def serve():
    poll = selectors.DefaultSelector()
    for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
        sock = socket.socket(socket.AF_INET, kind)
        sock.bind(("0.0.0.0", 8080))
        if kind == socket.SOCK_STREAM:
            sock.listen()
        poll.register(sock, selectors.EVENT_READ)
    while True:
        for key, _ in poll.select():
            sock = key.fileobj
            if sock.type == socket.SOCK_STREAM:
                conn, _ = sock.accept()
                conn.close()
            else:
                data, peer = sock.recvfrom(2048)
                sock.sendto(data, peer)


def check(address, protocol, blocked):
    if protocol == "TCP":
        try:
            socket.create_connection((address, 8080), timeout=3).close()
        except TimeoutError:
            if blocked:
                return
            raise
        if blocked:
            raise RuntimeError("unexpected TCP connection")
    else:
        # Exceeds the remote 1280-byte route MTU, fits a 1450-byte pod link.
        payload = os.urandom(1350)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(3)
            sock.connect((address, 8080))
            sock.send(payload)
            if sock.recv(2048) != payload:
                raise RuntimeError("incorrect UDP echo")


def run(targets, blocked):
    def probe(item):
        label, address, protocol = item
        # Retry only expected allows. A transport error cannot prove isolation.
        attempts = 1 if blocked and protocol == "TCP" else 2
        for attempt in range(attempts):
            try:
                check(address, protocol, blocked)
                return None
            except (OSError, RuntimeError) as error:
                if attempt + 1 == attempts:
                    return f"{label} {address} {protocol}: {error}"
                time.sleep(1)

    jobs = [(label, address, protocol) for label, address in targets.items()
            for protocol in ("TCP", "UDP")]
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        return [error for error in pool.map(probe, jobs) if error]


if __name__ == "__main__":
    if sys.argv[1] == "server":
        serve()
    else:
        socket.gethostbyname("kubernetes.default.svc.cluster.local")
        print(json.dumps(run(json.loads(sys.argv[2]), sys.argv[1] == "blocked")))
