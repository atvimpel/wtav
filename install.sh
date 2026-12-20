#!/usr/bin/env bash
# wtav installer (vimpel under the hood)
#
#   ./install.sh               install for the current user
#   ./install.sh --uninstall   remove the app (keeps your data unless --purge)
#   ./install.sh --purge       uninstall and delete your data too
#   ./install.sh --prefix DIR  install somewhere other than ~/.local/share/vimpel
#
#   wtav                                open the terminal UI
#   wtav --prompt "hi" --model alpha    one-shot reply, no UI (backend/cli.py)
#   wtav server {start|stop|restart|status|logs}
#   vimpel                              same as wtav
#
# Installs:
#   DIR/backend     the Python chat server (from ./backend)
#   DIR/          the frontend project root (package.json + node_modules)
#   DIR/src         the terminal UI source (from ./src)
#   DIR/venv        a Python virtualenv with the server's requirements
#   ~/.local/bin/vimpel   launcher
#   ~/.local/bin/wtav     shortcut to the same launcher
#   ~/.config/systemd/user/vimpel.service   keeps the server running in the background
#                (skipped when no systemd user session is available)
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PREFIX="${HOME}/.local/share/vimpel"
BIN_DIR="${HOME}/.local/bin"
LAUNCHER="${BIN_DIR}/vimpel"
SHORTCUT="${BIN_DIR}/wtav"
DATA_DIR="${HOME}/.local/state/vimpel"
UNIT_DIR="${HOME}/.config/systemd/user"
UNIT_NAME="vimpel.service"
UNIT="${UNIT_DIR}/${UNIT_NAME}"
PORT="${VIMPEL_PORT:-8800}"
MODE="install"
PURGE=0

while [ $# -gt 0 ]; do
  case "$1" in
    --uninstall) MODE="uninstall" ;;
    --purge)     MODE="uninstall"; PURGE=1 ;;
    --prefix)    shift; PREFIX="$1" ;;
    -h|--help)   sed -n '2,18p' "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done

say()  { printf '\033[1m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[33mwarning:\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[31merror:\033[0m %s\n' "$*" >&2; exit 1; }

have_user_systemd() {
  command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1
}

remove_service() {
  if [ -f "$UNIT" ]; then
    if have_user_systemd; then
      systemctl --user disable --now "$UNIT_NAME" >/dev/null 2>&1 || true
    fi
    rm -f "$UNIT"
    if have_user_systemd; then systemctl --user daemon-reload || true; fi
    say "removed ${UNIT}"
  fi
}

install_service() {
  if ! have_user_systemd; then
    warn "no systemd user session found; the server will only run while wtav is open."
    return 0
  fi
  say "installing systemd service"
  mkdir -p "$UNIT_DIR"
  cat >"$UNIT" <<EOF
[Unit]
Description=wtav chat server (vimpel)
After=network.target

[Service]
Type=simple
WorkingDirectory=${PREFIX}
Environment=PORT=${PORT}
Environment=VIMPEL_DATA_DIR=${DATA_DIR}
ExecStart=${PREFIX}/venv/bin/python -m backend.server
Restart=on-failure
RestartSec=2

[Install]
WantedBy=default.target
EOF
  systemctl --user daemon-reload
  systemctl --user enable --now "$UNIT_NAME"
  say "installed ${UNIT}"
}

uninstall() {
  say "uninstalling from ${PREFIX}"
  remove_service
  if [ $PURGE -eq 1 ]; then
    rm -rf "${DATA_DIR}"
    say "purged ${DATA_DIR}"
  fi
  rm -rf "${PREFIX}"
  rm -f "${LAUNCHER}"
  # only remove the shortcut if it's ours (points at our launcher)
  if [ -L "${SHORTCUT}" ] && [ "$(readlink "${SHORTCUT}")" = "${LAUNCHER}" ]; then
    rm -f "${SHORTCUT}"
  fi
  say "uninstalled"
}

