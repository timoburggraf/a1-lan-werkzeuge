"""Verifizierte TLS-Verbindungen zum Bambu A1 (Kamera, FTPS, MQTT) - fail-closed.

Zwei Vertrauenswege:

1. System-Vertrauen (Standard) plus optional eine unabhaengig beschaffte,
   geschuetzte CA-Datei in BAMBU_A1_TLS_CA_FILE. Kette UND Hostname/IP werden
   geprueft.

2. Gepinntes Druckerzertifikat (a1-ca.pem, siehe unten). Der A1 praesentiert ein
   herstellersigniertes bzw. selbstsigniertes Zertifikat, das in keinem
   Systemstore steht; Weg 1 allein scheitert daher an der Kette.

   Das Pinning ist ein AUSDRUECKLICHER, MANUELLER Schritt (Trust on first use mit
   Anzeige), kein Automatismus:

       python3 a1_tls.py --pin            # zeigt Zertifikat, fragt nach
       python3 a1_tls.py --pin --ja       # ohne Rueckfrage uebernehmen

   Dabei wird ueber TLS NUR der Handshake ausgefuehrt (keine Zugangsdaten, kein
   Anmeldepaket, kein MQTT-CONNECT). Gespeichert wird das praesentierte
   BLATTZERTIFIKAT (je Port: 8883 MQTT, 990 FTPS, 6000 Kamera) als PEM in
   ~/.local/state/project-vault/bambu/a1-ca.pem (Verzeichnis 0700, Datei 0600).
   Existiert die Datei, wird nie ueberschrieben: nur bei identischem SHA-256-
   Fingerprint stille Bestaetigung, sonst Abbruch mit Warnung.

Hostname-Pruefung bei gepinntem Zertifikat (wichtig):
   Bambu-Geraetezertifikate tragen als Subject die Seriennummer (CN) und nach
   bisheriger Kenntnis KEINE IP-SAN; die Verbindung laeuft aber ueber die IP.
   Eine Hostname-Pruefung gegen die IP kann daher nicht bestehen. Im Pin-Modus
   wird sie deshalb ersetzt, NICHT ersatzlos gestrichen: Vertrauensanker ist
   genau das gepinnte Blattzertifikat (VERIFY_X509_PARTIAL_CHAIN, kein
   System-Vertrauen), verify_mode bleibt CERT_REQUIRED. OpenSSL akzeptiert dann
   nur ein praesentiertes Zertifikat, das mit dem gepinnten identisch ist
   (inkl. Zeitgueltigkeit; ohne den privaten Schluessel kann es im Handshake
   niemand vorweisen). Ein anderes Zertifikat derselben CA oder mit gleichem
   Namen wird abgelehnt (Test vorhanden). Die Identitaet haengt also am
   Fingerprint, nicht am Namen.
   Existiert die Pin-Datei und ist BAMBU_A1_TLS_CA_FILE nicht gesetzt, wird sie
   automatisch verwendet (lauf.sh exportiert sie zusaetzlich ausdruecklich).
   Der Modus gilt NUR, wenn BAMBU_A1_TLS_CA_FILE genau auf die Pin-Datei zeigt;
   jede andere CA-Datei behaelt die volle Kette+Hostname-Pruefung.
"""
import argparse
import datetime
import hashlib
import os
from pathlib import Path
import socket
import ssl
import stat
import subprocess
import sys

PIN_VERZ = Path.home() / '.local/state/project-vault/bambu'
PIN_DATEI = PIN_VERZ / 'a1-ca.pem'
PIN_PORTS = (8883, 990, 6000)   # MQTT, implizites FTPS, Kamera
_PORT_NAMEN = {8883: 'MQTT', 990: 'FTPS', 6000: 'Kamera'}
_MAX_PEM = 1024 * 1024


