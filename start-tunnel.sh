#!/bin/bash
set -e

# Load env
source "$(dirname "$0")/.env"

# Set your server public HTTPS URL here (see README.md#webhook-setup)
PERMANENT_WEBHOOK_URL="https://YOUR_SERVER_DOMAIN/webhook"
WABA_ID="${WHATSAPP_BUSINESS_ACCOUNT_ID}"

echo "[$(date)] Subscribing WABA to app messages..."
RESP=$(curl -s -X POST "https://graph.facebook.com/v19.0/${WABA_ID}/subscribed_apps" \
  -H "Authorization: Bearer $WHATSAPP_ACCESS_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"subscribed_fields":["messages"]}')
echo "[$(date)] WABA subscription: $RESP"

# Optional: cloudflared tunnel for dev/testing
# Install: https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/
if command -v cloudflared &>/dev/null; then
  mkdir -p logs
  cloudflared tunnel --url http://localhost:8000 --no-autoupdate &>./logs/tunnel.log &
  sleep 8
  TUNNEL_URL=$(grep -o 'https://[a-z0-9-]*.trycloudflare.com' ./logs/tunnel.log | head -1)
  echo "${TUNNEL_URL:-none}" > ./data/tunnel_url.txt
  echo "[$(date)] Tunnel URL: ${TUNNEL_URL}"
fi

echo "[$(date)] Webhook: $PERMANENT_WEBHOOK_URL"
wait
