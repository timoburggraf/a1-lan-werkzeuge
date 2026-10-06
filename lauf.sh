#!/usr/bin/env bash
# Startet die Spaghetti-Wache mit den Zugangsdaten aus dem Vault.
# Die Werte werden nur in die Umgebung des Kindprozesses gelegt und nirgends
# ausgegeben oder in eine Datei geschrieben.
set -euo pipefail

BASIS="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VAULT="$HOME/.claude/skills/vault/scripts/vault_cli.py"

if [[ ! -f "$VAULT" ]]; then
  echo "Vault-CLI nicht gefunden: $VAULT" >&2
  exit 2
fi

hole() {
  local wert
  if ! wert="$(python3 "$VAULT" get "$1" --raw 2>/dev/null)"; then
    echo "Secret '$1' fehlt im Vault." >&2
    return 1
  fi
  printf '%s' "$wert"
}

# Alle vier Werte sind Pflicht; fehlt einer, bricht der Start ab (hole meldet den Namen).
for NAME in ANTHROPIC_API_KEY BAMBU_A1_IP BAMBU_A1_SERIAL BAMBU_A1_ACCESS_CODE; do
  WERT="$(hole "$NAME")" || exit 1
  export "$NAME=$WERT"
done
unset NAME WERT
# Preserve this wrapper's existing explicit API fallback selection.
export BAMBULAB_ENABLE_API_FALLBACK=1

# Gepinntes Druckerzertifikat (einmalig manuell: python3 a1_tls.py --pin, siehe
# VAULT-MIGRATION.txt) als Vertrauensanker. Ohne Datei gilt nur System-Vertrauen.
PIN_DATEI="$HOME/.local/state/project-vault/bambu/a1-ca.pem"
if [[ -f "$PIN_DATEI" ]]; then
  export BAMBU_A1_TLS_CA_FILE="$PIN_DATEI"
fi

exec "$BASIS/.venv/bin/python" "$BASIS/spaghetti_wache.py" "$@"
