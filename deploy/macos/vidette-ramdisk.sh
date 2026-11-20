#!/bin/sh
# A RAM disk for the collectors' rings (docs/collect.md#the-ring-in-ram---ring-dir).
#
#   vidette-ramdisk.sh [NAME] [SIZE_MB] [FOLDER ...]
#
# Creates /Volumes/NAME (default VidetteRAM, 1400 MB) in memory, unless it is mounted
# already: run it as often as you like. Each FOLDER is created inside it (optional; a
# collector started with `--ring-dir /Volumes/NAME` creates its own). Nothing on it
# survives a restart, which is the point: a continuous camera's lookback ring rewrites
# itself all day, and in RAM that costs the SSD nothing.
#
# The memory is taken as the disk fills and is given back only when it is ejected
# (`hdiutil detach /Volumes/NAME`), so size it for the rings, not for the machine: the
# rings' --ring-size together, plus room for a few clips being cut (each at most --max
# of video), plus a tenth. Spotlight is told to stay off it.
#
# launchd runs it at login: deploy/macos/dev.vidette.ramdisk.plist.
set -eu

name="${1:-VidetteRAM}"
size_mb="${2:-1400}"
[ $# -gt 0 ] && shift
[ $# -gt 0 ] && shift

case "$name" in
  *[!A-Za-z0-9_-]* | "") echo "error: the name takes letters, digits, '_' and '-'" >&2; exit 2 ;;
esac
case "$size_mb" in
  *[!0-9]* | "") echo "error: the size is a number of MB" >&2; exit 2 ;;
esac
if [ "$size_mb" -lt 64 ]; then
  echo "error: $size_mb MB is too small for a ring" >&2
  exit 2
fi

mount_point="/Volumes/$name"
if mount | grep -q " on $mount_point (" ; then
  echo "$mount_point is mounted already"
else
  sectors=$((size_mb * 2048))  # 512-byte sectors
  device=$(hdiutil attach -nobrowse -nomount "ram://$sectors" | awk 'NR == 1 { print $1 }')
  if [ -z "$device" ]; then
    echo "error: hdiutil gave no device for a $size_mb MB RAM disk" >&2
    exit 1
  fi
  if ! diskutil erasevolume HFS+ "$name" "$device" >/dev/null; then
    hdiutil detach "$device" >/dev/null 2>&1 || true
    echo "error: could not format $device as $name" >&2
    exit 1
  fi
  touch "$mount_point/.metadata_never_index"
  mdutil -i off "$mount_point" >/dev/null 2>&1 || true
  chmod 700 "$mount_point"
  echo "$mount_point: a $size_mb MB RAM disk on $device"
fi

for folder in "$@"; do
  case "$folder" in
    /* | *..*) echo "error: '$folder' must be a path inside the RAM disk" >&2; exit 2 ;;
  esac
  mkdir -p "$mount_point/$folder"
done
