#!/usr/bin/env bash
set -euo pipefail

[ $# -eq 1 ] || { echo "usage: bash backup.sh <label>"; exit 1; }
label=$1
src=/home/rishabhmeel/blacksmith/build
dst=/home/rishabhmeel/backup
date=$(date +%Y%m%d)

shopt -s nullglob
copied=0
for f in "$src"/stdout.log "$src"/fuzz-summary.json "$src"/sweep-summary-*.json; do
  [ -f "$f" ] || { echo "skip (missing): $(basename "$f")"; continue; }
  base=$(basename "$f")
  out="$dst/${label}_${base%.*}_${date}.${base##*.}"
  [ -e "$out" ] && { echo "skip (exists): $out"; continue; }
  cp "$f" "$out"
  cmp -s "$f" "$out" || { echo "copy mismatch, keeping: $f"; continue; }
  rm "$f" || echo "copied but could not remove: $f"
  echo "moved: $out"
  copied=$((copied + 1))
done
echo "$copied file(s) backed up"