# ---------------------------------------------------------------------------
#  Kontext fuer alle Verbindungen
# ---------------------------------------------------------------------------
def _pem_lesen(path):
    """Geschuetzte, regulaere, eigene Datei lesen (kein Symlink, nicht gruppen-/welt-schreibbar)."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as source:
        info = os.fstat(source.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, os.getuid())
                or info.st_mode & 0o022):
            raise RuntimeError('Printer CA must be a protected trusted regular file.')
        pem = source.read(_MAX_PEM + 1)
    if len(pem) > _MAX_PEM or b'PRIVATE KEY' in pem:
        raise RuntimeError('Printer CA must contain certificates only.')
    return pem


def _ist_pin_datei(path):
    try:
        return os.path.abspath(path) == os.path.abspath(PIN_DATEI)
    except (OSError, ValueError):
        return False


def tls_context():
    configured = os.environ.get('BAMBU_A1_TLS_CA_FILE')
    if not configured and os.path.lexists(PIN_DATEI):
        # Vorhandene, ausdruecklich gepinnte Datei gilt auch fuer Aufrufer ohne
        # lauf.sh (skip.sh, sperre.sh, quittierer.sh, journal.sh).
        configured = str(PIN_DATEI)
    path = None
    text = None
    if configured:
        path = Path(configured)
        if not path.is_absolute():
            raise RuntimeError('Printer CA path must be absolute.')
        pem = _pem_lesen(path)
        try:
            text = pem.decode('ascii')
        except UnicodeDecodeError:
            raise RuntimeError('Printer CA bundle is invalid.') from None

    if path is not None and _ist_pin_datei(path):
        # Pin-Modus: ausschliesslich das gepinnte Blattzertifikat ist Anker.
        # Bewusst SSLContext statt create_default_context: kein System-Vertrauen
        # und kein VERIFY_X509_STRICT (Geraetezertifikate sind nicht streng konform).
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        try:
            context.load_verify_locations(cadata=text)
        except Exception:
            raise RuntimeError('Printer CA bundle is invalid.') from None
        if not context.cert_store_stats().get('x509'):
            raise RuntimeError('Printer CA bundle is invalid.')
        context.verify_flags |= getattr(ssl, 'VERIFY_X509_PARTIAL_CHAIN', 0x80000)
        context.verify_mode = ssl.CERT_REQUIRED
        # Name/IP passt nicht zur Seriennummer-CN; Identitaet = exaktes Zertifikat.
        context.check_hostname = False
        return context

    context = ssl.create_default_context()
    if text is not None:
        try:
            context.load_verify_locations(cadata=text)
        except Exception:
            raise RuntimeError('Printer CA bundle is invalid.') from None
    # Kette und Endpunkt-Identitaet bleiben fuer Kamera, FTPS und MQTT aktiv.
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    return context


# ---------------------------------------------------------------------------
#  Pinning (manuell, mit Anzeige)
# ---------------------------------------------------------------------------
def fingerprint(der):
    h = hashlib.sha256(der).hexdigest().upper()
    return ':'.join(h[i:i + 2] for i in range(0, len(h), 2))


def zertifikat_holen(host, port, timeout=8):
    """DER des vom Server praesentierten Blattzertifikats. NUR Handshake.

    Absichtlich ohne Pruefung (das Zertifikat soll ja erst angesehen werden);
    es werden keine Daten gesendet, die Verbindung wird sofort geschlossen.
    """
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    with socket.create_connection((host, port), timeout=timeout) as roh:
        with ctx.wrap_socket(roh, server_hostname=host) as s:
            der = s.getpeercert(binary_form=True)
    if not der:
        raise RuntimeError('Kein Zertifikat praesentiert.')
    return der


def _openssl(der, *args):
    r = subprocess.run(['openssl', 'x509', '-inform', 'DER', '-noout', *args],
                       input=der, capture_output=True, timeout=15)
    if r.returncode != 0:
        raise RuntimeError('openssl x509 fehlgeschlagen')
    return r.stdout.decode('utf-8', 'replace').strip()


def zertifikat_info(der):
    """dict mit subject, issuer, von, bis, san, abgelaufen, selbstsigniert (best effort)."""
    info = {'subject': '?', 'issuer': '?', 'von': '?', 'bis': '?', 'san': '-',
            'abgelaufen': None, 'selbstsigniert': None}
    try:
        info['subject'] = _openssl(der, '-subject').split('=', 1)[1].strip()
        info['issuer'] = _openssl(der, '-issuer').split('=', 1)[1].strip()
        info['selbstsigniert'] = info['subject'] == info['issuer']
        info['von'] = _openssl(der, '-startdate').split('=', 1)[1]
        info['bis'] = _openssl(der, '-enddate').split('=', 1)[1]
        jetzt = datetime.datetime.now(datetime.timezone.utc)
        fmt = '%b %d %H:%M:%S %Y %Z'
        von = datetime.datetime.strptime(info['von'], fmt).replace(
            tzinfo=datetime.timezone.utc)
        bis = datetime.datetime.strptime(info['bis'], fmt).replace(
            tzinfo=datetime.timezone.utc)
        info['abgelaufen'] = not (von <= jetzt <= bis)
        try:
            san = _openssl(der, '-ext', 'subjectAltName').splitlines()
            info['san'] = ' '.join(z.strip() for z in san[1:]) or '-'
        except RuntimeError:
            info['san'] = '- (keine SAN)'
    except (RuntimeError, OSError, ValueError, IndexError, subprocess.SubprocessError):
        pass
    return info


def pin_verzeichnis_sichern(verz=None):
    verz = Path(verz or PIN_VERZ)
    if verz.is_symlink():
        raise RuntimeError('Pin-Verzeichnis darf kein Symlink sein.')
    verz.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(verz, 0o700)
    return verz


def _pem_fingerprints(pem_bytes):
    """Fingerprints aller Zertifikate einer PEM-Datei."""
    rest = pem_bytes.decode('ascii')
    anfang, ende = '-----BEGIN CERTIFICATE-----', '-----END CERTIFICATE-----'
    fps = []
    while anfang in rest:
        block, _, rest = rest.partition(ende)
        block = block[block.index(anfang):] + ende
        fps.append(fingerprint(ssl.PEM_cert_to_DER_cert(block)))
    return fps


def pin_schreiben(ders, datei=None):
    """Schreibt die Zertifikate als PEM. Existiert die Datei: nie ueberschreiben.

    Rueckgabe 'neu' oder 'bestaetigt'; bei abweichendem Fingerprint RuntimeError.
    """
    datei = Path(datei or PIN_DATEI)
    pin_verzeichnis_sichern(datei.parent)
    neu, neu_fps = [], []
    for d in ders:
        f = fingerprint(d)
        if f not in neu_fps:
            neu.append(d)
            neu_fps.append(f)

    if datei.exists() or datei.is_symlink():
        bestehend = _pem_fingerprints(_pem_lesen(datei))
        fremd = [f for f in neu_fps if f not in bestehend]
        if fremd:
            raise RuntimeError(
                'WARNUNG: Der Drucker praesentiert ein ANDERES Zertifikat als das '
                'gepinnte (%s statt %s). Moegliche Ursachen: Drucker '
                'zurueckgesetzt/neu zertifiziert - ODER ein fremdes Geraet im Netz '
                'gibt sich als Drucker aus. Die vorhandene Pin-Datei wurde NICHT '
                'veraendert. Erst nach eigener Pruefung die Datei %s von Hand '
                'loeschen und neu pinnen.'
                % (', '.join(fremd), ', '.join(bestehend), datei))
        return 'bestaetigt'

    pem = ''.join(ssl.DER_cert_to_PEM_cert(d) for d in neu).encode('ascii')
    tmp = datei.with_name('.%s.%d.tmp' % (datei.name, os.getpid()))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, 'wb') as out:
            out.write(pem)
            out.flush()
            os.fsync(out.fileno())
        os.chmod(tmp, 0o600)
        os.link(tmp, datei)   # schlaegt fehl, falls inzwischen angelegt: kein Ueberschreiben
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
    return 'neu'


def _anzeigen(port, der):
    i = zertifikat_info(der)
    print('  Port %d (%s)' % (port, _PORT_NAMEN.get(port, '?')))
    print('    Subject : %s' % i['subject'])
    print('    Issuer  : %s%s' % (
        i['issuer'], '  [selbstsigniert]' if i['selbstsigniert'] else ''))
    print('    Gueltig : %s  bis  %s%s' % (
        i['von'], i['bis'], '  [NICHT GUELTIG]' if i['abgelaufen'] else ''))
    print('    SAN     : %s' % i['san'])
    print('    SHA-256 : %s' % fingerprint(der))
    return i


def pin_ablauf(host, ports=PIN_PORTS, ja=False, datei=None, eingabe=None, timeout=8):
    """Rueckgabe Exit-Code: 0 ok, 1 Abbruch/Fehler."""
    datei = Path(datei or PIN_DATEI)
    gefunden = {}
    for port in ports:
        try:
            gefunden[port] = zertifikat_holen(host, port, timeout=timeout)
        except (OSError, ssl.SSLError, RuntimeError) as f:
            print('  Port %d (%s): nicht erreichbar (%s)'
                  % (port, _PORT_NAMEN.get(port, '?'), type(f).__name__))
    if not gefunden:
        print('FEHLER: Drucker an keinem Port erreichbar - ist er eingeschaltet? '
              'Es wurde nichts gespeichert.', file=sys.stderr)
        return 1

    print('Vom Drucker praesentierte Zertifikate '
          '(nur Handshake, keine Zugangsdaten gesendet):')
    abgelaufen = False
    for port, der in gefunden.items():
        i = _anzeigen(port, der)
        abgelaufen = abgelaufen or bool(i['abgelaufen'])
    if abgelaufen:
        print('FEHLER: Ein Zertifikat ist zeitlich nicht gueltig; eine Verbindung '
              'wuerde ohnehin scheitern. Nichts gespeichert (Uhrzeit des Druckers/'
              'Rechners pruefen).', file=sys.stderr)
        return 1

    ders = list(gefunden.values())
    if datei.exists() or datei.is_symlink():
        try:
            pin_schreiben(ders, datei)
        except (RuntimeError, OSError) as f:
            print(str(f), file=sys.stderr)
            return 1
        print('OK: Zertifikat entspricht dem gepinnten (%s) - nichts geaendert.' % datei)
        return 0

    if not ja:
        if eingabe is None:
            if not sys.stdin.isatty():
                print('Abbruch: keine interaktive Eingabe. Mit --ja bestaetigen, '
                      'nachdem du die Fingerprints oben geprueft hast.',
                      file=sys.stderr)
                return 1
            eingabe = input
        print('\nTrust on first use: Nur uebernehmen, wenn du sicher bist, dass du '
              'gerade mit DEINEM Drucker im eigenen LAN sprichst.')
        antwort = eingabe('Zertifikat(e) nach %s pinnen? Zum Bestaetigen "ja" tippen: '
                          % datei)
        if antwort.strip().lower() != 'ja':
            print('Abgebrochen, nichts gespeichert.')
            return 1
    try:
        erg = pin_schreiben(ders, datei)
    except (RuntimeError, OSError) as f:
        print('FEHLER: %s' % f, file=sys.stderr)
        return 1
    print('Gepinnt (%s): %s (Datei 0600, Verzeichnis 0700). lauf.sh nutzt sie ab '
          'sofort automatisch.' % (erg, datei))
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(
        description='Druckerzertifikat des A1 ausdruecklich pinnen '
                    '(Trust on first use mit Anzeige).')
    p.add_argument('--pin', action='store_true', required=True,
                   help='Zertifikat abrufen, anzeigen, nach Bestaetigung speichern')
    p.add_argument('--ja', action='store_true',
                   help='ohne Rueckfrage uebernehmen (erst Fingerprints pruefen!)')
    p.add_argument('--host',
                   help='Drucker-IP/Name (Standard: BAMBU_A1_IP aus dem Vault)')
    a = p.parse_args(argv)
    host = a.host
    if not host:
        sys.path.insert(0, str(Path.home() / 'projects/tools/vault'))
        from vault_client import get_secret
        host = get_secret('BAMBU_A1_IP')
    return pin_ablauf(host, ja=a.ja)


if __name__ == '__main__':
    sys.exit(main())
