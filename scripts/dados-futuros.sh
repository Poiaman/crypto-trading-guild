set -e
cd /opt/crypto-bot
docker compose run --rm -T freqtrade download-data \
  --config /freqtrade/user_data/config.json --config /freqtrade/user_data/config-futures.json \
  --trading-mode futures --timeframes 5m 15m 1h --timerange 20230101- </dev/null 2>&1 | grep -vE "^\s*$" | tail -15
du -sh user_data/data/binance/futures 2>/dev/null || ls user_data/data/binance
