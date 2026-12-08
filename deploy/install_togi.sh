#!/usr/bin/env bash
# Instala la instancia TOGI en el mismo VPS donde ya corre SIX STAR (/opt/clipbot). Correr como root:
#   cd /opt/clipbot && git pull && bash deploy/install_togi.sh
set -euo pipefail
cd "$(dirname "$0")/.."
command -v ffmpeg >/dev/null || (apt-get update -qq && apt-get install -y -qq ffmpeg)
.venv/bin/pip install -q -r requirements.txt
.venv/bin/pip install -q -U "yt-dlp[default]"   # heatmap y descargas de YouTube necesitan yt-dlp al día
# yt-dlp necesita un runtime de JavaScript para YouTube (deno)
command -v deno >/dev/null || [ -x /root/.deno/bin/deno ] || (curl -fsSL https://deno.land/install.sh | sh -s -- -y >/dev/null)
[ -x /root/.deno/bin/deno ] && ln -sf /root/.deno/bin/deno /usr/local/bin/deno
# serif de los subtítulos (Playfair Display, variable; el bot usa el peso Black)
[ -f assets/fonts/PlayfairDisplay-Variable.ttf ] || curl -fsSL -o assets/fonts/PlayfairDisplay-Variable.ttf \
  "https://github.com/google/fonts/raw/main/ofl/playfairdisplay/PlayfairDisplay%5Bwght%5D.ttf"
[ -f config.togi.yaml ] || cp config.togi.example.yaml config.togi.yaml
mkdir -p /opt/clipbot/work-togi /opt/clipbot/music_togi   # aquí van los mp3 (no se suben a GitHub)
cp deploy/clipbot-togi.service /etc/systemd/system/clipbot-togi.service
systemctl daemon-reload
echo "Listo. Llena config.togi.yaml (anthropic_api_key, telegram_bot_token, telegram_chat_id), copia los mp3 a"
echo "/opt/clipbot/music_togi y luego:"
echo "  CLIPBOT_CONFIG=config.togi.yaml CLIPBOT_DB=togi.db .venv/bin/python -m clipbot.togi.main --once --dry-run"
echo "  systemctl enable --now clipbot-togi && journalctl -u clipbot-togi -f"
