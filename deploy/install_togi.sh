#!/usr/bin/env bash
# Instala la instancia TOGI en el mismo VPS donde ya corre SIX STAR (/opt/clipbot). Correr como root:
#   cd /opt/clipbot && git pull && bash deploy/install_togi.sh
set -euo pipefail
cd "$(dirname "$0")/.."
.venv/bin/pip install -q -U yt-dlp   # el heatmap y las descargas de YouTube necesitan yt-dlp al día
# serif de los subtítulos (Playfair Display, variable; el bot usa el peso Black)
[ -f assets/fonts/PlayfairDisplay-Variable.ttf ] || curl -fsSL -o assets/fonts/PlayfairDisplay-Variable.ttf \
  "https://github.com/google/fonts/raw/main/ofl/playfairdisplay/PlayfairDisplay%5Bwght%5D.ttf"
[ -f config.togi.yaml ] || cp config.togi.example.yaml config.togi.yaml
mkdir -p /opt/clipbot/work-togi /opt/clipbot/music_togi
cp deploy/clipbot-togi.service /etc/systemd/system/clipbot-togi.service
systemctl daemon-reload
echo "Listo. Llena config.togi.yaml y luego:"
echo "  CLIPBOT_CONFIG=config.togi.yaml CLIPBOT_DB=togi.db .venv/bin/python scripts/youtube_auth.py togi"
echo "  CLIPBOT_CONFIG=config.togi.yaml CLIPBOT_DB=togi.db .venv/bin/python -m clipbot.togi.main --once --dry-run"
echo "  systemctl enable --now clipbot-togi && journalctl -u clipbot-togi -f"
