#!/bin/bash
# Keep the MP3 archive coordinator and workers alive (pidfile based, no duplicates).
set -u
BASE=/home/ubuntu/HanserLIVE_SUPERLIB
LOG=$BASE/logs/mp3/watchdog.log
PY=python3
cd "$BASE" || exit 1
mkdir -p logs/mp3
ts() { date '+%F %T'; }

# coordinator
if ! curl -s --max-time 5 http://127.0.0.1:8765/status >/dev/null 2>&1; then
  echo "$(ts) restart coordinator" >> "$LOG"
  nohup $PY -u tools/mp3_archive.py serve --port 8765 >> logs/mp3/coordinator.log 2>&1 < /dev/null &
  sleep 2
fi

running() { # pidfile
  local pf=/var/tmp/mp3-$1.pid
  [ -f "$pf" ] || return 1
  kill -0 "$(cat "$pf" 2>/dev/null)" 2>/dev/null
}

start_local() { # name workers sources workdir buffer
  local name=$1 workers=$2 sources=$3 wd=$4 buf=$5
  if ! running "$name"; then
    echo "$(ts) start local $name" >> "$LOG"
    mkdir -p "$wd"
    nohup env PYTHONUNBUFFERED=1 $PY tools/mp3_archive.py work \
      --server http://127.0.0.1:8765 --node "$name" --workers "$workers" \
      --sources "$sources" --workdir "$wd" --buffer-gb "$buf" \
      >> "logs/mp3/worker-$name.log" 2>&1 < /dev/null &
    echo $! > "/var/tmp/mp3-$name.pid"
  fi
}

start_local local 2 official,fan,douyu /var/tmp/mp3work-local 20
start_local local2 1 official,fan /var/tmp/mp3work-l2 6
start_local local3 1 official,fan /var/tmp/mp3work-l3 6
start_local local4 1 official,fan /var/tmp/mp3work-l4 6
start_local local5 1 fan /var/tmp/mp3work-l5 6
start_local local6 1 fan /var/tmp/mp3work-l6 6
start_local local-dy1 1 douyu /var/tmp/mp3work-dy1 6
start_local local-dy2 1 douyu /var/tmp/mp3work-dy2 6
start_local local-dy3 1 douyu /var/tmp/mp3work-dy3 6
start_local local-dy4 1 douyu /var/tmp/mp3work-dy4 6


# remote node helper: $1 name, $2 workers, $3 sources, $4 workdir, $5 buffer
start_remote() {
  local name=$1 workers=$2 sources=$3 wd=$4 buf=$5
  ssh -o BatchMode=yes -o ConnectTimeout=8 amd "
    if [ -f /var/tmp/mp3-$name.pid ] && kill -0 \$(cat /var/tmp/mp3-$name.pid) 2>/dev/null; then exit 0; fi
    cd ~/hanser-mp3 && mkdir -p $wd
    nohup env PYTHONUNBUFFERED=1 python3 tools/mp3_archive.py work \
      --server http://100.115.100.96:8765 --node $name --workers $workers \
      --sources $sources --workdir $wd --buffer-gb $buf \
      >> $wd/worker.log 2>&1 < /dev/null &
    echo \$! > /var/tmp/mp3-$name.pid
  " >> "$LOG" 2>&1
}
start_remote amd 2 official,fan /var/tmp/mp3work 30
start_remote amd-dy 1 douyu /var/tmp/mp3work-dy 8

# clean stale partial downloads (>30 min old)
find /var/tmp/mp3work-local /var/tmp/mp3work-l2 /var/tmp/mp3work-dy1 /var/tmp/mp3work-dy2 /var/tmp/mp3work-dy3 \
  -type f \( -name "*.m4s" -o -name "*.m4s.part" -o -name "*.m4s.hdr" -o -name "*.part0.mp3" \) -mmin +30 -delete 2>/dev/null
ssh -o BatchMode=yes -o ConnectTimeout=8 amd 'find /var/tmp/mp3work /var/tmp/mp3work-dy -type f \( -name "*.m4s" -o -name "*.m4s.part" -o -name "*.m4s.hdr" -o -name "*.part0.mp3" \) -mmin +30 -delete 2>/dev/null' >/dev/null 2>&1

# static player server
if ! curl -s --max-time 3 http://127.0.0.1:8766/player.html >/dev/null 2>&1; then
  echo "$(ts) restart player server" >> "$LOG"
  nohup $PY -m http.server 8766 --bind 0.0.0.0 --directory output >> logs/mp3/http.log 2>&1 < /dev/null &
fi
