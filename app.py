"""
SAÔ STEMS — back-end
Baixa o áudio de um link do YouTube (yt-dlp), separa as stems com Demucs
e entrega cada stem em WAV ou MP3 (ffmpeg).

Rodar local:   uvicorn app:app --host 0.0.0.0 --port 8000
Modo de teste: SAO_FAKE=1 uvicorn app:app   (não baixa nem separa; gera tons)
"""
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

ROOT = Path(__file__).parent
WORK = Path(os.environ.get("SAO_WORKDIR", "/tmp/sao-stems"))
MAX_MINUTES = float(os.environ.get("SAO_MAX_MINUTES", "10"))
KEEP_MINUTES = float(os.environ.get("SAO_KEEP_MINUTES", "60"))
MAX_PARALLEL = int(os.environ.get("SAO_MAX_PARALLEL", "1"))
COOKIES = os.environ.get("SAO_YT_COOKIES")  # caminho p/ cookies.txt (opcional)
DEVICE = os.environ.get("SAO_DEVICE", "")  # "cuda" ou "cpu"; vazio = automático
FAKE = os.environ.get("SAO_FAKE") == "1"

WORK.mkdir(parents=True, exist_ok=True)

ALL = ["vocals", "drums", "bass", "guitar", "piano", "other"]


def plan(stems: list[str]):
    """Decide modelo e modo do Demucs para as stems pedidas.
    Retorna (modelo, two_stems, fontes que o demucs vai gerar)."""
    six = "guitar" in stems or "piano" in stems
    model = "htdemucs_6s" if six else "htdemucs"
    sources = ALL if six else ["vocals", "drums", "bass", "other"]
    # só 1 stem: modo two-stems é mais rápido e já entrega o "resto" pronto
    if len(stems) == 1 and not six:
        return model, stems[0], sources
    return model, None, sources

YT_RE = re.compile(r"^(https?://)?(www\.|m\.|music\.)?(youtube\.com|youtu\.be)/", re.I)

jobs: dict[str, dict] = {}
lock = threading.Lock()
slots = threading.Semaphore(MAX_PARALLEL)

app = FastAPI(title="SAÔ STEMS")
# libera o site hospedado em outro endereço (ex.: GitHub Pages) a usar este servidor
CORS = os.environ.get("SAO_CORS", "*")
app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in CORS.split(",")],
                   allow_methods=["GET", "POST"], allow_headers=["*"],
                   expose_headers=["Content-Disposition"])


class JobIn(BaseModel):
    url: str
    stems: list[str] = ["vocals", "drums", "bass", "other"]


def upd(jid: str, **kw):
    with lock:
        jobs[jid].update(kw)


def run(cmd: list[str], on_line=None):
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, bufsize=1)
    tail = []
    buf = ""
    while True:
        ch = p.stdout.read(1)
        if not ch:
            break
        if ch in "\r\n":
            if buf and on_line:
                on_line(buf)
            if buf:
                tail = (tail + [buf])[-15:]
            buf = ""
        else:
            buf += ch
    p.wait()
    if p.returncode != 0:
        raise RuntimeError("\n".join(tail[-6:]) or f"falhou: {cmd[0]}")


def ytdlp_base():
    cmd = [sys.executable, "-m", "yt_dlp", "--no-playlist", "--no-warnings"]
    if COOKIES:
        cmd += ["--cookies", COOKIES]
    return cmd


def fetch_info(url: str) -> dict:
    out = subprocess.run(
        ytdlp_base() + ["--print", "%(title)s\t%(duration)s\t%(uploader)s\t%(id)s",
                        "--skip-download", url],
        capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        msg = (out.stderr or "").strip().splitlines()
        raise RuntimeError(msg[-1] if msg else "não consegui ler esse link")
    title, dur, who, vid = (out.stdout.strip().split("\t") + ["", "", "", ""])[:4]
    try:
        dur = float(dur)
    except ValueError:
        dur = 0
    return {"title": title, "duration": dur, "uploader": who, "id": vid}


def to_mp3(src: Path, dst: Path):
    run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
         "-codec:a", "libmp3lame", "-b:a", "320k", str(dst)])


def mix(files: list[Path], dst: Path):
    if len(files) == 1:
        shutil.copy(files[0], dst)
        return
    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    for f in files:
        cmd += ["-i", str(f)]
    cmd += ["-filter_complex", f"amix=inputs={len(files)}:normalize=0", str(dst)]
    run(cmd)


