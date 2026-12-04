import base64, json, os, socket, socketserver, ssl, subprocess, tempfile, threading, unittest
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from layer1.onchain_isolated_signer import MutualTLSManifestSigningTransport

class TLSRequestHandler(socketserver.StreamRequestHandler):
    def handle(self):
        request = json.loads(self.rfile.readline(8193).decode('ascii'))
        payload = base64.b64decode(request['payload'], validate=True)
        signature = self.server.signing_key.sign(payload)
        self.wfile.write(json.dumps({'ok': True, 'signature': base64.b64encode(signature).decode('ascii')}).encode() + b'\n')

class TLSServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    def __init__(self, address, handler, context, key):
        self.context, self.signing_key = context, key
        super().__init__(address, handler)
    def get_request(self):
        sock, address = super().get_request()
        try:
            sock.settimeout(5)
            return self.context.wrap_socket(sock, server_side=True, do_handshake_on_connect=False), address
        except Exception:
            sock.close()
            raise
    def handle_error(self, request, client_address):
        return

class MutualTLSSignerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._make_ca('ca')
        self._make_cert('server', 'DNS:localhost', 'ca')
        self._make_cert('client', None, 'ca', client=True)
        self.key = Ed25519PrivateKey.generate()
        context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        context.load_cert_chain(str(self.root/'server.crt'), str(self.root/'server.key'))
        context.load_verify_locations(cafile=str(self.root/'ca.crt'))
        context.verify_mode = ssl.CERT_REQUIRED
        self.server = TLSServer(('127.0.0.1', 0), TLSRequestHandler, context, self.key)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True); self.thread.start()
    def tearDown(self):
        self.server.shutdown(); self.server.server_close(); self.thread.join(2); self.tmp.cleanup()
    def _openssl(self, *args):
        subprocess.run(['openssl', *args], check=True, capture_output=True)
    def _make_ca(self, name):
        self._openssl('req','-x509','-newkey','rsa:2048','-nodes','-keyout',f'{self.root/name}.key','-out',f'{self.root/name}.crt','-days','1','-subj',f'/CN={name}')
    def _make_cert(self, name, san, ca, client=False):
        self._openssl('req','-newkey','rsa:2048','-nodes','-keyout',f'{self.root/name}.key','-out',f'{self.root/name}.csr','-subj',f'/CN={name}')
        os.chmod(self.root/f'{name}.key',0o600)
        ext = self.root/f'{name}.ext'
        ext.write_text(('subjectAltName='+san+'\n' if san else '') + ('extendedKeyUsage=clientAuth\n' if client else 'extendedKeyUsage=serverAuth\n'))
        self._openssl('x509','-req','-in',f'{self.root/name}.csr','-CA',f'{self.root/ca}.crt','-CAkey',f'{self.root/ca}.key','-CAcreateserial','-out',f'{self.root/name}.crt','-days','1','-extfile',str(ext))
    def _transport(self, ca='ca.crt', host='localhost'):
        return MutualTLSManifestSigningTransport(host, self.server.server_address[1], str(self.root/ca), str(self.root/'client.crt'), str(self.root/'client.key'))
    def test_mtls_round_trips_signature_with_server_and_client_cert_validation(self):
        payload = b'manifest bytes'
        signature = self._transport().sign(payload)
        self.key.public_key().verify(signature, payload)
    def test_rejects_untrusted_server_certificate(self):
        self._make_ca('other')
        with self.assertRaisesRegex(ValueError, 'signer TLS request failed'):
            self._transport('other.crt').sign(b'manifest')
    def test_rejects_server_hostname_mismatch(self):
        with self.assertRaisesRegex(ValueError, 'signer TLS request failed'):
            self._transport(host='127.0.0.1').sign(b'manifest')

    def test_rejects_invalid_payload_before_network(self):
        with self.assertRaisesRegex(ValueError, 'payload'):
            self._transport().sign(b'')

if __name__ == '__main__': unittest.main()
