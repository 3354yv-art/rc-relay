#!/bin/bash
# שימוש: install.sh <מפתח>
D="$HOME/rcrelay"; mkdir -p "$D"; cd "$D" || exit 1
R=https://raw.githubusercontent.com/3354yv-art/rc-relay/main
curl -fsSL $R/relay.py -o relay.py && curl -fsSL $R/viewer.html -o viewer.html && curl -fsSL $R/wd.sh -o wd.sh || { echo download failed; exit 1; }
chmod +x wd.sh
[ -n "$1" ] && echo "$1" > rckey.txt && chmod 600 rckey.txt
case "$(uname -m)" in aarch64) A=arm64;; *) A=amd64;; esac
[ -x cloudflared ] || { curl -fsSL -o cloudflared "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-$A" && chmod +x cloudflared; }
(crontab -l 2>/dev/null | grep -v rcrelay; echo "* * * * * flock -n /tmp/rcwd.lock $D/wd.sh >/dev/null 2>&1 # rcrelay") | crontab - 2>&1 | head -c 100
pkill -f "$D/wd.sh"; pkill -f "$D/relay.py"; pkill -f "cloudflared tunnel --no-autoupdate --url http://127.0.0.1:8765"; pkill -f "cloudflared tunnel --no-autoupdate --url http://127.0.0.1:18765"
sleep 70
echo "host: $(hostname) dir: $D"
pgrep -af 'relay.py|cloudflared|wd.sh' | cut -c1-70
tail -n 2 wd.log 2>/dev/null
