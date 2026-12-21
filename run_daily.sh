#!/bin/bash
# التشغيل اليومي على الخادم: يسحب آخر نسخة، يحمّل الإعدادات (المستودع) والمفاتيح (ملف خاص)، ثم دورة واحدة.
cd "$(dirname "$0")" || exit 1
# خادم PythonAnywhere المجاني: الإنترنت عبر بروكسي؛ عمليات الويب قد لا ترث متغيراته
if [ -z "$https_proxy" ] && getent hosts proxy.server >/dev/null 2>&1; then
  export http_proxy=http://proxy.server:3128 https_proxy=http://proxy.server:3128
fi
git pull -q --ff-only || echo "git pull failed; using current code"
set -a
. deploy/live.env
[ -f "$HOME/bot_secrets.env" ] && . "$HOME/bot_secrets.env"
set +a
python3 main.py --once
code=$?
python3 main.py --status
exit $code
