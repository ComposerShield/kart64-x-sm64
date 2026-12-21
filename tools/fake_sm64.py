#!/usr/bin/env python3
"""Stand-in for sm64coopdx's side of the kart64x handoff (docs/handoff-protocol.md).

Listens on a Unix socket, answers HELLO with READY (or LOADING for the first
--loading-replies HELLOs) and GO with SHOWN (after --shown-delay seconds), and
logs every message with a timestamp. Prints "[kart64x] READY" once listening,
like the real standby mode. Serves connections one after another until killed,
or exits after the first SHOWN with --once.
"""
import argparse
import os
import socket
import sys
import time

PROTOCOL_VERSION = "1"


class Logger:
    def __init__(self) -> None:
        self.start = time.monotonic()

    def __call__(self, message: str) -> None:
        elapsed_ms = (time.monotonic() - self.start) * 1000.0
        wall = time.strftime("%H:%M:%S")
        print(f"[fake_sm64 {wall} +{elapsed_ms:9.1f} ms] {message}", flush=True)


def serve_connection(conn: socket.socket, args: argparse.Namespace, log: Logger) -> bool:
    """Handles one client. Returns True if a GO/SHOWN exchange completed."""
    buffer = b""
    hello_count = 0
    while True:
        chunk = conn.recv(256)
        if not chunk:
            log("client closed the connection")
            return False
        buffer += chunk
        while b"\n" in buffer:
            raw_line, _, buffer = buffer.partition(b"\n")
            line = raw_line.decode("ascii", errors="replace").strip()
            log(f"<- {line}")
            words = line.split()
            if not words:
                continue
            if words[0] == "HELLO":
                hello_count += 1
                if len(words) != 2 or words[1] != PROTOCOL_VERSION:
                    log(f"unexpected protocol version in '{line}'")
                reply = "LOADING" if hello_count <= args.loading_replies else "READY"
            elif words[0] == "GO":
                if len(words) != 5 or not all(w.lstrip("-").isdigit() for w in words[1:]):
                    log(f"malformed GO: '{line}'")
                if args.close_after_go:
                    log("closing the connection after GO (--close-after-go)")
                    return False
                if args.no_shown:
                    log("not answering GO (--no-shown)")
                    continue
                time.sleep(args.shown_delay)
                reply = "SHOWN"
            else:
                log(f"unknown message '{line}'")
                continue
            conn.sendall((reply + "\n").encode("ascii"))
            log(f"-> {reply}")
            if reply == "SHOWN":
                return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sock", default=os.environ.get("KART64X_SOCK", "/tmp/kart64x.sock"))
    parser.add_argument("--loading-replies", type=int, default=0, help="answer the first N HELLOs with LOADING")
    parser.add_argument("--shown-delay", type=float, default=0.05, help="seconds between GO and SHOWN")
    parser.add_argument("--no-shown", action="store_true", help="never answer GO (tests MK64's SHOWN timeout)")
    parser.add_argument("--close-after-go", action="store_true",
                        help="close the socket as soon as GO arrives (tests MK64's failure path)")
    parser.add_argument("--once", action="store_true", help="exit after the first completed GO/SHOWN")
    args = parser.parse_args()

    log = Logger()
    if os.path.exists(args.sock):
        os.unlink(args.sock)
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(args.sock)
    server.listen(1)
    log(f"listening on {args.sock}")
    print("[kart64x] READY", flush=True)

    try:
        while True:
            conn, _ = server.accept()
            log("client connected")
            with conn:
                completed = serve_connection(conn, args, log)
            if completed and args.once:
                return 0
    except KeyboardInterrupt:
        return 0
    finally:
        server.close()
        if os.path.exists(args.sock):
            os.unlink(args.sock)


if __name__ == "__main__":
    sys.exit(main())
