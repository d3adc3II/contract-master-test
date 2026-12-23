#!/usr/bin/env bash
# OrcaUP's swap of Orca on RH3, with the upgrade gate, a health check and an automatic rollback (D3S-312).
# The same script serves every version: never copy an older script from /opt/orca and never edit this one per version.
# How to install and start it: docs/operations/orca.md, "Orca upgrades on RH3".
#
#     rh3-swap.sh <new version> <sha256 of the new official AppImage>
#
# Runs as root from its own systemd unit, with the AppImage staged at /opt/orca/orca-linux.AppImage.staged-<new>.
# The outcome is in /opt/orca/rh3-swap-result-<new>.log; the exit code is 0 only when Orca runs the new version.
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

abort() { # <result> <log message>
  echo "FATAL: $2"
  echo "RESULT=$1" >"$RESULT"
  chmod 0644 "$LOG" "$RESULT" || true
  exit 1
}

wait_ready() { # <version>: Orca runs it, connected and with its graph ready
  echo "[$(date -Is)] Waiting for Orca $1 runtime and graph readiness..."
  local out
  for _ in $(seq 1 90); do
    if out="$(runuser -u d3 -- env HOME=/home/d3 "$ORCA_BIN" status --json 2>/dev/null)" && python3 -c '
import json, sys
d = json.load(sys.stdin)
res = d.get("result", {})
r = res.get("runtime", {})
g = res.get("graph", {}).get("state")
sys.exit(0 if d.get("ok") and r.get("state") == "ready" and r.get("connectionState") == "connected" and g == "ready" and r.get("appVersion") == sys.argv[1] else 1)
' "$1" <<<"$out"; then
      return 0
    fi
    sleep 2
  done
  return 1
}

back_up_state() { # a folder counts as a backup only when every copy in it succeeded
  local files
  shopt -s nullglob
  files=(/home/d3/.config/orca/*.db* /home/d3/.config/orca/*.sqlite* /home/d3/.config/orca/*.json /home/d3/.config/orca/*.key)
  shopt -u nullglob
  rm -rf "$STATE_BACKUP.partial" && mkdir -m 0700 "$STATE_BACKUP.partial" || return 1
  if [[ ${#files[@]} -gt 0 ]]; then
    cp -a "${files[@]}" "$STATE_BACKUP.partial/" || return 1
  fi
  mv -T "$STATE_BACKUP.partial" "$STATE_BACKUP"
}

abort_unchanged() { # Orca is stopped and nothing was installed: start it again
  local started=""
  systemctl start orca-serve.service || started="; ORCA DID NOT START"
  abort "ABORTED_BACKUP_FAILED (host unchanged on $FROM; coordinator frozen$started)" "$1"
}

restore() { # put the old version back and prove that it runs
  install -m 0755 -o root -g root "$BACKUP" "$TARGET" || return 1
  restorecon -v "$TARGET" || true
  systemctl start orca-serve.service && wait_ready "$FROM"
}

exec >"$LOG" 2>&1

echo "RESULT=PENDING" >"$RESULT"
FROM="$(runuser -u d3 -- env HOME=/home/d3 "$TARGET" --version 2>/dev/null | tail -n 1)"
[[ "$FROM" =~ $version ]] || abort "ABORTED_INSTALLED_VERSION_UNREADABLE (host unchanged)" "cannot read the installed version from $TARGET: $FROM"
echo "[$(date -Is)] RH3 swap $FROM -> $TO starting"
actual="$(sha256sum "$STAGED" | awk '{print $1}')"
[[ "$actual" == "$EXPECTED_SHA" ]] || abort "ABORTED_CHECKSUM_MISMATCH (host unchanged on $FROM)" "staged checksum mismatch staged=$actual expected=$EXPECTED_SHA"

echo "[$(date -Is)] Checking the upgrade gate for $TO..."
gate_freeze_out="$(gate freeze)" || abort "ABORTED_GATE_REFUSED (host unchanged on $FROM)" "gate freeze failed: $gate_freeze_out"
echo "GATE FREEZE: $gate_freeze_out"

echo "[$(date -Is)] Stopping orca-serve.service..."
systemctl stop orca-serve.service || abort "ABORTED_STOP_FAILED (host unchanged on $FROM; coordinator frozen)" "stop failed"

if [[ ! -d "$STATE_BACKUP" ]]; then
  echo "[$(date -Is)] Backing up quiescent state files to $STATE_BACKUP..."
  back_up_state || abort_unchanged "state backup failed"
fi

if [[ ! -f "$BACKUP" ]]; then
  echo "[$(date -Is)] Backing up current AppImage to $BACKUP..."
  cp -a "$TARGET" "$BACKUP.partial" && mv -T "$BACKUP.partial" "$BACKUP" || abort_unchanged "AppImage backup failed"
fi

echo "[$(date -Is)] Installing staged $TO to $TARGET..."
if ! install -m 0755 -o root -g root "$STAGED" "$TARGET"; then
  echo "[$(date -Is)] Install failed; restoring $BACKUP..."
  restore || abort "ROLLBACK_FAILED: $FROM is not healthy after a failed install of $TO; coordinator frozen" "restore failed"
  abort "ABORTED_INSTALL_FAILED_ROLLED_BACK_TO_$FROM (coordinator frozen)" "install failed"
fi
restorecon -v "$TARGET" || true
rm -f "$STAGED"

echo "[$(date -Is)] Starting orca-serve.service..."
systemctl start orca-serve.service

ready=0 rolled_back=0 restored=0
if wait_ready "$TO"; then
  ready=1
else
  echo "[$(date -Is)] Health check FAILED; rolling back to $BACKUP..."
  rolled_back=1
  systemctl stop orca-serve.service || true
  restore && restored=1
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

echo "[$(date -Is)] Collecting verification (ready=$ready rolled_back=$rolled_back restored=$restored unfreeze_failed=$unfreeze_failed)..."
{
  echo "=== TIMESTAMP: $(date -Is) ==="
  echo "=== READY_LOOP: $ready ==="
  echo "=== ROLLED_BACK: $rolled_back (old version healthy: $restored) ==="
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

if [[ "$rolled_back" -eq 1 && "$restored" -eq 0 ]]; then
  echo "RESULT=ROLLBACK_FAILED: $FROM is not healthy after a failed start of $TO; coordinator frozen (verify: $VERIFY_OUT)" >"$RESULT"
elif [[ "$rolled_back" -eq 1 ]]; then
  echo "RESULT=ROLLED_BACK_TO_$FROM at $(date -Is) (verify: $VERIFY_OUT)" >"$RESULT"
elif [[ "$unfreeze_failed" -eq 1 ]]; then
  echo "RESULT=READY on $TO at $(date -Is); GATE UNFREEZE FAILED, coordinator may stay frozen (verify: $VERIFY_OUT)" >"$RESULT"
else
  echo "RESULT=READY on $TO at $(date -Is) (verify: $VERIFY_OUT)" >"$RESULT"
fi
echo "[$(date -Is)] Done. ready=$ready rolled_back=$rolled_back"
cat "$RESULT" >>"$LOG"
chmod 0644 "$VERIFY_OUT" "$LOG" "$RESULT" || true
[[ "$ready" -eq 1 ]]
