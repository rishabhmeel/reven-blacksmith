#!/usr/bin/env bash
# thresh.sh — THRESH latency probe (row-hit vs row-conflict histogram).
#   - disables CPU turbo (restored on exit) so timings match a real attack run
#   - ensures ONE 1GB hugepage for the probe (maps MAP_HUGETLB|MAP_HUGE_1GB):
#       * if none was reserved, reserve one here and FREE it again on exit
#       * if one was already reserved, use it and LEAVE it reserved
#   - writes the histogram to out/thresh.txt
# Read the valley between the two clusters, then:
#   python3 src/reven_patch.py --write --thresh <valley>
#
# Run it (re-execs with sudo; root needed for hugepage sysfs + turbo toggle):
#   bash thresh.sh     (or: sudo bash thresh.sh)

set -u

# ============================ EDIT THESE ============================
CORE=1          # CPU core to pin the probe to (same core the attack uses)
# ====================================================================

SELF="$(readlink -f "$0")"
cd "$(dirname "$SELF")" || exit 1

# re-exec as root (hugepage sysfs + turbo toggle need it)
if [ "$(id -u)" -ne 0 ]; then
  exec sudo -- bash "$SELF" "$@"
fi

OUT_DIR=out
THRESH_OUT="$OUT_DIR/thresh.txt"
PROBE="$OUT_DIR/probe"
PROBE_SRC=src/probe.c
mkdir -p "$OUT_DIR"

# ---------- build probe if needed ----------
if [ ! -x "$PROBE" ] || [ "$PROBE_SRC" -nt "$PROBE" ]; then
  echo "[*] building probe ..."
  gcc -O2 -o "$PROBE" "$PROBE_SRC" || { echo "[!] probe build failed"; exit 1; }
fi

# ---------- disable turbo (best effort), restore on exit ----------
TURBO_RESTORE=""
NT=/sys/devices/system/cpu/intel_pstate/no_turbo
BOOST=/sys/devices/system/cpu/cpufreq/boost
if [ -w "$NT" ]; then
  TURBO_RESTORE="nt:$(cat "$NT")"; echo 1 > "$NT"
  echo "[*] turbo disabled (no_turbo=1)"
elif [ -w "$BOOST" ]; then
  TURBO_RESTORE="boost:$(cat "$BOOST")"; echo 0 > "$BOOST"
  echo "[*] turbo/boost disabled (boost=0)"
else
  echo "[!] no turbo control found; continuing (timings may be noisier)"
fi

# ---------- ensure a 1GB hugepage; remember whether WE reserved it ----------
HP1G=/sys/kernel/mm/hugepages/hugepages-1048576kB/nr_hugepages
HP_RESERVED_BY_US=0
HP_OK=0
if [ -f "$HP1G" ]; then
  BEFORE="$(cat "$HP1G")"
  if [ "$BEFORE" -ge 1 ]; then
    echo "[*] 1GB hugepage already reserved ($BEFORE) -> using it, leaving it as-is"
    HP_OK=1
  else
    echo "[*] no 1GB hugepage reserved; trying to reserve one ..."
    echo 3 > /proc/sys/vm/drop_caches 2>/dev/null   # free page cache to find 1GB contiguous
    echo 1 > "$HP1G" 2>/dev/null
    if [ "$(cat "$HP1G")" -ge 1 ]; then
      echo "[*] reserved one 1GB hugepage (will free it again on exit)"
      HP_RESERVED_BY_US=1
      HP_OK=1
    else
      echo "[!] could NOT reserve a 1GB hugepage at runtime (RAM too fragmented)."
      echo "    reserve it at boot instead: add to the kernel cmdline"
      echo "      default_hugepagesz=1G hugepagesz=1G hugepages=1"
      echo "    (edit /etc/default/grub -> GRUB_CMDLINE_LINUX, sudo update-grub, reboot)."
    fi
  fi
else
  echo "[!] kernel has no 1GB hugepage support."
fi

cleanup() {
  # free the hugepage ONLY if WE reserved it; leave a pre-existing one alone
  if [ "$HP_RESERVED_BY_US" -eq 1 ]; then
    echo 0 > "$HP1G" 2>/dev/null
    echo "[*] freed the 1GB hugepage we reserved"
  fi
  case "$TURBO_RESTORE" in
    nt:*)    echo "${TURBO_RESTORE#nt:}"    > "$NT"    2>/dev/null ;;
    boost:*) echo "${TURBO_RESTORE#boost:}" > "$BOOST" 2>/dev/null ;;
  esac
}
trap cleanup EXIT

if [ "$HP_OK" -ne 1 ]; then
  echo "[!] no 1GB hugepage available; cannot run the probe. Aborting."
  exit 1
fi

# ---------- run the probe ----------
echo "[*] THRESH histogram (pick the valley between the two clusters):"
{
  echo "# ===================== THRESH latency histogram ====================="
  echo "# pick the valley between the row-hit cluster and the conflict cluster,"
  echo "# then: python3 src/reven_patch.py --write --thresh <valley>"
  taskset -c "$CORE" "./$PROBE"
} 2>&1 | tee "$THRESH_OUT"

# hand output back to the invoking user (created as root)
if [ -n "${SUDO_USER:-}" ]; then
  chown -R "$SUDO_USER":"$(id -gn "$SUDO_USER")" "$OUT_DIR" 2>/dev/null || true
fi

echo
echo "===================== $THRESH_OUT ====================="
cat "$THRESH_OUT"
