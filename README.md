# SIX STAR ClipBot

Bot que corre 24/7 en un VPS y produce y publica clips de streamers de GTA 6 para SIX STAR
(YouTube ES/EN, y TikTok/Instagram cuando se active), sin depender de las tareas de Claude.

## Qué hace cada 10 minutos (07:00–23:00, hora de Costa Rica)

1. **Radar**
   - Clips de GTA 6 en tendencia en Twitch, ordenados por velocidad (vistas por hora).
   - Picos de chat en los 3 streams más vistos de cada idioma. Pesan más las risas y el hype; el spam pesa menos.
2. **Grabación en vivo** (Streamlink): los 4 streams más grandes se graban con un buffer de 15 min.
   Cuando el chat explota, el momento ya está grabado y no hay que esperar al VOD.
3. **Corte**
   - Inicio y fin en pausas reales del habla (faster-whisper + VAD). Dura 12–30 s.
   - Empieza donde arranca la situación.
4. **Cámara**: OpenCV (YuNet) detecta la cara del streamer y arma el recorte de la webcam.
   Si no hay cara, el clip no se publica.
5. **Filtro de calidad**: la API de Claude ve 4 cuadros y la transcripción. Decide si se entiende solo y escribe:
   - el título ES/EN (quién + qué hacía + qué pasó, spoilers sin revelar);
   - la pregunta del primer comentario.
6. **Render v5** (`clipbot/rendk5.py`): el formato oficial de SIX STAR.
   - Cámara arriba, juego abajo, línea neón, título en cajas de color, marca discreta.
   - Sin subtítulos (se activan con `accounts.*.subs: true`).
   - Export 1080x1920 a 60 fps, crf 12.
7. **Publicación**
   - YouTube con la API oficial: miniatura y primer comentario.
   - TikTok/IG con Upload-Post, cuando `tiktok: true`.
8. **Aviso por Telegram** con los links. Si TikTok sigue manual, llega también el archivo original
   como documento y el caption listo para copiar.

Las reglas fijas son: tope diario por canal, 25 min mínimo entre publicaciones, nunca el mismo
creador dos veces seguidas y nunca el mismo momento dos veces (SQLite).

## Instalación (VPS Ubuntu, 2 vCPU / 8 GB)

```bash
git clone https://github.com/alvaradosebastian47-droid/sixstar-clipbot /opt/clipbot
cd /opt/clipbot && bash deploy/install.sh
nano config.yaml                                   # claves
.venv/bin/python -m clipbot.main --once --dry-run  # prueba sin publicar
systemctl enable --now clipbot                     # arranca
journalctl -u clipbot -f                           # logs
```

## Claves que hacen falta (config.yaml)

| Clave | De dónde sale |
|---|---|
| `anthropic_api_key` | console.anthropic.com → API Keys (cargar ~$10) |
| `youtube.es` / `youtube.en` | `scripts/youtube_auth.py` (una vez por canal) |
| `uploadpost_api_key` | app.upload-post.com (plan Basic), perfiles `sixstar-es` y `sixstar-en` |
| `telegram_bot_token` / `telegram_chat_id` | @BotFather → nuevo bot; chat_id con @userinfobot |

## Ajustes rápidos

En `config.yaml`:
- `interval_minutes`: frecuencia del radar.
- `radar.min_velocity`: qué tan viral tiene que ser un clip.
- `judge.min_score`: qué tan estricto es el filtro.
- `accounts.*.tiktok`: activa la publicación automática en TikTok.
- `blocklist_creators`: creadores que no se usan (takedowns).

## Segunda instancia: TOGI (clips reales de TOGI)

Corre en el mismo VPS y la misma carpeta, con config, base de datos y servicio propios
(`config.togi.yaml`, `togi.db`, `work-togi/`, `clipbot-togi.service`). Código en `clipbot/togi/`.

- **Fuentes**: picos del heatmap ("momentos más repetidos", `yt-dlp -j`) de TOGI (@ShaneStoffer) y TOGIEXTRAS,
  primero videos nuevos y luego el catálogo por vistas; Kick `togi` (clips del día y picos de chat).
- **Formato edit** (`clipbot/togi/edit.py`, por defecto): TOGI hablando + música de fondo + caption de gancho arriba;
  en el drop de la canción, flash y cortes de 1-2 beats de otros picos del mismo video + tarjeta TOGIVERSE.
  Canciones en `/opt/clipbot/music_togi/` (BPM y drop automáticos). Sin canciones, sale el clip simple.
- **Formato simple**: 9:16 que sigue la cara (cámara quieta dentro de una zona central, paneo suave, corte directo en
  cambios de toma), subtítulos grandes palabra por palabra, marca TOGIVERSE discreta.
- **Juez**: momento que se entienda solo, gancho al inicio (puede recortar hasta 6 s), cero promoción de casino,
  nada de podcasts de terceros.
- **Rutas**: casino (y todo lo de Kick) solo a YouTube; TikTok/IG solo `social_categories`.
- **Ritmo**: cola de publicación; YouTube 4/día, TikTok 2/día con 3 h entre posts, IG 3/día.

```bash
cd /opt/clipbot && git pull && bash deploy/install_togi.sh
nano config.togi.yaml
CLIPBOT_CONFIG=config.togi.yaml CLIPBOT_DB=togi.db .venv/bin/python -m clipbot.togi.main --once --dry-run
systemctl enable --now clipbot-togi && journalctl -u clipbot-togi -f
```
