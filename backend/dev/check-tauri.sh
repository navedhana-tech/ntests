#!/usr/bin/env bash
# Type-checks the Tauri app in WSL (Linux), for machines where Windows can't run new builds (Smart App Control).
# Needs no sudo: the GTK and WebKit development files are downloaded and unpacked into ~/sysroot once.
# Usage, from WSL in the repo: dev/check-tauri.sh
set -euo pipefail
if [ ! -d ~/sysroot/root ]; then
  mkdir -p ~/sysroot/debs && cd ~/sysroot/debs
  apt-cache depends --recurse --no-recommends --no-suggests --no-conflicts --no-breaks --no-replaces --no-enhances --no-pre-depends \
    libwebkit2gtk-4.1-dev libgtk-3-dev libsoup-3.0-dev libjavascriptcoregtk-4.1-dev | grep -E '^[a-z0-9].*-dev$' | sort -u > list.txt
  apt-get download $(cat list.txt) libkrb5-dev krb5-multidev comerr-dev
  cd ~/sysroot && for d in debs/*.deb; do dpkg -x "$d" root; done
  cd - > /dev/null
fi
PKG_CONFIG_PATH="$(find ~/sysroot/root -type d -name pkgconfig | tr '\n' ':')/usr/lib/x86_64-linux-gnu/pkgconfig"
export PKG_CONFIG_PATH
CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$HOME/ntests-target}" cargo check -p ntests "$@"
