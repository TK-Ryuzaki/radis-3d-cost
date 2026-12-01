#!/bin/sh
set -eu

PUID="${PUID:-10001}"
PGID="${PGID:-10001}"

case "$PUID" in
  ''|*[!0-9]*) echo "PUID doit être un identifiant numérique." >&2; exit 1 ;;
esac
case "$PGID" in
  ''|*[!0-9]*) echo "PGID doit être un identifiant numérique." >&2; exit 1 ;;
esac
if [ "$PUID" -eq 0 ] || [ "$PGID" -eq 0 ]; then
  echo "PUID et PGID doivent être différents de 0 pour éviter d'exécuter l'application en root." >&2
  exit 1
fi

current_uid="$(id -u appuser)"
current_gid="$(id -g appuser)"

if [ "$PGID" != "$current_gid" ]; then
  if getent group "$PGID" >/dev/null; then
    echo "PGID $PGID est déjà utilisé dans l'image." >&2
    exit 1
  fi
  groupmod --gid "$PGID" appuser
fi

if [ "$PUID" != "$current_uid" ]; then
  if getent passwd "$PUID" >/dev/null; then
    echo "PUID $PUID est déjà utilisé dans l'image." >&2
    exit 1
  fi
  usermod --uid "$PUID" appuser
fi
current_primary_gid="$(getent passwd appuser | cut -d: -f4)"
if [ "$PGID" != "$current_primary_gid" ]; then
  usermod --gid "$PGID" appuser
fi

QUOTE_DIR="${QUOTE_DIR:-/devis}"
mkdir -p "$DATA_DIR" "$QUOTE_DIR"
chown -R "$PUID:$PGID" "$DATA_DIR" "$QUOTE_DIR"
exec gosu "$PUID:$PGID" "$@"
