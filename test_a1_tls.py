"""Offline printer trust policy checks; never connect to a printer."""
import contextlib
import io
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch
import a1_tls

class TrustTests(unittest.TestCase):
    def setUp(self):
        # Echte Pin-Datei des Benutzers darf die Tests nie beeinflussen.
        p = patch.object(a1_tls, 'PIN_DATEI', Path('/nonexistent/a1-ca.pem'))
        p.start()
        self.addCleanup(p.stop)
    def test_system_default_verifies_chain_and_hostname(self):
        with patch.dict(os.environ, {}, clear=True):
            ctx = a1_tls.tls_context()
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)
    def test_protected_independent_ca_preserves_verification(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'ca.pem'
            path.write_bytes(Path('/etc/ssl/certs/ca-certificates.crt').read_bytes())
            path.chmod(0o600)
            with patch.dict(os.environ, {'BAMBU_A1_TLS_CA_FILE':str(path)}, clear=True):
                ctx = a1_tls.tls_context()
            self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(ctx.check_hostname)
    def test_symlink_ca_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'ca.pem';path.symlink_to('/etc/ssl/certs/ca-certificates.crt')
            with patch.dict(os.environ, {'BAMBU_A1_TLS_CA_FILE':str(path)}, clear=True), self.assertRaises(OSError):
                a1_tls.tls_context()
    def test_mutable_ca_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'ca.pem';path.write_text('invalid');path.chmod(0o660)
            with patch.dict(os.environ, {'BAMBU_A1_TLS_CA_FILE':str(path)}, clear=True), self.assertRaises(RuntimeError):
                a1_tls.tls_context()
    def test_invalid_bundle_or_relative_path_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'ca.pem';path.write_text('invalid');path.chmod(0o600)
            for configured in [str(path),'relative.pem']:
                with patch.dict(os.environ, {'BAMBU_A1_TLS_CA_FILE':configured}, clear=True), self.assertRaises(RuntimeError):
                    a1_tls.tls_context()


# ---------------------------------------------------------------------------
#  Pinning: synthetische Zertifikate (openssl) und lokaler TLS-Server auf 127.0.0.1.
#  Kein Druckerzugriff, kein Netz ausser Loopback.
# ---------------------------------------------------------------------------
def _sh(*args):
    subprocess.run(args, check=True, capture_output=True)


def _leaf(verz, ca, name, cn, san=None):
    """Blattzertifikat von `ca` (ca=(pem,key)) -> (pem, key)."""
    key, csr, pem, ext = (verz / (name + s) for s in ('.key', '.csr', '.pem', '.ext'))
    _sh('openssl', 'req', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:prime256v1',
        '-nodes', '-keyout', str(key), '-out', str(csr), '-subj', '/CN=' + cn)
    ext.write_text('basicConstraints=CA:FALSE\n' + ('subjectAltName=' + san + '\n' if san else ''))
    _sh('openssl', 'x509', '-req', '-in', str(csr), '-CA', str(ca[0]), '-CAkey', str(ca[1]),
        '-CAcreateserial', '-out', str(pem), '-days', '2', '-extfile', str(ext))
    return pem, key


class _Server:
    def __init__(self, pem, key):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(str(pem), str(key))
        self.sock = socket.socket()
        self.sock.bind(('127.0.0.1', 0))
        self.sock.listen(8)
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self._stop = False
        self._ctx = ctx
        self._t = threading.Thread(target=self._run, daemon=True)
        self._t.start()

    def _run(self):
        while not self._stop:
            try:
                c, _ = self.sock.accept()
            except OSError:
                continue
            try:
                c.settimeout(2)
                with self._ctx.wrap_socket(c, server_side=True) as s:
                    s.recv(1)
            except (OSError, ssl.SSLError):
                pass

    def close(self):
        self._stop = True
        self._t.join(2)
        self.sock.close()


@unittest.skipUnless(shutil.which('openssl'), 'openssl fehlt')
class PinningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        v = Path(cls.tmp.name)
        ca_pem, ca_key = v / 'ca.pem', v / 'ca.key'
        _sh('openssl', 'req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:prime256v1',
            '-nodes', '-keyout', str(ca_key), '-out', str(ca_pem), '-days', '2',
            '-subj', '/CN=Test-CA', '-addext', 'basicConstraints=critical,CA:TRUE',
            '-addext', 'keyUsage=critical,keyCertSign')
        cls.ca = (ca_pem, ca_key)
        cls.a = _leaf(v, cls.ca, 'a', 'SERIAL-A')                       # wie Bambu: CN, keine IP-SAN
        cls.b = _leaf(v, cls.ca, 'b', 'SERIAL-A')                       # gleicher Name, gleiche CA, anderer Schluessel
        cls.c = _leaf(v, cls.ca, 'c', 'SERIAL-C', 'IP:127.0.0.1')       # mit IP-SAN
        cls.srv_a = _Server(*cls.a)
        cls.srv_b = _Server(*cls.b)
        cls.srv_c = _Server(*cls.c)

    @classmethod
    def tearDownClass(cls):
        for s in (cls.srv_a, cls.srv_b, cls.srv_c):
            s.close()
        cls.tmp.cleanup()

    def setUp(self):
        self.work = tempfile.TemporaryDirectory()
        self.pin = Path(self.work.name) / 'bambu' / 'a1-ca.pem'
        self.addCleanup(self.work.cleanup)
        p = patch.object(a1_tls, 'PIN_DATEI', self.pin)
        p.start()
        self.addCleanup(p.stop)

    @staticmethod
    def _der(pem):
        return ssl.PEM_cert_to_DER_cert(Path(pem).read_text())

    @staticmethod
    def _connect(ctx, port):
        with socket.create_connection(('127.0.0.1', port), timeout=3) as raw:
            with ctx.wrap_socket(raw, server_hostname='127.0.0.1') as s:
                s.sendall(b'x')

    def _pin_ctx(self):
        with patch.object(a1_tls, 'PIN_DATEI', self.pin), \
                patch.dict(os.environ, {'BAMBU_A1_TLS_CA_FILE': str(self.pin)}, clear=True):
            return a1_tls.tls_context()

    def test_abruf_liefert_blattzertifikat_und_info(self):
        der = a1_tls.zertifikat_holen('127.0.0.1', self.srv_a.port)
        self.assertEqual(der, self._der(self.a[0]))
        info = a1_tls.zertifikat_info(der)
        self.assertIn('SERIAL-A', info['subject'])
        self.assertIn('Test-CA', info['issuer'])
        self.assertFalse(info['selbstsigniert'])
        self.assertFalse(info['abgelaufen'])
        self.assertEqual(len(a1_tls.fingerprint(der).split(':')), 32)

    def test_schreiben_rechte_und_kein_ueberschreiben(self):
        der_a, der_b = self._der(self.a[0]), self._der(self.b[0])
        self.assertEqual(a1_tls.pin_schreiben([der_a], self.pin), 'neu')
        self.assertEqual(self.pin.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.pin.parent.stat().st_mode & 0o777, 0o700)
        vorher = self.pin.read_bytes()
        self.assertEqual(a1_tls.pin_schreiben([der_a], self.pin), 'bestaetigt')
        with self.assertRaises(RuntimeError) as f:
            a1_tls.pin_schreiben([der_b], self.pin)
        self.assertIn('WARNUNG', str(f.exception))
        self.assertEqual(self.pin.read_bytes(), vorher)
        self.assertEqual([p.name for p in self.pin.parent.iterdir()], ['a1-ca.pem'])

    def test_pin_modus_akzeptiert_gepinntes_zertifikat_ohne_ip_san(self):
        a1_tls.pin_schreiben([self._der(self.a[0])], self.pin)
        ctx = self._pin_ctx()
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self._connect(ctx, self.srv_a.port)      # darf nicht werfen

    def test_pin_modus_lehnt_anderes_zertifikat_derselben_ca_ab(self):
        a1_tls.pin_schreiben([self._der(self.a[0])], self.pin)
        with self.assertRaises(ssl.SSLCertVerificationError):
            self._connect(self._pin_ctx(), self.srv_b.port)
        with self.assertRaises(ssl.SSLCertVerificationError):
            self._connect(self._pin_ctx(), self.srv_c.port)

    def test_vorhandene_pin_datei_gilt_ohne_umgebungsvariable(self):
        a1_tls.pin_schreiben([self._der(self.a[0])], self.pin)
        with patch.object(a1_tls, 'PIN_DATEI', self.pin), patch.dict(os.environ, {}, clear=True):
            ctx = a1_tls.tls_context()
        self._connect(ctx, self.srv_a.port)

    def test_ohne_pin_scheitert_unbekanntes_zertifikat(self):
        with patch.dict(os.environ, {}, clear=True):
            ctx = a1_tls.tls_context()
        with self.assertRaises(ssl.SSLCertVerificationError):
            self._connect(ctx, self.srv_a.port)

    def test_fremde_ca_datei_behaelt_hostnamenpruefung(self):
        ca = Path(self.work.name) / 'ca.pem'
        ca.write_bytes(Path(self.ca[0]).read_bytes())
        ca.chmod(0o600)
        with patch.dict(os.environ, {'BAMBU_A1_TLS_CA_FILE': str(ca)}, clear=True):
            ctx = a1_tls.tls_context()
        self.assertTrue(ctx.check_hostname)
        self._connect(ctx, self.srv_c.port)               # IP-SAN passt
        with self.assertRaises(ssl.SSLCertVerificationError):
            self._connect(ctx, self.srv_a.port)           # Kette ok, aber keine IP-SAN

    def test_pin_datei_ohne_zertifikat_wird_abgelehnt(self):
        self.pin.parent.mkdir(mode=0o700)
        self.pin.write_text('')
        self.pin.chmod(0o600)
        with self.assertRaises(RuntimeError):
            self._pin_ctx()

    def _ablauf(self, port, **kw):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = a1_tls.pin_ablauf('127.0.0.1', ports=(port,), datei=self.pin, timeout=3, **kw)
        return rc, out.getvalue(), err.getvalue()

    def test_ablauf_ja_speichert_und_zeigt_fingerprint(self):
        rc, out, _ = self._ablauf(self.srv_a.port, ja=True)
        self.assertEqual(rc, 0)
        self.assertIn(a1_tls.fingerprint(self._der(self.a[0])), out)
        self.assertTrue(self.pin.exists())
        rc, out, _ = self._ablauf(self.srv_a.port, ja=True)       # zweiter Lauf: still bestaetigt
        self.assertEqual(rc, 0)
        self.assertIn('nichts geaendert', out)

    def test_ablauf_ohne_bestaetigung_speichert_nichts(self):
        rc, _, _ = self._ablauf(self.srv_a.port, eingabe=lambda _p: 'nein')
        self.assertEqual(rc, 1)
        self.assertFalse(self.pin.exists())
        rc, _, _ = self._ablauf(self.srv_a.port, eingabe=lambda _p: 'ja')
        self.assertEqual(rc, 0)
        self.assertTrue(self.pin.exists())

    def test_ablauf_geaendertes_zertifikat_bricht_ab(self):
        self._ablauf(self.srv_a.port, ja=True)
        vorher = self.pin.read_bytes()
        rc, _, err = self._ablauf(self.srv_b.port, ja=True)
        self.assertEqual(rc, 1)
        self.assertIn('WARNUNG', err)
        self.assertEqual(self.pin.read_bytes(), vorher)

    def test_ablauf_unerreichbar(self):
        s = socket.socket()
        s.bind(('127.0.0.1', 0))
        port = s.getsockname()[1]
        s.close()
        rc, _, err = self._ablauf(port, ja=True)
        self.assertEqual(rc, 1)
        self.assertFalse(self.pin.exists())
        self.assertIn('nichts gespeichert', err)


if __name__ == '__main__':
    unittest.main()