def worker(jid: str, url: str, want: list[str]):
    d = WORK / jid
    d.mkdir(parents=True, exist_ok=True)
    model, two, sources = plan(want)
    try:
        upd(jid, status="queued", stage="na fila")
        with slots:
            # 1. info
            upd(jid, status="running", stage="lendo link", progress=2)
            if FAKE:
                info = {"title": "Faixa de teste", "duration": 12, "uploader": "SAÔ", "id": "fake"}
            else:
                info = fetch_info(url)
            if info["duration"] and info["duration"] > MAX_MINUTES * 60:
                raise RuntimeError(f"vídeo passa de {MAX_MINUTES:g} minutos")
            upd(jid, info=info)

            # 2. download
            upd(jid, stage="baixando áudio", progress=5)
            src = d / "source.wav"
            if FAKE:
                run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                     "sine=frequency=220:duration=12", "-ac", "2", "-ar", "44100", str(src)])
            else:
                def dl(line):
                    m = re.search(r"\[download\]\s+([\d.]+)%", line)
                    if m:
                        upd(jid, progress=5 + float(m.group(1)) * 0.15)
                run(ytdlp_base() + ["-f", "bestaudio/best", "-x", "--audio-format", "wav",
                                    "--newline", "-o", str(d / "source.%(ext)s"), url], dl)
            if not src.exists():
                cand = list(d.glob("source.*"))
                if not cand:
                    raise RuntimeError("download não gerou áudio")
                run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(cand[0]), str(src)])

            # 3. separação
            upd(jid, stage="separando stems", progress=20)
            out = d / "sep"
            if FAKE:
                out.mkdir(exist_ok=True)
                for i, n in enumerate(sources):
                    for k in range(5):
                        time.sleep(0.1)
                        upd(jid, progress=20 + (i * 5 + k + 1) / (len(sources) * 5) * 70)
                    run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                         f"sine=frequency={220 * (i + 1)}:duration=12", "-ac", "2",
                         "-ar", "44100", str(out / f"{n}.wav")])
                if two:  # simula a saída do modo two-stems
                    rest = [out / f"{n}.wav" for n in sources if n != two]
                    mix(rest, out / f"no_{two}.wav")
                stem_dir = out
            else:
                cmd = [sys.executable, "-m", "demucs", "-n", model, "-o", str(out),
                       "--filename", "{stem}.{ext}"]
                if two:
                    cmd += ["--two-stems", two]
                if DEVICE:
                    cmd += ["-d", DEVICE]
                cmd.append(str(src))
                # demucs mostra uma barra tqdm por passada; usamos a % dela
                def sep(line):
                    m = re.search(r"(\d+)%\|", line)
                    if m:
                        upd(jid, progress=20 + int(m.group(1)) * 0.7)
                run(cmd, sep)
                stem_dir = out / model

            # 4. stems pedidas + "resto" (mistura das que não foram pedidas)
            upd(jid, stage="montando stems", progress=91)
            if two:
                rest_src = [stem_dir / f"no_{two}.wav"]
            else:
                rest_src = [stem_dir / f"{n}.wav" for n in sources if n not in want]
            names = list(want)
            if rest_src:
                mix(rest_src, stem_dir / "rest.wav")
                names.append("rest")

            upd(jid, stage="gerando mp3", progress=94)
            final = d / "stems"
            final.mkdir(exist_ok=True)
            done = []
            for n in names:
                w = stem_dir / f"{n}.wav"
                if not w.exists():
                    continue
                shutil.move(str(w), final / f"{n}.wav")
                to_mp3(final / f"{n}.wav", final / f"{n}.mp3")
                done.append(n)
            if not done:
                raise RuntimeError("a separação não gerou arquivos")
            shutil.rmtree(out, ignore_errors=True)
            upd(jid, status="done", stage="pronto", progress=100, stems=done)
    except Exception as e:  # noqa: BLE001
        upd(jid, status="error", stage="erro", error=str(e)[:400])


def janitor():
    while True:
        time.sleep(300)
        limit = time.time() - KEEP_MINUTES * 60
        with lock:
            old = [k for k, v in jobs.items() if v["created"] < limit]
            for k in old:
                jobs.pop(k, None)
        for k in old:
            shutil.rmtree(WORK / k, ignore_errors=True)


threading.Thread(target=janitor, daemon=True).start()


def safe_name(s: str) -> str:
    s = re.sub(r"[^\w\s.-]", "", s, flags=re.U).strip()
    return re.sub(r"\s+", " ", s)[:80] or "sao-stems"


@app.post("/api/jobs")
def create_job(body: JobIn):
    url = body.url.strip()
    if not YT_RE.match(url) and not FAKE:
        raise HTTPException(400, "cole um link do YouTube")
    want = [n for n in ALL if n in body.stems]
    if not want or len(want) != len(set(body.stems)):
        raise HTTPException(400, "escolha pelo menos uma stem válida")
    jid = uuid.uuid4().hex[:12]
    with lock:
        jobs[jid] = {"id": jid, "url": url, "want": want, "status": "queued",
                     "stage": "na fila", "progress": 0, "stems": [], "info": None,
                     "error": None, "created": time.time()}
    threading.Thread(target=worker, args=(jid, url, want), daemon=True).start()
    return jobs[jid]


@app.get("/api/jobs/{jid}")
def get_job(jid: str):
    j = jobs.get(jid)
    if not j:
        raise HTTPException(404, "trabalho não encontrado (pode ter expirado)")
    return j


@app.get("/api/jobs/{jid}/stems/{name}.{fmt}")
def get_stem(jid: str, name: str, fmt: str, dl: int = 0):
    j = jobs.get(jid)
    if not j or name not in j["stems"] or fmt not in ("wav", "mp3"):
        raise HTTPException(404)
    f = WORK / jid / "stems" / f"{name}.{fmt}"
    title = safe_name((j.get("info") or {}).get("title", "faixa"))
    return FileResponse(f, media_type="audio/mpeg" if fmt == "mp3" else "audio/wav",
                        filename=f"{title} - {name}.{fmt}" if dl else None)


@app.get("/api/jobs/{jid}/zip/{fmt}")
def get_zip(jid: str, fmt: str):
    j = jobs.get(jid)
    if not j or j["status"] != "done" or fmt not in ("wav", "mp3"):
        raise HTTPException(404)
    title = safe_name((j.get("info") or {}).get("title", "faixa"))
    z = WORK / jid / f"stems-{fmt}.zip"
    if not z.exists():
        with zipfile.ZipFile(z, "w", zipfile.ZIP_STORED) as zf:
            for n in j["stems"]:
                zf.write(WORK / jid / "stems" / f"{n}.{fmt}", f"{title} - {n}.{fmt}")
    return FileResponse(z, media_type="application/zip",
                        filename=f"{title} - stems ({fmt}).zip")


@app.get("/api/health")
def health():
    return {"ok": True, "fake": FAKE, "max_minutes": MAX_MINUTES}


app.mount("/", StaticFiles(directory=ROOT / "docs", html=True), name="static")
