#!/usr/bin/env bash
# Build a double-clickable Agent Meter.app that points at this checkout.
# v1 is a local launcher only: no signing, notarization, or installer.
# Default output: ~/Applications/Agent Meter.app
# Records the checkout path in Contents/Resources/checkout-path.txt.

set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
out_app="${1:-${HOME}/Applications/Agent Meter.app}"

contents="${out_app}/Contents"
macos_dir="${contents}/MacOS"
resources_dir="${contents}/Resources"
launcher="${macos_dir}/Agent Meter"

mkdir -p "$macos_dir" "$resources_dir"

cat >"${contents}/Info.plist" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key>
  <string>Agent Meter</string>
  <key>CFBundleDisplayName</key>
  <string>Agent Meter</string>
  <key>CFBundleIdentifier</key>
  <string>local.agent-meter.macos-app</string>
  <key>CFBundleExecutable</key>
  <string>Agent Meter</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>CFBundleVersion</key>
  <string>0.1.0</string>
  <key>CFBundleShortVersionString</key>
  <string>0.1.0</string>
  <key>LSMinimumSystemVersion</key>
  <string>12.0</string>
  <key>NSHighResolutionCapable</key>
  <true/>
</dict>
</plist>
EOF

printf '%s\n' "$repo_root" >"${resources_dir}/checkout-path.txt"

cat >"$launcher" <<'EOF'
#!/bin/bash
set -euo pipefail

app_dir="$(cd "$(dirname "$0")/.." && pwd)"
checkout="$(tr -d '\n' <"${app_dir}/Resources/checkout-path.txt")"
python="${checkout}/.venv/bin/python"

if [[ ! -x "$python" ]]; then
  echo "Agent Meter could not find the local Python environment." >&2
  exit 1
fi

export PATH="${checkout}/.venv/bin:/opt/homebrew/bin:/usr/local/bin:${PATH:-/usr/bin:/bin:/usr/sbin:/sbin}"
cd "$checkout"
exec "$python" -m agent_meter.macos_app
EOF

chmod 755 "$launcher"

echo "Wrote Agent Meter.app launcher." >&2
