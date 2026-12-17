#!/bin/bash
# Keep 9 MP4 workers alive; stop launching when no pending/claimed work.
cd /home/ubuntu/HanserLIVE_SUPERLIB || exit 1
PENDING=$(python3 - <<'PY'
import sqlite3
c=sqlite3.connect('data/mp4/jobs.db')
print(c.execute("select count(*) from jobs where status in ('pending','claimed')").fetchone()[0])
PY
)
[ "${PENDING:-0}" -eq 0 ] && exit 0
mkdir -p logs/mp4 /var/tmp/mp4work
for n in w1 w2 w3 w4 w5 w6 w7 w8 w9; do
  if ! pgrep -f "mp4_archive.py work --node $n " >/dev/null 2>&1; then
    setsid nohup env PYTHONUNBUFFERED=1 python3 tools/mp4_archive.py work --node $n --workdir /var/tmp/mp4work >> logs/mp4/$n.log 2>&1 < /dev/null &
    sleep 1
  fi
done
