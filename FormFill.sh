#!/usr/bin/env bash
# FormFill for Linux (Ubuntu/Debian, Fedora, Arch/Manjaro, openSUSE ...): one-click start of the local app.
#
#   ./FormFill.sh                    start (first start creates .venv next to this file, ~1-2 min)
#   ./FormFill.sh --no-browser       start without opening a browser (SSH, servers, containers)
#   ./FormFill.sh --host 0.0.0.0 --port 8765 --no-browser    headless; NO password, trusted networks only
#   ./FormFill.sh --install          add FormFill to the applications menu (GNOME, KDE, XFCE ...)
#   ./FormFill.sh --uninstall        remove it from the menu again
#
# Every other option goes to `formfill ui` (see --help). Claude-powered mapping: export ANTHROPIC_API_KEY=...
# before starting; without it FormFill works fully offline.
set -euo pipefail

# The project folder, also when started through a symlink (e.g. ~/bin/formfill -> FormFill.sh).
src="${BASH_SOURCE[0]}"
while [ -L "$src" ]; do
  dir="$(cd -P "$(dirname "$src")" && pwd)"
  src="$(readlink "$src")"
  case "$src" in /*) ;; *) src="$dir/$src" ;; esac
done
HERE="$(cd -P "$(dirname "$src")" && pwd)"
cd "$HERE"

APP_ID="formfill"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
MENU_FILE="$DATA_HOME/applications/$APP_ID.desktop"
ICON_PNG="$DATA_HOME/icons/hicolor/256x256/apps/$APP_ID.png"
ICON_SVG="$DATA_HOME/icons/hicolor/scalable/apps/$APP_ID.svg"

say() { printf '[FormFill] %s\n' "$*"; }

fail() {  # keep a terminal opened from the menu on screen long enough to read why
  say "$*" >&2
  if [ -t 0 ]; then read -r -p "Press Enter to close..." _ || true; fi
  exit 1
}

distro_hint() {  # how to get Python 3.10+ with venv on this distribution
  local id=""
  if [ -r /etc/os-release ]; then id="$(. /etc/os-release && echo "${ID:-} ${ID_LIKE:-}")"; fi
  case " $id " in
    *" debian "*|*" ubuntu "*) echo "sudo apt install python3 python3-venv python3-pip" ;;
    *" fedora "*|*" rhel "*)    echo "sudo dnf install python3 python3-pip" ;;
    *" arch "*)                 echo "sudo pacman -S python python-pip" ;;
    *" suse "*|*" opensuse "*)  echo "sudo zypper install python3 python3-pip" ;;
    *)                          echo "install Python 3.10 or newer with your package manager" ;;
  esac
}

# Exec= value for a desktop entry: the path quoted per the Desktop Entry spec ('\' '"' '`' '$' escaped,
# then '\' doubled again because the value itself is an escaped string; '%' doubled for field codes).
exec_quote() {
  printf '"%s"' "$(printf '%s' "$1" | sed -e 's/\\/\\\\\\\\/g' -e 's/["`$]/\\\\&/g' -e 's/%/%%/g')"
}

install_menu() {
  mkdir -p "$(dirname "$MENU_FILE")" "$(dirname "$ICON_PNG")" "$(dirname "$ICON_SVG")"
  cp "$HERE/formfill/ui/static/icon-256.png" "$ICON_PNG"
  cp "$HERE/formfill/ui/static/icon.svg" "$ICON_SVG"
  {
    sed -n '/^\[Desktop Entry\]/,$p' "$HERE/FormFill.desktop" | grep -v '^Exec=' | grep -v '^Path='
    printf 'Exec=%s\n' "$(exec_quote "$HERE/FormFill.sh")"
    printf 'Path=%s\n' "$HERE"
  } > "$MENU_FILE.tmp"
  mv "$MENU_FILE.tmp" "$MENU_FILE"
  chmod 644 "$MENU_FILE"
  command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database -q "$(dirname "$MENU_FILE")" || true
  command -v gtk-update-icon-cache >/dev/null 2>&1 && gtk-update-icon-cache -q -t "$DATA_HOME/icons/hicolor" || true
  say "added to the applications menu: $MENU_FILE"
}

uninstall_menu() {
  rm -f "$MENU_FILE" "$ICON_PNG" "$ICON_SVG"
  command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database -q "$(dirname "$MENU_FILE")" || true
  say "removed from the applications menu"
}

case "${1:-}" in
  --install) install_menu; exit 0 ;;
  --uninstall) uninstall_menu; exit 0 ;;
esac

# Python 3.10+ (FORMFILL_PYTHON overrides the search)
find_python() {
  local c
  for c in ${FORMFILL_PYTHON:-} python3 python3.13 python3.12 python3.11 python3.10 python; do
    if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
      echo "$c"; return 0
    fi
  done
  return 1
}

VENV_PY="$HERE/.venv/bin/python"
if ! { [ -x "$VENV_PY" ] && "$VENV_PY" -c 'import formfill.ui, formfill.lexicon' >/dev/null 2>&1; }; then
  PY="$(find_python)" || fail "Python 3.10 or newer was not found. Install it: $(distro_hint)"
  say "Preparing .venv (one time, about 1-2 minutes)..."
  if [ ! -x "$VENV_PY" ]; then
    "$PY" -m venv "$HERE/.venv" || fail "Could not create .venv (the venv module is missing?). Try: $(distro_hint)"
  fi
  "$VENV_PY" -m pip install --disable-pip-version-check -q -e "$HERE" \
    || fail "Installation failed - see the messages above (internet connection needed the first time)."
fi

"$VENV_PY" -m formfill.cli ui "$@" || fail "FormFill stopped with an error - see the messages above."
