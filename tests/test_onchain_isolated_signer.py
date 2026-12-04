import base64, json, os, socket, tempfile, threading, unittest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from layer1.onchain_isolated_signer import UnixSocketManifestSigningTransport

class IsolatedSignerTransportTests(unittest.TestCase):
    def test_unix_socket_transport_round_trips_signature(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "sign.sock")
            key = Ed25519PrivateKey.generate()
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM); server.bind(path); server.listen(1)
            def serve():
                conn, _ = server.accept()
                with conn:
                    request = json.loads(conn.makefile("rb").readline())
                    payload = base64.b64decode(request["payload"], validate=True)
                    response = {"ok": True, "signature": base64.b64encode(key.sign(payload)).decode()}
                    conn.sendall(json.dumps(response).encode() + b"\n")
                server.close()
            thread = threading.Thread(target=serve); thread.start()
            signature = UnixSocketManifestSigningTransport(path).sign(b"test message")
            key.public_key().verify(signature, b"test message")
            thread.join(timeout=2)
            self.assertFalse(thread.is_alive())

    def test_rejects_oversized_payload_and_invalid_socket_path(self):
        with self.assertRaisesRegex(ValueError, "payload"):
            UnixSocketManifestSigningTransport("/tmp/signer.sock").sign(b"x" * 4097)
        with self.assertRaisesRegex(ValueError, "socket path"):
            UnixSocketManifestSigningTransport("relative.sock")

if __name__ == "__main__": unittest.main()