install() {
  command -v node >/dev/null 2>&1 || die "node is required but not found in PATH"
  command -v npm >/dev/null 2>&1 || die "npm is required but not found in PATH"
  command -v rsync >/dev/null 2>&1 || die "rsync is required but not found in PATH"
  command -v python3 >/dev/null 2>&1 || die "python3 is required but not found in PATH"
  command -v bun >/dev/null 2>&1 || die "bun is required but was not found - install it from https://bun.sh, then re-run ./install.sh"
  say "installing to ${PREFIX}"
  mkdir -p "${PREFIX}"
  mkdir -p "${BIN_DIR}"
  mkdir -p "${DATA_DIR}"

  say "copying backend"
  rsync -a --delete "${SRC}/backend/" "${PREFIX}/backend/"

  say "copying frontend source"
  rsync -a --delete "${SRC}/src/" "${PREFIX}/src/"
  rm -rf "${PREFIX}/src/node_modules" "${PREFIX}/src/package.json" "${PREFIX}/src/package-lock.json" "${PREFIX}/src/bun.lock" "${PREFIX}/src/bun.lockb"
  for _f in package.json package-lock.json bun.lock bun.lockb; do [ -f "${SRC}/${_f}" ] && cp "${SRC}/${_f}" "${PREFIX}/${_f}"; done
  [ -f "${PREFIX}/package.json" ] || die "no package.json at the repo root (${SRC}) - the frontend project lives there, not in ./src"

  say "creating virtualenv"
  python3 -m venv "${PREFIX}/venv"
  "${PREFIX}/venv/bin/pip" install -q --upgrade pip
  if [ -f "${PREFIX}/backend/requirements.txt" ]; then
    "${PREFIX}/venv/bin/pip" install -q -r "${PREFIX}/backend/requirements.txt"
  else
    warn "no requirements.txt found in backend; skipping python deps"
  fi

  say "installing frontend dependencies"
  python3 -c "
import json
f='${PREFIX}/package.json'
d=json.load(open(f))
d['type']='module'
scripts=d.get('scripts') or {}
scripts.pop('postinstall', None)
scripts.pop('install:frontend', None)
d['scripts']=scripts
json.dump(d, open(f,'w'), indent=2)
"
  cd "${PREFIX}"
  rm -f package-lock.json
  bun install
  [ -d "${PREFIX}/node_modules/@earendil-works/pi-tui" ] || die "frontend install finished but ${PREFIX}/node_modules/@earendil-works/pi-tui is missing - check package.json dependencies and re-run"

  say "creating launcher at ${LAUNCHER}"
  cat >"${LAUNCHER}" <<'LAUNCH'
#!/usr/bin/env bash
# wtav launcher (vimpel under the hood)

set -euo pipefail

# where the user ran wtav from; the TUI and one-shot CLI work in this directory
START_DIR="$(pwd)"
PREFIX="${HOME}/.local/share/vimpel"
DATA_DIR="${HOME}/.local/state/vimpel"
PORT="${VIMPEL_PORT:-8800}"

export VIMPEL_DATA_DIR="${DATA_DIR}"
export PORT="${PORT}"

cd "${PREFIX}"

# Check if server is running (try TCP connect)
up() { (exec 3<>"/dev/tcp/127.0.0.1/${PORT}") 2>/dev/null; }
has_unit() { systemctl --user cat "vimpel.service" >/dev/null 2>&1; }

# Handle server subcommand
if [ "${1:-}" = "server" ]; then
  shift
  case "${1:-status}" in
    start|stop|restart|status)
      has_unit || { echo "no wtav service is installed; re-run install.sh" >&2; exit 1; }
      exec systemctl --user "$1" "vimpel.service" ;;
    logs)
      exec tail -n 100 -f "${DATA_DIR}/server.log" ;;
    *)
      echo "usage: wtav server {start|stop|restart|status|logs}" >&2; exit 2 ;;
  esac
fi

STARTED=0
SERVER_PID=""
if ! up; then
  if has_unit; then
    systemctl --user start "vimpel.service" || true
  else
    (cd "${PREFIX}" && exec "${PREFIX}/venv/bin/python" "${PREFIX}/backend/server.py" --port "${PORT}") >"${DATA_DIR}/server.log" 2>&1 &
    SERVER_PID=$!
    STARTED=1
  fi
  for _ in $(seq 1 50); do up && break; sleep 0.1; done
fi

stop_server() { if [ "${STARTED}" -eq 1 ] && [ -n "${SERVER_PID}" ]; then kill "${SERVER_PID}" 2>/dev/null || true; fi; }
trap stop_server EXIT

case "${1:-}" in
  ""|tui)
    [ "${1:-}" = "tui" ] && shift
    cd "${START_DIR}"
    bun run "${PREFIX}/src/index.ts" "$@"
    ;;
  *)
    cd "${START_DIR}"
    "${PREFIX}/venv/bin/python" "${PREFIX}/backend/cli.py" "$@"
    ;;
esac
LAUNCH
  sed -i "s|^PREFIX=.*|PREFIX=\"${PREFIX}\"|" "${LAUNCHER}"
  chmod +x "${LAUNCHER}"

  say "creating wtav shortcut at ${SHORTCUT}"
  if [ -e "${SHORTCUT}" ] && [ ! -L "${SHORTCUT}" ]; then
    warn "${SHORTCUT} already exists and is not a wtav shortcut; leaving it alone. Run wtav with 'vimpel' instead, or remove that file and re-run install.sh."
  elif [ -L "${SHORTCUT}" ] && [ "$(readlink "${SHORTCUT}")" != "${LAUNCHER}" ]; then
    warn "${SHORTCUT} points somewhere else ($(readlink "${SHORTCUT}")); leaving it alone."
  else
    ln -sfn "${LAUNCHER}" "${SHORTCUT}"
  fi

  install_service

  say "installed"
  case ":$PATH:" in *":$BIN_DIR:"*) ;; *) warn "${BIN_DIR} is not on your PATH. Add: export PATH=\"${BIN_DIR}:\$PATH\"";; esac
  echo "run it with:     wtav"
  echo "server:          wtav server status"
  echo "remove it with:  $SRC/install.sh --uninstall"
}

case "$MODE" in
  install)   install ;;
  uninstall) uninstall ;;
esac
