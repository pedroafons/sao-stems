#!/usr/bin/env bash
# SAÔ STEMS - liga o servidor e o túnel do Cloudflare (Mac/Linux)
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
  echo "Criando ambiente Python e instalando dependências (só na primeira vez)..."
  python3.12 -m venv .venv 2>/dev/null || python3.11 -m venv .venv
  .venv/bin/pip install --upgrade pip
  .venv/bin/pip install -r requirements.txt
fi
.venv/bin/pip install -q -U yt-dlp
.venv/bin/python -m uvicorn app:app --host 127.0.0.1 --port 8000 &
SRV=$!
trap "kill $SRV" EXIT
sleep 4
echo
echo "Procure abaixo a linha com https://....trycloudflare.com"
echo "Cole esse endereço no site, em \"servidor\", no rodapé."
echo
cloudflared tunnel --url http://127.0.0.1:8000
