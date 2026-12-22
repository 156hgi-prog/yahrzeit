#!/bin/sh
# Rebuilds the two things on this page that depend on where the site lives:
#   1. qr.png, the QR code that points at the site
#   2. the canonical and share metadata in index.html
#
# Usage:  ./build.sh https://USERNAME.github.io/yahrzeit/
# Safe to run as many times as you like. Needs python3 only.

set -eu

here=$(cd "$(dirname "$0")" && pwd)
name=$(basename "$0")

if [ "$#" -ne 1 ]; then
  printf 'usage: %s <public-url>\n' "$name" >&2
  printf 'example: %s https://username.github.io/yahrzeit/\n' "$name" >&2
  exit 2
fi

url=$1
case $url in
  http://*|https://*) ;;
  *) printf 'error: the address must start with http:// or https://\n' >&2; exit 2 ;;
esac
case $url in
  */) ;;
  *) url="$url/" ;;
esac

if ! command -v python3 >/dev/null 2>&1; then
  printf 'error: python3 is needed to draw the QR code and to edit the page\n' >&2
  exit 2
fi

python3 "$here/tools/qr.py" "$url" "$here/qr.png" \
  --scale 12 --border 4 --fg '#0E1420' --bg '#FFFFFF' >/dev/null

python3 - "$here/index.html" "$url" <<'PY'
import re
import sys

path, url = sys.argv[1], sys.argv[2]

with open(path, encoding="utf-8") as handle:
    html = handle.read()


def replace(pattern, value, text):
    new, count = re.subn(pattern, lambda m: m.group(1) + value + m.group(2), text, count=1)
    if count != 1:
        raise SystemExit("build.sh: could not find the tag for %r in index.html" % pattern)
    return new


html = replace(r'(<link rel="canonical" href=")[^"]*(")', url, html)
html = replace(r'(<meta property="og:url" content=")[^"]*(")', url, html)
html = replace(r'(<meta property="og:image" content=")[^"]*(")', url + "share.png", html)

with open(path, "w", encoding="utf-8") as handle:
    handle.write(html)

print("index.html and qr.png now point at " + url)
PY
