import os, subprocess, sys, tempfile, time, unittest
from pathlib import Path
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from layer1.onchain_isolated_signer import UnixSocketManifestSigningTransport

class IsolatedSignerDaemonTests(unittest.TestCase):
    def test_daemon_keeps_private_key_out_of_worker_and_signs_over_private_socket(self):
        with tempfile.TemporaryDirectory() as tmp:
            socket_dir = Path(tmp) / "sockdir"; socket_dir.mkdir(mode=0o700)
            key_path = Path(tmp) / "signer.pem"
            private = Ed25519PrivateKey.generate()
            key_path.write_bytes(private.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption()))
            key_path.chmod(0o600)
            socket_path = socket_dir / "sign.sock"
            process = subprocess.Popen([
                sys.executable, "scripts/run_onchain_manifest_signer.py",
                "--socket", str(socket_path), "--private-key", str(key_path),
            ], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            try:
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline and not socket_path.exists() and process.poll() is None:
                    time.sleep(0.02)
                self.assertTrue(socket_path.exists(), "signer daemon failed to create its socket")
                self.assertEqual(os.stat(socket_path).st_mode & 0o777, 0o600)
                signature = UnixSocketManifestSigningTransport(str(socket_path)).sign(b"isolated signing check")
                private.public_key().verify(signature, b"isolated signing check")
            finally:
                process.terminate()
                try: process.wait(timeout=2)
                except subprocess.TimeoutExpired: process.kill(); process.wait(timeout=2)
                if process.stderr: process.stderr.close()

    def test_daemon_rejects_group_or_world_readable_private_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            key_path = Path(tmp) / "key.pem"; key_path.write_text("not a key")
            key_path.chmod(0o644)
            result = subprocess.run([
                sys.executable, "-c",
                "from scripts.run_onchain_manifest_signer import load_private_key; import sys; load_private_key(sys.argv[1])",
                str(key_path),
            ], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("only to its owner", result.stderr)

if __name__ == "__main__": unittest.main()
