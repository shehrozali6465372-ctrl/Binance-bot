#!/usr/bin/env python3
"""Isolated Module 9 signer daemon. Run under a dedicated OS account.

The worker account receives only access to the 0600 Unix socket; it must not
read the Ed25519 private-key file. Provision the key and service account out of band.
"""
from __future__ import annotations
import argparse
import base64
import json
import os
import socketserver
import ssl
import stat
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def load_private_key(path: str) -> Ed25519PrivateKey:
    info = os.stat(path, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) & 0o077:
        raise ValueError("signer private key must be a regular file accessible only to its owner")
    raw = Path(path).read_bytes()
    key = serialization.load_pem_private_key(raw, password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("signer private key must be Ed25519")
    return key


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        line = self.rfile.readline(8193)
        try:
            if len(line) > 8192 or not line.endswith(b"\n"):
                raise ValueError
            request = json.loads(line.decode("ascii"))
            if set(request) != {"operation", "payload"} or request["operation"] != "sign":
                raise ValueError
            payload = base64.b64decode(request["payload"], validate=True)
            if not 1 <= len(payload) <= 4096:
                raise ValueError
            signature = self.server.signing_key.sign(payload)
            response = {"ok": True, "signature": base64.b64encode(signature).decode("ascii")}
        except Exception:
            response = {"ok": False, "signature": ""}
        self.wfile.write(json.dumps(response, separators=(",", ":")).encode("ascii") + b"\n")


class SignerServer(socketserver.UnixStreamServer):
    allow_reuse_address = False


class MutualTLSSignerServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = False
    daemon_threads = True
    def __init__(self, address, handler, tls_context, signing_key):
        self.tls_context, self.signing_key = tls_context, signing_key
        super().__init__(address, handler)
    def get_request(self):
        sock, address = super().get_request()
        sock.settimeout(10)
        return self.tls_context.wrap_socket(sock, server_side=True, do_handshake_on_connect=False), address
    def handle_error(self, request, client_address):
        # Failed/missing client certificates are expected hostile/invalid handshakes.
        # Do not print TLS exception details or request metadata to service logs.
        return


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--socket")
    parser.add_argument("--private-key", required=True)
    parser.add_argument("--listen-host", default="127.0.0.1")
    parser.add_argument("--listen-port", type=int)
    parser.add_argument("--tls-cert")
    parser.add_argument("--tls-key")
    parser.add_argument("--client-ca")
    args = parser.parse_args()
    key = load_private_key(args.private_key)
    tls_values = (args.listen_port, args.tls_cert, args.tls_key, args.client_ca)
    if any(tls_values):
        if not all(tls_values) or not 1 <= args.listen_port <= 65535:
            raise SystemExit("mTLS mode requires listen port, server certificate, server key and client CA")
        for path in (args.tls_key, args.client_ca):
            info = os.stat(path, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode) or (path == args.tls_key and stat.S_IMODE(info.st_mode) & 0o077):
                raise SystemExit("TLS private key must be owner-only and TLS trust files must be regular files")
        context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        context.load_cert_chain(args.tls_cert, args.tls_key)
        context.load_verify_locations(cafile=args.client_ca)
        context.verify_mode = ssl.CERT_REQUIRED
        with MutualTLSSignerServer((args.listen_host, args.listen_port), Handler, context, key) as server:
            server.serve_forever(poll_interval=0.5)
        return
    if not args.socket:
        raise SystemExit("Unix mode requires --socket; remote Render mode must use mTLS")
    socket_path = Path(args.socket)
    parent = socket_path.parent
    if not parent.is_dir() or stat.S_IMODE(parent.stat().st_mode) & 0o077:
        raise SystemExit("signer socket directory must exist and be mode 0700")
    if socket_path.exists() or socket_path.is_symlink():
        raise SystemExit("signer socket path already exists; refusing to replace it")
    with SignerServer(str(socket_path), Handler) as server:
        server.signing_key = key
        os.chmod(socket_path, 0o600)
        try:
            server.serve_forever(poll_interval=0.5)
        finally:
            socket_path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
