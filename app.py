"""
SAÔ STEMS — servidor
1. /api/sources: baixa o áudio do YouTube (yt-dlp), desenha a forma de onda
   e identifica tom e BPM da música inteira.
2. /api/jobs: recorta o trecho escolhido (com precisão de amostra), separa as
   stems com Demucs, mede tom e BPM do trecho e gera WAV + MP3.

Rodar:          uvicorn app:app --host 127.0.0.1 --port 8000
Modo de teste:  SAO_FAKE=1 uvicorn app:app   (não usa YouTube nem Demucs)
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

import numpy as np
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import analise

ROOT = Path(__file__).parent
WORK = Path(os.environ.get("SAO_WORKDIR", "/tmp/sao-stems"))
MAX_MINUTES = float(os.environ.get("SAO_MAX_MINUTES", "10"))          # trecho a separar
MAX_SOURCE_MINUTES = float(os.environ.get("SAO_MAX_SOURCE_MINUTES", "20"))  # vídeo inteiro
KEEP_MINUTES = float(os.environ.get("SAO_KEEP_MINUTES", "60"))
MAX_PARALLEL = int(os.environ.get("SAO_MAX_PARALLEL", "1"))
COOKIES = os.environ.get("SAO_YT_COOKIES")
DEVICE = os.environ.get("SAO_DEVICE", "")
FAKE = os.environ.get("SAO_FAKE") == "1"
FAKE_SRC = os.environ.get("SAO_FAKE_SRC")  # wav para o modo de teste (opcional)
PEAKS = 1600

WORK.mkdir(parents=True, exist_ok=True)

ALL = ["vocals", "drums", "bass", "guitar", "piano", "other"]
YT_RE = re.compile(r"^(https?://)?(www\.|m\.|music\.)?(youtube\.com|youtu\.be)/", re.I)

sources: dict[str, dict] = {}
jobs: dict[str, dict] = {}
lock = threading.Lock()
slots = threading.Semaphore(MAX_PARALLEL)

app = FastAPI(title="SAÔ STEMS")
CORS = os.environ.get("SAO_CORS", "*")
app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in CORS.split(",")],
                   allow_methods=["GET", "POST"], allow_headers=["*"],
                   expose_headers=["Content-Disposition"])


# ------------------------------------------------------------------ util
def upd(table: dict, key: str, **kw):
    with lock:
        table[key].update(kw)


def run(cmd: list[str], on_line=None):
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, bufsize=1, encoding="utf-8", errors="replace")
    tail, buf = [], ""
    while True:
        ch = p.stdout.read(1)
        if not ch:
            break
        if ch in "\r\n":
            if buf:
                if on_line:
                    on_line(buf)
                tail = (tail + [buf])[-15:]
            buf = ""
        else:
            buf += ch
    p.wait()
    if p.returncode != 0:
        raise RuntimeError("\n".join(tail[-6:]) or f"falhou: {cmd[0]}")


def ff(*args):
    run(["ffmpeg", "-y", "-loglevel", "error", *map(str, args)])


def ytdlp_base():
    cmd = [sys.executable, "-m", "yt_dlp", "--no-playlist", "--no-warnings"]
    if COOKIES:
        cmd += ["--cookies", COOKIES]
    return cmd


def fetch_info(url: str) -> dict:
    out = subprocess.run(
        ytdlp_base() + ["--print", "%(title)s\t%(duration)s\t%(uploader)s\t%(id)s",
                        "--skip-download", url],
        capture_output=True, text=True, timeout=90, encoding="utf-8", errors="replace")
    if out.returncode != 0:
        msg = (out.stderr or "").strip().splitlines()
        raise RuntimeError(msg[-1] if msg else "não consegui ler esse link")
    title, dur, who, vid = (out.stdout.strip().split("\t") + ["", "", "", ""])[:4]
    try:
        dur = float(dur)
    except ValueError:
        dur = 0.0
    return {"title": title, "duration": dur, "uploader": who, "id": vid}


def duration_of(f: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "csv=p=0", str(f)], capture_output=True, text=True)
    try:
        return float(out.stdout.strip())
    except ValueError:
        return 0.0


def peaks_of(f: Path, n: int = PEAKS) -> list[float]:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(f), "-ac", "1", "-ar", "4000",
                          "-f", "s16le", "-"], capture_output=True).stdout
    a = np.abs(np.frombuffer(raw, dtype=np.int16).astype(np.float32)) / 32768
    if not len(a):
        return []
    edges = np.linspace(0, len(a), n + 1).astype(int)
    p = np.array([a[edges[i]:max(edges[i + 1], edges[i] + 1)].max() for i in range(n)])
    p = p / (p.max() or 1)
    return [round(float(x), 3) for x in p]


def mix(files: list[Path], dst: Path):
    if len(files) == 1:
        shutil.copy(files[0], dst)
        return
    args = []
    for f in files:
        args += ["-i", f]
    ff(*args, "-filter_complex", f"amix=inputs={len(files)}:normalize=0", dst)


def plan(want: list[str]):
    six = "guitar" in want or "piano" in want
    model = "htdemucs_6s" if six else "htdemucs"
    srcs = ALL if six else ["vocals", "drums", "bass", "other"]
    if len(want) == 1 and not six:
        return model, want[0], srcs
    return model, None, srcs


def safe_name(s: str) -> str:
    s = re.sub(r"[^\w\s.-]", "", s or "", flags=re.U).strip()
    return re.sub(r"\s+", " ", s)[:80] or "sao-stems"


def stamp(t: float) -> str:
    return f"{int(t // 60)}.{int(t % 60):02d}"


# ------------------------------------------------------------------ etapa 1
def source_worker(sid: str, url: str):
    d = WORK / "src" / sid
    d.mkdir(parents=True, exist_ok=True)
    S = lambda **kw: upd(sources, sid, **kw)  # noqa: E731
    try:
        S(status="running", stage="lendo link", progress=3)
        if FAKE:
            info = {"title": "Faixa de teste", "duration": 0, "uploader": "SAÔ", "id": "fake"}
        else:
            info = fetch_info(url)
        if info["duration"] and info["duration"] > MAX_SOURCE_MINUTES * 60:
            raise RuntimeError(f"vídeo passa de {MAX_SOURCE_MINUTES:g} minutos")
        S(info=info, stage="baixando áudio", progress=8)

        src = d / "source.wav"
        if FAKE:
            if FAKE_SRC:
                ff("-i", FAKE_SRC, "-ac", "2", "-ar", "44100", src)
            else:
                ff("-f", "lavfi", "-i", "sine=frequency=220:duration=30", "-ac", "2", "-ar", "44100", src)
        else:
            def dl(line):
                m = re.search(r"\[download\]\s+([\d.]+)%", line)
                if m:
                    S(progress=8 + float(m.group(1)) * 0.5)
            run(ytdlp_base() + ["-f", "bestaudio/best", "--newline",
                                "-o", str(d / "orig.%(ext)s"), url], dl)
            orig = next(iter(d.glob("orig.*")), None)
            if not orig:
                raise RuntimeError("download não gerou áudio")
            ff("-i", orig, "-vn", "-ac", "2", "-ar", "44100", src)
            orig.unlink(missing_ok=True)
        dur = duration_of(src)
        info["duration"] = dur
        S(info=info, stage="desenhando a onda", progress=62)
        ff("-i", src, "-ac", "2", "-b:a", "160k", d / "preview.mp3")
        S(peaks=peaks_of(src), stage="medindo tom e BPM", progress=72)

        # BPM: música inteira (mono 22 kHz). Tom: até 5 min do meio da música.
        mono = d / "mono.wav"
        ff("-i", src, "-ac", "1", "-ar", "22050", mono)
        win = d / "key.wav"
        if dur > 300:
            ff("-ss", (dur - 300) / 2, "-t", 300, "-i", mono, win)
        else:
            shutil.copy(mono, win)
        an = analise.analyze(mono, win)
        mono.unlink(missing_ok=True)
        win.unlink(missing_ok=True)
        S(status="done", stage="pronto", progress=100, analysis=an)
    except Exception as e:  # noqa: BLE001
        S(status="error", stage="erro", error=str(e)[:400])


# ------------------------------------------------------------------ etapa 2
def job_worker(jid: str, sid: str, want: list[str], start: float, end: float):
    d = WORK / "jobs" / jid
    d.mkdir(parents=True, exist_ok=True)
    J = lambda **kw: upd(jobs, jid, **kw)  # noqa: E731
    model, two, srcs = plan(want)
    try:
        J(status="queued", stage="na fila")
        with slots:
            J(status="running", stage="recortando trecho", progress=3)
            clip = d / "clip.wav"
            # -ss/-to depois do -i: corte exato, na amostra
            ff("-i", WORK / "src" / sid / "source.wav", "-ss", f"{start:.3f}", "-to", f"{end:.3f}",
               "-c:a", "pcm_s16le", clip)

            J(stage="separando stems", progress=8)
            out = d / "sep"
            if FAKE:
                out.mkdir(exist_ok=True)
                for i, n in enumerate(srcs):
                    time.sleep(0.4)
                    J(progress=8 + (i + 1) / len(srcs) * 72)
                    shutil.copy(clip, out / f"{n}.wav")
                if two:
                    shutil.copy(clip, out / f"no_{two}.wav")
                stem_dir = out
            else:
                cmd = [sys.executable, "-m", "demucs", "-n", model, "-o", str(out),
                       "--filename", "{stem}.{ext}"]
                if two:
                    cmd += ["--two-stems", two]
                if DEVICE:
                    cmd += ["-d", DEVICE]
                cmd.append(str(clip))

                def sep(line):
                    m = re.search(r"(\d+)%\|", line)
                    if m:
                        J(progress=8 + int(m.group(1)) * 0.72)
                run(cmd, sep)
                stem_dir = out / model

            # tom e BPM do trecho: BPM na bateria, tom nas stems harmônicas
            J(stage="medindo tom e BPM do trecho", progress=82)
            have = lambda n: (stem_dir / f"{n}.wav").exists()  # noqa: E731
            bpm_src = stem_dir / "drums.wav" if have("drums") else clip
            harm = [stem_dir / f"{n}.wav" for n in ("bass", "guitar", "piano", "other") if have(n)]
            if not harm and two == "vocals":
                harm = [stem_dir / "no_vocals.wav"]
            key_src = d / "harm.wav"
            if harm:
                mix(harm, key_src)
            else:
                key_src = clip
            an = analise.analyze(bpm_src, key_src)
            an["tempo"].pop("beats", None)

            J(stage="montando stems", progress=88)
            rest = [stem_dir / f"no_{two}.wav"] if two else \
                [stem_dir / f"{n}.wav" for n in srcs if n not in want]
            names = list(want)
            if rest:
                mix(rest, stem_dir / "rest.wav")
                names.append("rest")

            J(stage="gerando mp3", progress=92)
            final = d / "stems"
            final.mkdir(exist_ok=True)
            done = []
            for n in names:
                w = stem_dir / f"{n}.wav"
                if not w.exists():
                    continue
                shutil.move(str(w), final / f"{n}.wav")
                ff("-i", final / f"{n}.wav", "-codec:a", "libmp3lame", "-b:a", "320k", final / f"{n}.mp3")
                done.append(n)
            if not done:
                raise RuntimeError("a separação não gerou arquivos")
            shutil.rmtree(out, ignore_errors=True)
            if key_src != clip:
                key_src.unlink(missing_ok=True)
            J(status="done", stage="pronto", progress=100, stems=done, analysis=an)
    except Exception as e:  # noqa: BLE001
        J(status="error", stage="erro", error=str(e)[:400])


def janitor():
    while True:
        time.sleep(300)
        limit = time.time() - KEEP_MINUTES * 60
        for table, sub in ((sources, "src"), (jobs, "jobs")):
            with lock:
                old = [k for k, v in table.items() if v["created"] < limit]
                for k in old:
                    table.pop(k, None)
            for k in old:
                shutil.rmtree(WORK / sub / k, ignore_errors=True)


threading.Thread(target=janitor, daemon=True).start()


# ------------------------------------------------------------------ API
class SourceIn(BaseModel):
    url: str


class JobIn(BaseModel):
    source: str
    stems: list[str] = ["vocals", "drums", "bass", "other"]
    start: float = 0
    end: float | None = None


@app.post("/api/sources")
def create_source(body: SourceIn):
    url = body.url.strip()
    if not YT_RE.match(url) and not FAKE:
        raise HTTPException(400, "cole um link do YouTube")
    sid = uuid.uuid4().hex[:12]
    with lock:
        sources[sid] = {"id": sid, "url": url, "status": "queued", "stage": "na fila",
                        "progress": 0, "info": None, "peaks": None, "analysis": None,
                        "error": None, "created": time.time()}
    threading.Thread(target=source_worker, args=(sid, url), daemon=True).start()
    return sources[sid]


@app.get("/api/sources/{sid}")
def get_source(sid: str):
    s = sources.get(sid)
    if not s:
        raise HTTPException(404, "áudio não encontrado (pode ter expirado)")
    return s


@app.get("/api/sources/{sid}/audio")
def get_source_audio(sid: str):
    s = sources.get(sid)
    f = WORK / "src" / sid / "preview.mp3"
    if not s or not f.exists():
        raise HTTPException(404)
    return FileResponse(f, media_type="audio/mpeg")


@app.post("/api/jobs")
def create_job(body: JobIn):
    s = sources.get(body.source)
    if not s or s["status"] != "done":
        raise HTTPException(400, "carregue o áudio primeiro")
    want = [n for n in ALL if n in body.stems]
    if not want or len(want) != len(set(body.stems)):
        raise HTTPException(400, "escolha pelo menos uma stem válida")
    dur = s["info"]["duration"]
    start = max(0.0, float(body.start))
    end = min(dur, float(body.end if body.end is not None else dur))
    if end - start < 1:
        raise HTTPException(400, "o trecho precisa ter pelo menos 1 segundo")
    if end - start > MAX_MINUTES * 60 + 0.01:
        raise HTTPException(400, f"o trecho pode ter no máximo {MAX_MINUTES:g} minutos")
    jid = uuid.uuid4().hex[:12]
    with lock:
        jobs[jid] = {"id": jid, "source": body.source, "want": want, "start": start, "end": end,
                     "info": s["info"], "status": "queued", "stage": "na fila", "progress": 0,
                     "stems": [], "analysis": None, "error": None, "created": time.time()}
    threading.Thread(target=job_worker, args=(jid, body.source, want, start, end),
                     daemon=True).start()
    return jobs[jid]


@app.get("/api/jobs/{jid}")
def get_job(jid: str):
    j = jobs.get(jid)
    if not j:
        raise HTTPException(404, "trabalho não encontrado (pode ter expirado)")
    return j


def _base(j: dict) -> str:
    t = safe_name(j["info"].get("title"))
    whole = j["start"] < 0.01 and abs(j["end"] - j["info"]["duration"]) < 0.01
    return t if whole else f"{t} ({stamp(j['start'])}-{stamp(j['end'])})"


@app.get("/api/jobs/{jid}/stems/{name}.{fmt}")
def get_stem(jid: str, name: str, fmt: str, dl: int = 0):
    j = jobs.get(jid)
    if not j or name not in j["stems"] or fmt not in ("wav", "mp3"):
        raise HTTPException(404)
    f = WORK / "jobs" / jid / "stems" / f"{name}.{fmt}"
    return FileResponse(f, media_type="audio/mpeg" if fmt == "mp3" else "audio/wav",
                        filename=f"{_base(j)} - {name}.{fmt}" if dl else None)


@app.get("/api/jobs/{jid}/zip/{fmt}")
def get_zip(jid: str, fmt: str):
    j = jobs.get(jid)
    if not j or j["status"] != "done" or fmt not in ("wav", "mp3"):
        raise HTTPException(404)
    z = WORK / "jobs" / jid / f"stems-{fmt}.zip"
    if not z.exists():
        with zipfile.ZipFile(z, "w", zipfile.ZIP_STORED) as zf:
            for n in j["stems"]:
                zf.write(WORK / "jobs" / jid / "stems" / f"{n}.{fmt}", f"{_base(j)} - {n}.{fmt}")
    return FileResponse(z, media_type="application/zip", filename=f"{_base(j)} - stems ({fmt}).zip")


@app.get("/api/health")
def health():
    return {"ok": True, "fake": FAKE, "max_minutes": MAX_MINUTES,
            "max_source_minutes": MAX_SOURCE_MINUTES, "engine": "essentia" if analise.HAS_ESSENTIA else "librosa"}


app.mount("/", StaticFiles(directory=ROOT / "docs", html=True), name="static")
