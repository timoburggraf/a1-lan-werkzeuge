# Verbindliche Regeln — BambuLab_AI (Bambu Lab A1)

Wird bei jeder Sitzung in diesem Ordner geladen; die globalen Arbeitsregeln (`~/.claude/CLAUDE.md`) gelten zusätzlich.
Risikoart: **steuert Hardware** (laufender Druck, Bewegung, Hitze).
Erstfassung 12.11.2026, zusammengestellt aus README, Code und Skills; von Timo noch nicht durchgesehen.

## Zweck

Werkzeugkasten für den Bambu Lab A1 im LAN (ohne Cloud): slicen, prüfen, hochladen, Druck starten, Objekte
überspringen, Fehldrucke erkennen. Bedienabläufe stehen in den Skills `bambu-drucker` und `bambu-slicer`.

## Was dieses Projekt in der Welt auslöst

- `a1_befehle.py`: hochladen (FTPS), Druck starten, Objekte überspringen, **Druck stoppen**.
- `spaghetti_wache.py` (Timer alle 10 Minuten bei laufendem Druck): **bricht ab**, aber nur bei massivem, von
  Beurteilung und Gegenprobe bestätigtem Fehler (`ABBRUCH_LAGEN`, ab Schicht `ABBRUCH_MIN_SCHICHT`, Regeländerung
  Timo 15.08.2026). Ein bloßer Verdacht wird nur gemeldet.
- `a1_drucker.py` ist rein lesend und bleibt es.

## Harte Regeln

- Keinen Druck starten, stoppen oder Objekte überspringen, ohne dass Timo es in dieser Sitzung beauftragt hat.
- Start nur nach bestandener Kamera-Freigabe der Platte (`platte_frei()`); hochladen nur nach `pruefe_gcode.py`.
- Abbruchbedingungen der Wache (`ABBRUCH_*`) und ihre Modellwahl nur mit ausdrücklichem Auftrag ändern.
- Pausieren ist absichtlich nicht eingebaut; nicht nachrüsten ohne Auftrag.
- Zugangscode nie in Dateien, nie ausgeben; er kommt aus dem Vault (`lauf.sh` exportiert die Werte).
- Vor dem Hochladen ins Repo `pruefe_repo.py`.

## Prüfung vor Wirkung (Abnahme)

- `pruefe_gcode.py` vor jedem Upload, `pruefe_repo.py` vor jedem Push; Selbsttest ohne Drucker, bevor Befehle
  oder Wache geändert werden.
- Reine Kommentaränderungen: Syntaxbaum vorher/nachher vergleichen.

## Unbeaufsichtigte Läufe

`spaghetti-wache.timer` (alle 10 Minuten, nur bei eingeschaltetem Drucker), dazu die Dienste `druck-journal`,
`standby-sperre`, `stoerungs-quittierer`. Die Wache ist eine „Wache“ im Sinn von Skill `ki-orchestrierung` §0:
kein Zielbild-Text, Abbruch ist das Zeitlimit je Aufruf (180 s, Laufbudget 240 s). Zustand: `protokoll.jsonl`, `zustand.json`.

## Daten

Journale, Verläufe, Befunde und Kamerabilder sind Laufzeitdaten und nicht versioniert.

## Arbeitsweise

Aufträge über mehrere Schritte: Zielbild und Besetzung nach Skill `ki-orchestrierung`.
