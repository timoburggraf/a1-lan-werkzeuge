#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Abo-Weg fuer die Bildbeurteilungen: `claude -p` statt bezahltem API-Schluessel
==============================================================================

Gemeinsames Hilfsmodul fuer spaghetti_wache.py (Beurteilung und Gegenprobe)
und a1_befehle.platte_frei (Kamera-Freigabe). Gleiches Muster wie
abo_json() in Flashforge_AI/c5_wache.py (Timo, 26.08.2026):

  * Der Subprozess bekommt ANTHROPIC_API_KEY und ANTHROPIC_AUTH_TOKEN
    ausdruecklich NICHT. lauf.sh exportiert den Schluessel fuer den
    Rueckfall; wuerde claude ihn erben, rechnete es ihn ab statt des Abos.
  * Bilder liegen als Dateien in einem temporaeren Verzeichnis (zugleich das
    Arbeitsverzeichnis des Subprozesses, also neutral) und werden vom
    Read-Werkzeug geladen. Das Verzeichnis wird danach geloescht.
  * Der bisherige System-Prompt geht per --system-prompt mit, das Modell
    bleibt dasselbe; --effort low entspricht output_config.effort der API.
  * Faellt der Abo-Weg aus (claude fehlt, Exit != 0, Zeitlimit, kein oder
    ungueltiges JSON), liefert abo_json() None UND meldet es ueber den
    uebergebenen Melder — nie still. Der Aufrufer faellt dann auf den
    SDK-Weg mit Schluessel zurueck.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime

BASIS = os.path.dirname(os.path.abspath(__file__))

# Je Aufruf. Die Wache laeuft alle 10 Minuten (Timer), eine Beurteilung dauert
# normal 6-30 s; 180 s faengt einen haengenden Aufruf ab, ohne den naechsten
# Takt zu ueberlappen. (Der Service hat TimeoutStartSec=300 — die Wache kuerzt
# das Zeitlimit deshalb ueber ein Laufbudget, siehe spaghetti_wache.fragen.)
ABO_ZEITLIMIT = 180


def _stderr_melder(titel, text):
    sys.stderr.write("%s: %s\n" % (titel, text))


def claude_pfad():
    """Die claude-CLI finden, auch wenn der PATH sie nicht enthaelt.

    Aus systemd-Units, cron oder setsid-Skripten fehlt ~/.npm-global/bin im
    PATH (Flashforge 07.09.2026: sonst lief jede Beurteilung still ueber den
    bezahlten Schluessel). Deshalb zusaetzlich an den bekannten Orten suchen.
    """
    gefunden = shutil.which("claude")
    if gefunden:
        return gefunden
    for p in ("~/.npm-global/bin/claude", "~/.local/bin/claude",
              "~/.claude/local/claude", "/usr/local/bin/claude"):
        voll = os.path.expanduser(p)
        if os.path.isfile(voll) and os.access(voll, os.X_OK):
            return voll
    return None


# ---------------------------------------------------------------------------
#  JSON aus der Antwort schaelen (uebernommen aus c5_wache.py)
# ---------------------------------------------------------------------------
def json_aus_text(text):
    """Das erste VOLLSTAENDIGE JSON-Objekt aus einem Text schaelen.

    Klammern werden gezaehlt, Zeichenketten dabei uebersprungen (ein `}` in
    der Begruendung zaehlt nicht). None, wenn keine oeffnende Klammer da ist
    oder das Objekt nie geschlossen wird (abgeschnittene Antwort).
    """
    start = text.find("{")
    if start < 0:
        return None
    tiefe = 0
    in_zeichenkette = False
    maskiert = False
    for i in range(start, len(text)):
        c = text[i]
        if in_zeichenkette:
            if maskiert:
                maskiert = False
            elif c == "\\":
                maskiert = True
            elif c == '"':
                in_zeichenkette = False
            continue
        if c == '"':
            in_zeichenkette = True
        elif c == "{":
            tiefe += 1
        elif c == "}":
            tiefe -= 1
            if tiefe == 0:
                return text[start:i + 1]
    return None


