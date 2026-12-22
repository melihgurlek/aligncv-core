#!/usr/bin/env bash
# Check the Radar twice a day and post a desktop notification when something worth a look turns up,
# and a phone notification for each new Strong or Good fit when settings.json has phone_alerts_topic.
#
#   scripts/install-radar-timer.sh            install and start: daily at 10:00 and 18:00, and at
#                                             the next boot if the laptop was off or asleep then
#   scripts/install-radar-timer.sh --remove   stop it and remove the units
#
# A systemd user timer, so no root and nothing runs outside your session. Each run reads at most
# reads_per_check postings from radar/watch.yaml (20 by default, about a cent each), and only
# postings that are new and get through your filters. Logs: journalctl --user -u aligncv-radar
set -euo pipefail

units="$HOME/.config/systemd/user"
if [[ ${1:-} == --remove ]]; then
  systemctl --user disable --now aligncv-radar.timer 2>/dev/null || true
  rm -f "$units/aligncv-radar.service" "$units/aligncv-radar.timer"
  systemctl --user daemon-reload
  echo "removed"
  exit 0
fi

repo=$(cd "$(dirname "$0")/.." && pwd)
uv=$(command -v uv) || { echo "uv is not on PATH"; exit 1; }
[[ -f $repo/radar/watch.yaml ]] || { echo "Watch a company from the Radar first: there is nothing to check."; exit 1; }

mkdir -p "$units"
cat > "$units/aligncv-radar.service" <<EOF
[Unit]
Description=AlignCV Radar: check the watched job boards
# At most three tries a slot: a run that keeps failing is not retried all day.
StartLimitIntervalSec=3h
StartLimitBurst=3

[Service]
Type=oneshot
WorkingDirectory=$repo
ExecStart=$uv run python -m aligncv.radar --notify
# A oneshot has no timeout of its own, so a hung run would hold the slot for good. A failed run
# (no network after a wake exits non-zero) is tried again in ten minutes rather than 8 to 14
# hours later at the next slot.
TimeoutStartSec=20min
Restart=on-failure
RestartSec=10min
EOF

cat > "$units/aligncv-radar.timer" <<EOF
[Unit]
Description=Check the AlignCV Radar twice a day

[Timer]
OnCalendar=*-*-* 10,18:00
Persistent=true
RandomizedDelaySec=10m

[Install]
WantedBy=timers.target
EOF

systemctl --user daemon-reload
systemctl --user enable --now aligncv-radar.timer
systemctl --user list-timers aligncv-radar.timer --no-pager
echo
echo "Run one now:  systemctl --user start aligncv-radar.service"
echo "Its output:   journalctl --user -u aligncv-radar -n 50 --no-pager"
