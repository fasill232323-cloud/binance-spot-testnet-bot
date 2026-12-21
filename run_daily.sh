#!/bin/bash
# الحساب الحقيقي (حاليًا DRY_RUN حسب deploy/live.env)
exec bash "$(dirname "$0")/run_bot.sh" deploy/live.env "$HOME/bot_secrets.env"