def json_reparieren(text, schluessel):
    """Antwort mit fehlender schliessender Klammer retten.

    Beobachtet bei Flashforge: `{"befund": "ok", "begruendung": "..."` — voller
    Inhalt, nur die letzte `}` fehlt. Repariert wird NUR dieser Fall (mehr `{`
    als `}`, Anhang `}`, `"}` oder `"}}`), und nur, wenn das Ergebnis den
    Pflichtschluessel enthaelt.
    """
    if not text or "{" not in text:
        return None
    roh = text[text.index("{"):].rstrip().rstrip("`").rstrip()
    if roh.count("{") <= roh.count("}"):
        return None
    for anhang in ("}", '"}', '"}}'):
        try:
            d = json.loads(roh + anhang)
        except json.JSONDecodeError:
            continue
        if isinstance(d, dict) and schluessel in d:
            return d
    return None


def _rohantwort_sichern(modell, text, grund):
    """Die volle Antwort wegschreiben, wenn sie sich nicht lesen liess."""
    ordner = os.path.join(BASIS, "journal", "abo_fehler")      # gitignored
    try:
        os.makedirs(ordner, exist_ok=True)
        ziel = os.path.join(ordner, "%s_%s.txt"
                            % (datetime.now().strftime("%Y%m%d_%H%M%S"), grund))
        with open(ziel, "w", encoding="utf-8") as f:
            f.write("Modell: %s\nGrund : %s\nLaenge: %d Zeichen\n%s\n%s\n"
                    % (modell, grund, len(text), "-" * 60, text))
        return ziel
    except Exception:
        return None


def _urteil_aus_text(text, schluessel):
    """Text -> dict mit Pflichtschluessel, oder (None, grund)."""
    roh = json_aus_text(text)
    if roh is None:
        rep = json_reparieren(text, schluessel)
        if rep is not None:
            return rep, None
        return None, ("Antwort bricht mitten im JSON ab" if "{" in text
                      else "kein JSON in der Antwort")
    try:
        return json.loads(roh), None
    except json.JSONDecodeError as f:
        # Erst ein kaputtes Objekt, darunter eine Korrektur (Flashforge
        # 07.09.2026): das LETZTE parsebare flache Objekt mit Pflichtschluessel.
        letztes = None
        for kandidat in re.findall(r"\{[^{}]*\}", text):
            try:
                d = json.loads(kandidat)
            except json.JSONDecodeError:
                continue
            if isinstance(d, dict) and schluessel in d:
                letztes = d
        if letztes is not None:
            return letztes, None
        return None, "JSON unlesbar (%s)" % str(f)[:60]


def _schema_pruefen(d, schema):
    """None wenn d zum Schema passt (Pflichtfelder, enum, Zeichenketten),
    sonst ein Grund. Gleichwertig zu dem, was die API per json_schema
    erzwingt."""
    if not isinstance(d, dict):
        return "Antwort ist kein Objekt"
    for name in schema.get("required", []):
        if name not in d:
            return "Feld '%s' fehlt" % name
    for name, spez in schema.get("properties", {}).items():
        if name not in d:
            continue
        if "enum" in spez and d[name] not in spez["enum"]:
            return "Feld '%s' hat unzulaessigen Wert %r" % (name, d[name])
        if spez.get("type") == "string" and not isinstance(d[name], str):
            return "Feld '%s' ist keine Zeichenkette" % name
    return None


def _form_text(schema):
    """Schema -> Formhinweis fuer den Prompt, z. B.
    {"lage": "ok"|"belegt", "begruendung": "<Text>"}"""
    teile = []
    for name, spez in schema.get("properties", {}).items():
        if "enum" in spez:
            wert = "|".join('"%s"' % e for e in spez["enum"])
        else:
            wert = '"<Text>"'
        teile.append('"%s": %s' % (name, wert))
    return "{" + ", ".join(teile) + "}"


def _bilder_ablegen(bilder, verzeichnis):
    """PIL-Bilder (oder JPEG-Bytes) als Dateien ablegen, Pfade zurueck.
    Qualitaet 88 wie beim bisherigen Base64-Block der API."""
    pfade = []
    for i, b in enumerate(bilder, 1):
        pfad = os.path.join(verzeichnis, "bild_%d.jpg" % i)
        if isinstance(b, (bytes, bytearray)):
            with open(pfad, "wb") as f:
                f.write(b)
        else:
            b.save(pfad, format="JPEG", quality=88)
        pfade.append(pfad)
    return pfade


