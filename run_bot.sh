#!/bin/bash
# الاستخدام: run_bot.sh <settings.env> <secrets.env>
cd "$(dirname "$0")" || exit 1
if [ -z "$https_proxy" ] && getent hosts proxy.server >/dev/null 2>&1; then
  export http_proxy=http://proxy.server:3128 https_proxy=http://proxy.server:3128
fi
git pull -q --ff-only || echo "git pull failed; using current code"
set -a
. "$1"
[ -f "$2" ] && . "$2"
set +a
python3 main.py --once
code=$?
python3 main.py --status
python3 report.py 2>&1 | tail -n 12
# إعادة تحميل موقع PythonAnywhere إن تغيّر كود الويب (في النهاية: قد يقطع هذا الطلب نفسه)
cur=$(sha256sum webapp.py | cut -c1-64)
if [ "$cur" != "$(cat data/webapp_loaded_hash 2>/dev/null)" ] && ls /var/www/*_wsgi.py >/dev/null 2>&1; then
  touch /var/www/*_wsgi.py
fi
exit $code
