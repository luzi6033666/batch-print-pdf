#!/bin/sh
# 玲珑沙箱里 GTK、Poppler 和 Python 模块装在应用自己的目录，要告诉它们去哪里找。
files=$(dirname "$(dirname "$(readlink -f "$0")")")
multiarch=$(basename "$(dirname "$(ls -d "$files"/lib/*/girepository-1.0 | head -n 1)")")
export GI_TYPELIB_PATH="$files/lib/$multiarch/girepository-1.0${GI_TYPELIB_PATH:+:$GI_TYPELIB_PATH}"
export PYTHONPATH="$files/lib/python3/dist-packages${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONDONTWRITEBYTECODE=1
# 沙箱里没有 CUPS 的 socket 时，用宿主机的那个。
host_socket=/run/host/rootfs/run/cups/cups.sock
if [ -z "${CUPS_SERVER:-}" ] && [ ! -S /run/cups/cups.sock ] && [ -S "$host_socket" ]; then
  export CUPS_SERVER="$host_socket"
fi
exec /usr/bin/python3 "$files/share/batch-print-pdf/batch-print-pdf" "$@"