def abo_json(modell, systemprompt, text, bilder, schema,
             zeitlimit=ABO_ZEITLIMIT, melder=None, effort="low"):
    """Beurteilung ueber das ABO: `claude -p` headless, JSON nach `schema`.

    bilder: Liste von PIL-Bildern (oder JPEG-Bytes), werden in ein temporaeres
    Verzeichnis geschrieben und danach geloescht.
    schema: dasselbe JSON-Schema wie beim API-Weg (SCHEMA / PLATTE_SCHEMA).
    melder: Funktion (titel, text); meldet jeden Ausfall. Ohne Angabe nur
    stderr.

    Rueckgabe: dict (validiert gegen schema) oder None. None heisst "Abo-Weg
    ausgefallen" — gemeldet ist es dann bereits, der Aufrufer faellt auf den
    SDK-Weg zurueck.
    """
    melder = melder or _stderr_melder
    umgebung = os.environ.copy()
    umgebung.pop("ANTHROPIC_API_KEY", None)
    umgebung.pop("ANTHROPIC_AUTH_TOKEN", None)

    def ausfall(grund):
        melder("Abo-Weg ausgefallen — Rueckfall auf API-Schluessel",
               "%s (%s)" % (grund, modell))
        return None

    programm = claude_pfad()
    if not programm:
        return ausfall("`claude` nirgends gefunden (PATH=%s)"
                       % umgebung.get("PATH", "")[:120])

    schluessel = (schema.get("required") or ["lage"])[0]
    verz = tempfile.mkdtemp(prefix="abo_claude_")
    try:
        pfade = _bilder_ablegen(bilder, verz)
        auftrag = text
        if pfade:
            auftrag = ("Lies zuerst diese Bilddatei(en) mit dem "
                       "Read-Werkzeug (in dieser Reihenfolge):\n"
                       + "\n".join("  " + p for p in pfade)
                       + "\n\n" + text)
        auftrag += ("\n\nAntworte NUR mit JSON exakt dieser Form: %s — kein "
                    "weiterer Text davor oder danach." % _form_text(schema))
        kommando = [programm, "--model", modell, "--effort", effort,
                    "--system-prompt", systemprompt,
                    "--tools", "Read", "--allowedTools", "Read",
                    "--no-session-persistence", "--safe-mode",
                    "--output-format", "json", "-p", auftrag]
        try:
            r = subprocess.run(kommando, capture_output=True, text=True,
                               timeout=zeitlimit, env=umgebung, cwd=verz,
                               stdin=subprocess.DEVNULL)
        except FileNotFoundError:
            return ausfall("%s nicht ausfuehrbar" % programm)
        except subprocess.TimeoutExpired:
            return ausfall("Zeitlimit %ds" % zeitlimit)
        if r.returncode != 0:
            return ausfall("Exit %d: %s" % (r.returncode,
                                            (r.stderr or r.stdout)[:110]))

        # Huelle von --output-format json: {"result": "<Text>", "is_error": ..}
        antwort = r.stdout
        try:
            huelle = json.loads(r.stdout)
            if isinstance(huelle, dict) and "result" in huelle:
                if huelle.get("is_error"):
                    return ausfall("claude meldet Fehler: %s"
                                   % str(huelle.get("result"))[:110])
                antwort = huelle["result"] or ""
        except json.JSONDecodeError:
            pass                     # dann ist stdout selbst die Antwort

        d, grund = _urteil_aus_text(antwort, schluessel)
        if d is None:
            ablage = _rohantwort_sichern(modell, antwort, "kein_json")
            return ausfall("%s (%d Zeichen)%s"
                           % (grund, len(antwort),
                              ", voll unter %s" % ablage if ablage else ""))
        grund = _schema_pruefen(d, schema)
        if grund:
            ablage = _rohantwort_sichern(modell, antwort, "schema")
            return ausfall("Antwort passt nicht zum Schema: %s%s"
                           % (grund,
                              ", voll unter %s" % ablage if ablage else ""))
        return d
    finally:
        shutil.rmtree(verz, ignore_errors=True)


def vault_api_key():
    """Explicit API fallback only; inherited provider keys and Studio files are not sources."""
    if os.environ.get('BAMBULAB_ENABLE_API_FALLBACK') != '1':
        raise RuntimeError('API fallback requires explicit BAMBULAB_ENABLE_API_FALLBACK=1.')
    from pathlib import Path
    sys.path.insert(0, str(Path.home() / 'projects/tools/vault'))
    from vault_client import get_secret
    return get_secret('ANTHROPIC_API_KEY')
