import os, socket, ssl, subprocess, sys, tempfile, time, unittest
from pathlib import Path
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from layer1.onchain_isolated_signer import MutualTLSManifestSigningTransport

class MutualTLSSignerDaemonTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.root = Path(self.tmp.name)
        self._openssl('req','-x509','-newkey','rsa:2048','-nodes','-keyout',str(self.root/'ca.key'),'-out',str(self.root/'ca.crt'),'-days','1','-subj','/CN=test-ca')
        self._cert('server','DNS:localhost','serverAuth')
        self._cert('client',None,'clientAuth')
        self.signing_key = Ed25519PrivateKey.generate()
        self.signing_key_path = self.root/'signer.pem'
        self.signing_key_path.write_bytes(self.signing_key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption()))
        self.signing_key_path.chmod(0o600)
        probe = socket.socket(); probe.bind(('127.0.0.1',0)); self.port = probe.getsockname()[1]; probe.close()
        self.process = subprocess.Popen([sys.executable,'scripts/run_onchain_manifest_signer.py','--private-key',str(self.signing_key_path),'--listen-host','127.0.0.1','--listen-port',str(self.port),'--tls-cert',str(self.root/'server.crt'),'--tls-key',str(self.root/'server.key'),'--client-ca',str(self.root/'ca.crt')],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    def tearDown(self):
        if getattr(self,'process',None) and self.process.poll() is None:
            self.process.terminate()
            try: self.process.wait(timeout=3)
            except subprocess.TimeoutExpired: self.process.kill(); self.process.wait(timeout=3)
        self.tmp.cleanup()
    def _openssl(self,*args): subprocess.run(['openssl',*args],check=True,capture_output=True)
    def _cert(self,name,san,usage):
        self._openssl('req','-newkey','rsa:2048','-nodes','-keyout',str(self.root/f'{name}.key'),'-out',str(self.root/f'{name}.csr'),'-subj',f'/CN={name}')
        ext=self.root/f'{name}.ext'; ext.write_text((f'subjectAltName={san}\n' if san else '')+f'extendedKeyUsage={usage}\n')
        self._openssl('x509','-req','-in',str(self.root/f'{name}.csr'),'-CA',str(self.root/'ca.crt'),'-CAkey',str(self.root/'ca.key'),'-CAcreateserial','-out',str(self.root/f'{name}.crt'),'-days','1','-extfile',str(ext))
        os.chmod(self.root/f'{name}.key',0o600)
    def test_real_signer_daemon_requires_mtls_and_returns_verifiable_signature(self):
        deadline=time.monotonic()+5
        while time.monotonic()<deadline and self.process.poll() is None:
            try:
                transport=MutualTLSManifestSigningTransport('localhost',self.port,str(self.root/'ca.crt'),str(self.root/'client.crt'),str(self.root/'client.key'))
                signature=transport.sign(b'production signer integration test')
                self.signing_key.public_key().verify(signature,b'production signer integration test')
                return
            except ValueError:
                time.sleep(.05)
        self.fail('mTLS signer daemon did not complete authenticated signing')
    def test_client_private_key_permissions_are_enforced(self):
        os.chmod(self.root/'client.key',0o644)
        with self.assertRaisesRegex(ValueError,'client private key must be owner-only'):
            MutualTLSManifestSigningTransport('localhost',self.port,str(self.root/'ca.crt'),str(self.root/'client.crt'),str(self.root/'client.key'))

if __name__=='__main__': unittest.main()
