#!/usr/bin/env bash
# Build batch-print-pdf_<version>_all.deb into dist/.
set -euo pipefail
cd "$(dirname "$0")/.."
version=$(sed -n 's/^Version: //p' packaging/deb/DEBIAN/control)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cp -R packaging/deb/. "$work/"
install -d "$work/usr/bin" "$work/usr/share/applications" "$work/usr/share/batch-print-pdf"
install -m 755 batch-print-pdf "$work/usr/bin/"
install -m 644 ofd2pdf.py "$work/usr/share/batch-print-pdf/"
gzip -9nc CHANGELOG.md > "$work/usr/share/doc/batch-print-pdf/changelog.gz"
install -m 644 README.md "$work/usr/share/doc/batch-print-pdf/README"
install -m 644 batch-print-pdf.desktop "$work/usr/share/applications/"
chmod 755 "$work" "$work/DEBIAN"
mkdir -p dist
# The UOS developer centre only reads xz-compressed packages.
dpkg-deb -Zxz --build --root-owner-group "$work" "dist/batch-print-pdf_${version}_all.deb"
