#!/bin/bash
# שומר על הממסר ועל המנהרה, ומעדכן את האתר בכתובת הנוכחית. אם השרת השני נפל, לוקח את התפקיד שלו.
cd "$(dirname "$0")"
K=$(cat rckey.txt 2>/dev/null)
PUB=https://spot-play.pages.dev
LASTPOST=0
while true; do
  if ! curl -s -m 5 http://127.0.0.1:18765/health | grep -q ok; then
    pkill -f "$PWD/relay.py" 2>/dev/null
    RC_PORT=18765 setsid nohup python3 "$PWD/relay.py" >> relay.log 2>&1 < /dev/null &
    sleep 2
  fi
  if ! pgrep -f "cloudflared tunnel --no-autoupdate --url http://127.0.0.1:18765" >/dev/null; then
    setsid nohup ./cloudflared tunnel --no-autoupdate --url http://127.0.0.1:18765 > tunnel.log 2>&1 < /dev/null &
    sleep 15
  fi
  U=$(grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' tunnel.log 2>/dev/null | grep -v '^https://api\.' | tail -1)
  C=$(curl -s -m 10 -o /dev/null -w '%{http_code}' -X POST "$PUB/rc/p/open?k=zz")
  NOW=$(date +%s)
  if [ "$C" != "400" ] && [ -n "$U" ] && [ $((NOW-LASTPOST)) -ge 50 ]; then
    if [ "$(curl -s -m 10 -o /dev/null -w '%{http_code}' -X POST "$U/p/open?k=zz")" = "400" ]; then
      R=$(curl -s -m 15 -X POST -H "x-rc-key: $K" --data "$U" "$PUB/rcurl")
      LASTPOST=$NOW
      echo "$(date) posted $U -> $R" >> wd.log
    fi
  fi
  sleep 20
done
