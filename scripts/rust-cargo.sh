#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
workspace_cache="$(pwd)/../.cache/rust-linux"
if [[ -x "$workspace_cache/toolchain/bin/cargo" ]]; then
    export PATH="$workspace_cache/toolchain/bin:$PATH"
    export CARGO_HOME="${CARGO_HOME:-$workspace_cache/cargo-data}"
elif ! command -v cargo >/dev/null && [[ -x "$HOME/.cargo/bin/cargo" ]]; then
    export PATH="$HOME/.cargo/bin:$PATH"
fi
if [[ "$(uname -m)" == aarch64 ]] && ! command -v aarch64-linux-gnu-gcc >/dev/null; then
    export CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_LINKER="${CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_LINKER:-gcc}"
fi
exec cargo "$@"
