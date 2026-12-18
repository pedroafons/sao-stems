@echo off
REM SAÔ STEMS - liga o servidor e o túnel do Cloudflare (Windows)
cd /d "%~dp0"
if not exist .venv (
  echo Criando ambiente Python e instalando dependencias - so na primeira vez, demora um pouco...
  py -3.12 -m venv .venv || py -3.11 -m venv .venv
  .venv\Scripts\python -m pip install --upgrade pip
  .venv\Scripts\python -m pip install -r requirements.txt
)
.venv\Scripts\python -m pip install -q -U yt-dlp
start "SAO STEMS - servidor" .venv\Scripts\python -m uvicorn app:app --host 127.0.0.1 --port 8000
timeout /t 4 >nul
echo.
echo Procure abaixo a linha com https://....trycloudflare.com
echo Cole esse endereco no site, em "servidor", no rodape.
echo.
cloudflared tunnel --url http://127.0.0.1:8000
