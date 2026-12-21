#!/bin/bash
# العرض التجريبي على Testnet
exec bash "$(dirname "$0")/run_bot.sh" deploy/demo.env "$HOME/testnet_secrets.env"
