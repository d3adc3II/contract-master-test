#!/usr/bin/env bash
# OrcaUP's swap of Orca on RH3, with the upgrade gate, a health check and an automatic rollback (D3S-312).
# The same script serves every version: never copy an older script from /opt/orca and never edit this one per version.
# How to install and start it: docs/operations/orca.md, "Orca upgrades on RH3".
#
#     rh3-swap.sh <new version> <sha256 of the new official AppImage>
#
# Runs as root from its own systemd unit, with the AppImage staged at /opt/orca/orca-linux.AppImage.staged-<new>.
# The outcome is in /opt/orca/rh3-swap-result-<new>.log.
set -uo pipefail

TO="${1:-}" EXPECTED_SHA="${2:-}"
version='^[0-9]+\.[0-9]+\.[0-9]+$'
if [[ $# -ne 2 || ! "$TO" =~ $version || ! "$EXPECTED_SHA" =~ ^[0-9a-f]{64}$ ]]; then
  echo "usage: $0 <new version> <sha256 of the new AppImage>" >&2
  exit 2
fi

DAY="$(date +%Y%m%d)"
STAGED="/opt/orca/orca-linux.AppImage.staged-$TO"
TARGET="/opt/orca/orca-linux.AppImage"
BACKUP="/opt/orca/orca-linux.AppImage.pre-$TO-$DAY"
STATE_BACKUP="/opt/orca/rh3-state-pre-$TO-$DAY"
LOG="/opt/orca/orcaup-rh3-swap-$TO.log"
RESULT="/opt/orca/rh3-swap-result-$TO.log"
VERIFY_OUT="/opt/orca/orcaup-rh3-verify-$TO.txt"
ORCA_BIN="/home/d3/.config/orca/linux-orca-cli-shim/orca"
GATE="/home/d3/orca/workspaces/Main/contract-master/scripts/orca_upgrade_gate.py"

gate() {
  runuser -u d3 -- env HOME=/home/d3 \
    PATH="/home/d3/.config/orca/linux-orca-cli-shim:/home/d3/.local/bin:/usr/local/bin:/usr/bin:/bin" \
    /usr/bin/python3 "$GATE" "$1" --target "$TO" 2>&1
}

exec >"$LOG" 2>&1

echo "RESULT=PENDING" >"$RESULT"
FROM="$(runuser -u d3 -- env HOME=/home/d3 "$TARGET" --version 2>/dev/null | tail -n 1)"
if [[ ! "$FROM" =~ $version ]]; then
  echo "FATAL: cannot read the installed version from $TARGET: $FROM"
  echo "RESULT=ABORTED_INSTALLED_VERSION_UNREADABLE (host unchanged)" >"$RESULT"
  chmod 0644 "$LOG" "$RESULT" || true
  exit 1
fi
echo "[$(date -Is)] RH3 swap $FROM -> $TO starting"
actual="$(sha256sum "$STAGED" | awk '{print $1}')"
if [[ "$actual" != "$EXPECTED_SHA" ]]; then
  echo "FATAL: staged checksum mismatch staged=$actual expected=$EXPECTED_SHA"
  echo "RESULT=ABORTED_CHECKSUM_MISMATCH (host unchanged on $FROM)" >"$RESULT"
  chmod 0644 "$LOG" "$RESULT" || true
  exit 1
fi

echo "[$(date -Is)] Checking the upgrade gate for $TO..."
if ! gate_freeze_out="$(gate freeze)"; then
  echo "GATE FREEZE FAILED: $gate_freeze_out"
  echo "RESULT=ABORTED_GATE_REFUSED (host unchanged on $FROM)" >"$RESULT"
  chmod 0644 "$LOG" "$RESULT" || true
  exit 1
fi
echo "GATE FREEZE: $gate_freeze_out"

echo "[$(date -Is)] Stopping orca-serve.service..."
systemctl stop orca-serve.service || { echo "FATAL: stop failed (coordinator may be frozen by the gate)"; echo "RESULT=ABORTED_STOP_FAILED (host unchanged on $FROM)" >"$RESULT"; chmod 0644 "$LOG" "$RESULT"; exit 1; }

if [[ ! -d "$STATE_BACKUP" ]]; then
  echo "[$(date -Is)] Backing up quiescent state files to $STATE_BACKUP..."
  mkdir -m 0700 "$STATE_BACKUP"
  shopt -s nullglob
  for f in /home/d3/.config/orca/*.db* /home/d3/.config/orca/*.sqlite* /home/d3/.config/orca/*.json /home/d3/.config/orca/*.key; do
    cp -a "$f" "$STATE_BACKUP/"
  done
  shopt -u nullglob
fi

if [[ ! -f "$BACKUP" ]]; then
  echo "[$(date -Is)] Backing up current AppImage to $BACKUP..."
  cp -a "$TARGET" "$BACKUP" || { echo "FATAL: AppImage backup failed"; systemctl start orca-serve.service; echo "RESULT=ABORTED_BACKUP_FAILED (host unchanged on $FROM)" >"$RESULT"; chmod 0644 "$LOG" "$RESULT"; exit 1; }
fi

echo "[$(date -Is)] Installing staged $TO to $TARGET..."
if ! install -m 0755 -o root -g root "$STAGED" "$TARGET"; then
  echo "FATAL: install failed; restoring $BACKUP"
  install -m 0755 -o root -g root "$BACKUP" "$TARGET"
  restorecon -v "$TARGET" || true
  systemctl start orca-serve.service
  echo "RESULT=ABORTED_INSTALL_FAILED_ROLLED_BACK_TO_$FROM" >"$RESULT"
  chmod 0644 "$LOG" "$RESULT"
  exit 1
fi
restorecon -v "$TARGET" || true
rm -f "$STAGED"

echo "[$(date -Is)] Starting orca-serve.service..."
systemctl start orca-serve.service

echo "[$(date -Is)] Waiting for Orca $TO runtime and graph readiness..."
ready=0
for i in $(seq 1 90); do
  if out="$(runuser -u d3 -- env HOME=/home/d3 "$ORCA_BIN" status --json 2>/dev/null)"; then
    if python3 -c '
import json, sys
d = json.load(sys.stdin)
res = d.get("result", {})
r = res.get("runtime", {})
g = res.get("graph", {}).get("state")
sys.exit(0 if d.get("ok") and r.get("state") == "ready" and r.get("connectionState") == "connected" and g == "ready" and r.get("appVersion") == sys.argv[1] else 1)
' "$TO" <<<"$out"; then
      ready=1
      break
    fi
  fi
  sleep 2
done

rolled_back=0
if [[ "$ready" -eq 0 ]]; then
  echo "[$(date -Is)] Health check FAILED; rolling back to $BACKUP..."
  systemctl stop orca-serve.service || true
  install -m 0755 -o root -g root "$BACKUP" "$TARGET"
  restorecon -v "$TARGET" || true
  systemctl start orca-serve.service
  rolled_back=1
  sleep 20
fi

gate_unfreeze_out="skipped"
unfreeze_failed=0
if [[ "$ready" -eq 1 && "$rolled_back" -eq 0 ]]; then
  echo "[$(date -Is)] Unfreezing the coordinator through the gate for $TO..."
  if ! gate_unfreeze_out="$(gate unfreeze)"; then
    unfreeze_failed=1
    echo "GATE UNFREEZE FAILED: $gate_unfreeze_out"
  else
    echo "GATE UNFREEZE: $gate_unfreeze_out"
  fi
else
  echo "[$(date -Is)] Gate unfreeze skipped (ready=$ready rolled_back=$rolled_back)."
fi

echo "[$(date -Is)] Collecting verification (ready=$ready rolled_back=$rolled_back unfreeze_failed=$unfreeze_failed)..."
{
  echo "=== TIMESTAMP: $(date -Is) ==="
  echo "=== READY_LOOP: $ready ==="
  echo "=== ROLLED_BACK: $rolled_back ==="
  echo "=== SYSTEMCTL STATUS ==="
  systemctl is-active orca-serve.service || true
  systemctl show -p MainPID,ActiveState,SubState orca-serve.service || true
  echo "=== APPIMAGE VERSION ==="
  runuser -u d3 -- env HOME=/home/d3 "$TARGET" --version || true
  echo "=== APPIMAGE SHA256 ==="
  sha256sum "$TARGET" || true
  echo "=== ORCA VERSION ==="
  runuser -u d3 -- env HOME=/home/d3 "$ORCA_BIN" --version || true
  echo "=== ORCA STATUS ==="
  runuser -u d3 -- env HOME=/home/d3 "$ORCA_BIN" status || true
  echo "=== ORCA STATUS JSON ==="
  runuser -u d3 -- env HOME=/home/d3 "$ORCA_BIN" status --json || true
  echo "=== PLUGIN CATALOG LIST ==="
  runuser -u d3 -- env HOME=/home/d3 "$ORCA_BIN" plugin catalog list --json || true
  echo "=== PLUGIN LIST ==="
  runuser -u d3 -- env HOME=/home/d3 "$ORCA_BIN" plugin list || true
  echo "=== SKILLS UPDATE ==="
  runuser -u d3 -- env HOME=/home/d3 "$ORCA_BIN" skills update --all --json || true
  echo "=== SKILLS LIST ==="
  runuser -u d3 -- env HOME=/home/d3 "$ORCA_BIN" skills list || true
  echo "=== ORCHESTRATION RUN-LIST ==="
  runuser -u d3 -- env HOME=/home/d3 "$ORCA_BIN" orchestration run-list --json || true
  echo "=== GATE UNFREEZE ==="
  echo "unfreeze_failed=$unfreeze_failed"
  echo "gate_unfreeze_out=$gate_unfreeze_out"
} >"$VERIFY_OUT" 2>&1 || true

if [[ "$rolled_back" -eq 1 ]]; then
  echo "RESULT=ROLLED_BACK_TO_$FROM at $(date -Is) (verify: $VERIFY_OUT)" >"$RESULT"
elif [[ "$unfreeze_failed" -eq 1 ]]; then
  echo "RESULT=READY on $TO at $(date -Is); GATE UNFREEZE FAILED, coordinator may stay frozen (verify: $VERIFY_OUT)" >"$RESULT"
else
  echo "RESULT=READY on $TO at $(date -Is) (verify: $VERIFY_OUT)" >"$RESULT"
fi
echo "[$(date -Is)] Done. ready=$ready rolled_back=$rolled_back"
cat "$RESULT" >>"$LOG"
chmod 0644 "$VERIFY_OUT" "$LOG" "$RESULT" || true
