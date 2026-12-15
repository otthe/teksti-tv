#!/bin/sh
# Installs tekstitv, Yle Teksti-TV for the terminal, on Linux and macOS.
#
#   curl -fsSL https://raw.githubusercontent.com/YOUR_USERNAME/tekstitv/main/install.sh | sh
#
# Set TEKSTITV_DIR to install somewhere other than ~/.local/bin.
set -eu

# Everything is in a function, so a download that is cut off runs nothing.
main() {
  base="${TEKSTITV_BASE:-https://raw.githubusercontent.com/YOUR_USERNAME/tekstitv/main}"
  dir="${TEKSTITV_DIR:-$HOME/.local/bin}"

  case "$(uname -s)" in
    Darwin) hint="Install it with: xcode-select --install" ;;
    *) hint="On Ubuntu, Mint or Debian: sudo apt install python3" ;;
  esac
  python=$(command -v python3) || fail "Python 3.9 or newer is required. $hint"
  # On a Mac without the developer tools, /usr/bin/python3 is only a placeholder.
  if [ "$python" = /usr/bin/python3 ] && [ "$(uname -s)" = Darwin ] && ! xcode-select -p >/dev/null 2>&1; then
    fail "Python 3.9 or newer is required. $hint"
  fi
  python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' ||
    fail "Python 3.9 or newer is required, but this is $(python3 -V 2>&1)"
  python3 -c 'import ssl, zlib, termios' 2>/dev/null ||
    fail "This Python was built without ssl, zlib or termios, which tekstitv needs"

  mkdir -p "$dir"
  tmp=$(mktemp "$dir/.tekstitv.XXXXXX")
  trap 'rm -f "$tmp"' EXIT
  curl -fsSL "$base/tekstitv.py" -o "$tmp" || fail "Could not download $base/tekstitv.py"
  python3 -c 'import ast, sys; ast.parse(open(sys.argv[1], "rb").read())' "$tmp" 2>/dev/null ||
    fail "The downloaded file is damaged. Please try again"
  chmod 755 "$tmp"
  mv "$tmp" "$dir/tekstitv"

  echo "Installed $dir/tekstitv"
  case ":$PATH:" in
    *":$dir:"*) echo "Start it with: tekstitv" ;;
    *)
      echo "$dir is not on your PATH. Add this line to ~/.bashrc or ~/.zshrc, then open a new terminal:"
      echo "  export PATH=\"$dir:\$PATH\""
      ;;
  esac
}

fail() {
  echo "tekstitv: $1" >&2
  exit 1
}

main "$@"
