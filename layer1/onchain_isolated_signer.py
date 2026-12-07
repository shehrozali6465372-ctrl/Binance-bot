"""Unix-domain IPC client for the separately-run Module 9 Ed25519 signer."""
from __future__ import annotations
import base64
import json
import os
import socket


class UnixSocketManifestSigningTransport:
    def __init__(self, socket_path: str, *, timeout_seconds: int = 5):
        if not isinstance(socket_path, str) or not socket_path.startswith("/") or len(socket_path) > 100:
            raise ValueError("isolated signer Unix socket path is invalid")
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int) or not 1 <= timeout_seconds <= 30:
            raise ValueError("isolated signer timeout is invalid")
        self._path, self._timeout = socket_path, timeout_seconds

    def sign(self, payload: bytes) -> bytes:
        if not isinstance(payload, bytes) or not 1 <= len(payload) <= 4096:
            raise ValueError("isolated signer payload must be between 1 and 4096 bytes")
        request = json.dumps({"operation": "sign", "payload": base64.b64encode(payload).decode("ascii")}, separators=(",", ":")).encode() + b"\n"
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                client.settimeout(self._timeout)
                client.connect(self._path)
                client.sendall(request)
                response = bytearray()
                while len(response) <= 1024:
                    chunk = client.recv(1024 - len(response) + 1)
                    if not chunk:
                        break
                    response.extend(chunk)
                    if b"\n" in chunk:
                        break
            if len(response) > 1024 or response.count(b"\n") != 1:
                raise ValueError
            decoded = json.loads(bytes(response).decode("ascii"))
            if not isinstance(decoded, dict) or set(decoded) != {"ok", "signature"}:
                raise ValueError
            signature = base64.b64decode(decoded["signature"], validate=True)
            if (decoded.get("ok") is not True or len(signature) != 64
                    or base64.b64encode(signature).decode("ascii") != decoded["signature"]):
                raise ValueError
            return signature
        except Exception:
            raise ValueError("isolated manifest signer IPC request failed") from None


class MutualTLSManifestSigningTransport:
    """Authenticated remote signer transport with CA and hostname verification."""
    def __init__(self, host: str, port: int, ca_file: str, client_cert_file: str,
                 client_key_file: str, *, timeout_seconds: int = 5):
        import ssl
        if (not isinstance(host, str) or not host or len(host) > 253
                or any(ch.isspace() for ch in host)):
            raise ValueError("isolated signer TLS host is invalid")
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise ValueError("isolated signer TLS port is invalid")
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int) or not 1 <= timeout_seconds <= 30:
            raise ValueError("isolated signer timeout is invalid")
        import stat
        for path in (ca_file, client_cert_file, client_key_file):
            try:
                info = os.stat(path, follow_symlinks=False)
            except Exception:
                raise ValueError("isolated signer TLS certificate path is invalid") from None
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("isolated signer TLS certificate path is invalid")
            if path == client_key_file and stat.S_IMODE(info.st_mode) & 0o077:
                raise ValueError("isolated signer TLS client private key must be owner-only")
        context = ssl.create_default_context(ssl.Purpose.SERVER_AUTH, cafile=ca_file)
        context.check_hostname = True
        context.verify_mode = ssl.CERT_REQUIRED
        context.load_cert_chain(certfile=client_cert_file, keyfile=client_key_file)
        self._host, self._port, self._timeout, self._context = host, port, timeout_seconds, context

    def sign(self, payload: bytes) -> bytes:
        import ssl
        if not isinstance(payload, bytes) or not 1 <= len(payload) <= 4096:
            raise ValueError("isolated signer payload must be between 1 and 4096 bytes")
        request = json.dumps({"operation": "sign", "payload": base64.b64encode(payload).decode("ascii")}, separators=(",", ":")).encode("ascii") + b"\n"
        try:
            with socket.create_connection((self._host, self._port), timeout=self._timeout) as raw:
                raw.settimeout(self._timeout)
                with self._context.wrap_socket(raw, server_hostname=self._host) as client:
                    client.sendall(request)
                    response = bytearray()
                    while len(response) <= 1024:
                        chunk = client.recv(1024 - len(response) + 1)
                        if not chunk:
                            break
                        response.extend(chunk)
                        if b"\n" in chunk:
                            break
            if len(response) > 1024 or response.count(b"\n") != 1:
                raise ValueError
            decoded = json.loads(bytes(response).decode("ascii"))
            if not isinstance(decoded, dict) or set(decoded) != {"ok", "signature"}:
                raise ValueError
            signature = base64.b64decode(decoded["signature"], validate=True)
            if (decoded.get("ok") is not True or len(signature) != 64
                    or base64.b64encode(signature).decode("ascii") != decoded["signature"]):
                raise ValueError
            return signature
        except Exception:
            raise ValueError("isolated manifest signer TLS request failed") from None
