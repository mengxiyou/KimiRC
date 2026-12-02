#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
case "${1:-help}" in
  setup)
    sudo_cmd=()
    if [[ "$(id -u)" != 0 ]]; then sudo_cmd=(sudo); fi
    compilers=(gcc libc6-dev)
    if [[ "$(uname -m)" != aarch64 ]]; then
      compilers+=(gcc-aarch64-linux-gnu libc6-dev-arm64-cross)
    fi
    "${sudo_cmd[@]}" apt-get update
    "${sudo_cmd[@]}" apt-get install -y --no-install-recommends "${compilers[@]}" \
      python3-pil python3-gi python3-gi-cairo gir1.2-gtk-3.0 python3-aiohttp python3-qrcode python3-cryptography \
      libsdl2-2.0-0 ca-certificates libpulse0 alsa-utils pulseaudio fonts-noto-cjk libpinyin15 xvfb xdotool xauth bubblewrap binutils dpkg-dev
    if command -v rustup >/dev/null; then rustup show active-toolchain; fi
    bash scripts/rust-cargo.sh --version
    ;;
  run|demo)
    mode="$1"; shift
    args=(--desktop)
    if [[ "$mode" == demo ]]; then args+=(--demo); fi
    exec bash scripts/rust-cargo.sh run --locked -- "${args[@]}" "$@"
    ;;
  test)
    bash scripts/rust-cargo.sh test --locked
    exec /usr/bin/python3 -m unittest discover -s tests -p 'test_*.py' -v
    ;;
  package) exec /usr/bin/python3 scripts/package.py ;;
  smoke)
    bash scripts/rust-cargo.sh build --locked
    if command -v pulseaudio >/dev/null; then
      /usr/bin/python3 tests/smoke_rust_audio.py build/cargo/debug/kimi-remote
    fi
    exec xvfb-run -a /usr/bin/python3 tests/smoke_rust.py build/cargo/debug/kimi-remote
    ;;
  *) echo 'Usage: bash scripts/dev.sh {setup|run|demo|test|smoke|package}' ;;
esac
