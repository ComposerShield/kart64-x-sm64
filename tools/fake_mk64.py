#!/usr/bin/env python3
"""Stand-in for SpaghettiKart's side of the kart64x handoff (docs/handoff-protocol.md).

Connects to sm64coopdx's standby socket, sends HELLO every 100 ms until READY,
optionally waits, then sends GO with a rectangle and expects SHOWN within 2 s.
Prints timings. Exit code 0 on success.
"""
import argparse
import socket
import sys
import time

PROTOCOL_VERSION = 1
HELLO_INTERVAL_S = 0.1
SHOWN_TIMEOUT_S = 2.0


def log(start: float, message: str) -> None:
    elapsed_ms = (time.monotonic() - start) * 1000.0
    print(f"[fake_mk64 {elapsed_ms:8.1f} ms] {message}", flush=True)


def connect(path: str, timeout_s: float, start: float) -> socket.socket:
    deadline = time.monotonic() + timeout_s
    while True:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.connect(path)
            log(start, f"connected to {path}")
            return sock
        except OSError as error:
            sock.close()
            if time.monotonic() >= deadline:
                raise SystemExit(f"cannot connect to {path}: {error}")
            time.sleep(HELLO_INTERVAL_S)


class LineReader:
    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self.buffer = b""

    def read_line(self, timeout_s: float) -> str | None:
        deadline = time.monotonic() + timeout_s
        while b"\n" not in self.buffer:
            remaining_s = deadline - time.monotonic()
            if remaining_s <= 0:
                return None
            self.sock.settimeout(remaining_s)
            try:
                chunk = self.sock.recv(256)
            except socket.timeout:
                return None
            if not chunk:
                raise SystemExit("server closed the connection")
            self.buffer += chunk
        line, _, self.buffer = self.buffer.partition(b"\n")
        return line.decode("ascii").strip()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sock", default="/tmp/kart64x.sock")
    parser.add_argument("--rect", nargs=4, type=int, metavar=("X", "Y", "W", "H"), default=[0, 0, 1280, 720])
    parser.add_argument("--ready-timeout", type=float, default=60.0, help="seconds to wait for READY")
    parser.add_argument("--go-delay", type=float, default=0.0, help="seconds to wait between READY and GO")
    args = parser.parse_args()

    start = time.monotonic()
    sock = connect(args.sock, args.ready_timeout, start)
    reader = LineReader(sock)

    ready_deadline = time.monotonic() + args.ready_timeout
    hello_count = 0
    while True:
        if time.monotonic() >= ready_deadline:
            log(start, "timed out waiting for READY")
            return 1
        sock.sendall(f"HELLO {PROTOCOL_VERSION}\n".encode("ascii"))
        hello_count += 1
        reply = reader.read_line(HELLO_INTERVAL_S * 5)
        if reply == "READY":
            log(start, f"READY after {hello_count} HELLO(s)")
            break
        if reply != "LOADING":
            log(start, f"unexpected reply to HELLO: {reply!r}")
        time.sleep(HELLO_INTERVAL_S)

    if args.go_delay > 0:
        log(start, f"waiting {args.go_delay:.1f} s before GO")
        time.sleep(args.go_delay)

    x, y, w, h = args.rect
    go_sent = time.monotonic()
    sock.sendall(f"GO {x} {y} {w} {h}\n".encode("ascii"))
    log(start, f"sent GO {x} {y} {w} {h}")

    reply = reader.read_line(SHOWN_TIMEOUT_S)
    go_to_reply_ms = (time.monotonic() - go_sent) * 1000.0
    if reply != "SHOWN":
        log(start, f"expected SHOWN, got {reply!r} after {go_to_reply_ms:.1f} ms")
        return 1
    log(start, f"SHOWN {go_to_reply_ms:.1f} ms after GO")
    sock.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
