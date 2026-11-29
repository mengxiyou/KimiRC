#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
case "${1:-help}" in
  setup)
    sudo_cmd=()
    if [[ "$(id -u)" != 0 ]]; then sudo_cmd=(sudo); fi
    "${sudo_cmd[@]}" apt-get update
    "${sudo_cmd[@]}" apt-get install -y --no-install-recommends python3-gi python3-gi-cairo \
      gir1.2-gtk-3.0 python3-aiohttp python3-qrcode python3-cryptography libpulse0 alsa-utils pulseaudio fonts-noto-cjk libpinyin15 xvfb xdotool
    if [[ "$(uname -m)" == aarch64 ]]; then
      "${sudo_cmd[@]}" apt-get install -y --no-install-recommends gcc libc6-dev
    else
      "${sudo_cmd[@]}" apt-get install -y --no-install-recommends gcc-aarch64-linux-gnu libc6-dev-arm64-cross
    fi
    ;;
  run) exec /usr/bin/python3 src/startup.py ;;
  demo) exec /usr/bin/python3 src/startup.py --demo ;;
  test) exec /usr/bin/python3 -m unittest discover -s tests -p 'test_*.py' -v ;;
  package) exec /usr/bin/python3 scripts/package.py ;;
  smoke)
    export GDK_SCALE=1 GDK_DPI_SCALE=1 GDK_BACKEND=x11 LIBGL_ALWAYS_SOFTWARE=1
    xvfb-run -a /usr/bin/python3 tests/smoke_startup.py
    exec xvfb-run -a /usr/bin/python3 tests/smoke_native.py
    ;;
  *) echo 'Usage: bash scripts/dev.sh {setup|run|demo|test|smoke|package}' ;;
esac
