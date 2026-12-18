"""
SAÔ STEMS — análise de tom e BPM.

Usa Essentia quando está instalado (Linux/Mac/Docker; é o mais preciso) e
cai para librosa (funciona no Windows). Para ficar mais preciso, o servidor
mede o BPM na stem de bateria e o tom nas stems harmônicas (baixo, guitarra,
piano, outros) depois da separação.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

try:
    import essentia.standard as es  # type: ignore
    HAS_ESSENTIA = True
except Exception:  # noqa: BLE001
    HAS_ESSENTIA = False

NOTES = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]
MINOR_NAMES = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "G#", "A", "Bb", "B"]
PT = {"C": "Dó", "C#": "Dó#", "D": "Ré", "D#": "Ré#", "Eb": "Mi♭", "E": "Mi", "F": "Fá",
      "F#": "Fá#", "G": "Sol", "G#": "Sol#", "Ab": "Lá♭", "A": "Lá", "Bb": "Si♭", "B": "Si"}
ALIAS = {"Db": "C#", "D#": "Eb", "Gb": "F#", "G#": "Ab", "A#": "Bb"}
# Camelot (DJ): número por tônica
CAM_MAJ = {0: 8, 7: 9, 2: 10, 9: 11, 4: 12, 11: 1, 6: 2, 1: 3, 8: 4, 3: 5, 10: 6, 5: 7}
CAM_MIN = {9: 8, 4: 9, 11: 10, 6: 11, 1: 12, 8: 1, 3: 2, 10: 3, 5: 4, 0: 5, 7: 6, 2: 7}

# perfis de tonalidade (Krumhansl-Kessler e Temperley); usados juntos
KK_MAJ = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
KK_MIN = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])
TP_MAJ = np.array([5.0, 2.0, 3.5, 2.0, 4.5, 4.0, 2.0, 4.5, 2.0, 3.5, 1.5, 4.0])
TP_MIN = np.array([5.0, 2.0, 3.5, 4.5, 2.0, 4.0, 2.0, 4.5, 3.5, 2.0, 1.5, 4.0])


def key_info(tonic: int, minor: bool, confidence: float) -> dict:
    name = (MINOR_NAMES if minor else NOTES)[tonic]
    rel_t = (tonic + 3) % 12 if minor else (tonic + 9) % 12
    rel = (NOTES if minor else MINOR_NAMES)[rel_t]
    cam = f"{(CAM_MIN if minor else CAM_MAJ)[tonic]}{'A' if minor else 'B'}"
    return {
        "tonic": name, "scale": "minor" if minor else "major",
        "label": f"{PT[name]} {'menor' if minor else 'maior'}",
        "short": name + ("m" if minor else ""),
        "relative": f"{PT[rel]} {'maior' if minor else 'menor'}",
        "camelot": cam, "confidence": round(float(confidence), 2),
    }


def fold_bpm(bpm: float, lo: float = 70, hi: float = 180) -> float:
    while bpm < lo:
        bpm *= 2
    while bpm >= hi:
        bpm /= 2
    return bpm


def nice_bpm(bpm: float) -> float:
    r = round(bpm)
    return float(r) if abs(bpm - r) <= 0.25 else round(bpm, 1)


# ----------------------------------------------------------------- librosa
def _load(path: Path, sr: int = 22050):
    import librosa
    y, sr = librosa.load(str(path), sr=sr, mono=True)
    return y, sr


def bpm_librosa(path: Path) -> dict:
    import librosa
    y, sr = _load(path)
    hop = 256
    # só graves e médios (bumbo e caixa): o chimbal engana o andamento (dobra o BPM)
    env = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop, aggregate=np.median,
                                       fmax=3000, n_mels=64)
    # 1º palpite pelo tempograma; depois refina pelas batidas
    guess = float(np.atleast_1d(librosa.feature.tempo(onset_envelope=env, sr=sr, hop_length=hop,
                                                      start_bpm=120, max_tempo=240))[0])
    guess = fold_bpm(guess)
    _, beats = librosa.beat.beat_track(onset_envelope=env, sr=sr, hop_length=hop,
                                       start_bpm=guess, tightness=400, units="time")
    beats = np.asarray(beats, dtype=float)
    bpm = guess
    conf = 0.0
    if len(beats) >= 8:
        # regressão das batidas: período médio bem mais preciso que o tempograma
        idx = np.arange(len(beats))
        period, _ = np.polyfit(idx, beats, 1)
        resid = beats - (np.polyval([period, beats[0]], idx))
        jitter = float(np.std(np.diff(beats)))
        if period > 0:
            bpm = fold_bpm(60.0 / period)
        conf = float(np.clip(1 - jitter / (period * 0.15 + 1e-9), 0, 1)) if period > 0 else 0
        _ = resid
    return _tempo_out(bpm, conf, beats, env, sr, hop)


def _tempo_out(bpm, conf, beats, env=None, sr=22050, hop=256):
    alt = bpm / 2 if bpm >= 120 else bpm * 2
    return {"bpm": nice_bpm(bpm), "bpm_raw": round(bpm, 2), "alt": nice_bpm(alt),
            "confidence": round(conf, 2), "beats": [round(float(b), 3) for b in beats]}


def key_librosa(path: Path) -> dict:
    import librosa
    y, sr = _load(path)
    y_h = librosa.effects.harmonic(y, margin=3)
    tuning = librosa.estimate_tuning(y=y_h, sr=sr)
    chroma = librosa.feature.chroma_cqt(y=y_h, sr=sr, tuning=tuning, bins_per_octave=36,
                                        n_octaves=6, fmin=librosa.note_to_hz("C1"))
    # pesa os quadros pela energia, ignora silêncio
    w = chroma.sum(axis=0)
    prof = (chroma * w).sum(axis=1)
    if prof.sum() <= 0:
        return {**key_info(0, False, 0), "tuning_cents": 0}
    prof = prof / prof.sum()
    scores = []
    for t in range(12):
        p = np.roll(prof, -t)
        s_maj = np.corrcoef(p, KK_MAJ)[0, 1] + np.corrcoef(p, TP_MAJ)[0, 1]
        s_min = np.corrcoef(p, KK_MIN)[0, 1] + np.corrcoef(p, TP_MIN)[0, 1]
        scores += [(s_maj, t, False), (s_min, t, True)]
    scores.sort(reverse=True)
    best, second = scores[0], scores[1]
    conf = np.clip((best[0] - second[0]) / 0.3 + 0.3, 0, 1) * np.clip(best[0] / 1.6, 0, 1)
    return {**key_info(best[1], best[2], conf), "tuning_cents": round(float(tuning) * 100)}


# ----------------------------------------------------------------- essentia
def bpm_essentia(path: Path) -> dict:
    audio = es.MonoLoader(filename=str(path), sampleRate=44100)()
    # tira o chimbal (agudos) para não dobrar o andamento
    audio = es.LowPass(cutoffFrequency=3000, sampleRate=44100)(audio)
    bpm, beats, conf, _, _ = es.RhythmExtractor2013(method="multifeature")(audio)
    beats = np.asarray(beats, dtype=float)
    if len(beats) >= 8:
        period, _ = np.polyfit(np.arange(len(beats)), beats, 1)
        if period > 0:
            bpm = 60.0 / period
    bpm = fold_bpm(float(bpm))
    return _tempo_out(bpm, float(np.clip(conf / 3.5, 0, 1)), beats)


def key_essentia(path: Path) -> dict:
    audio = es.MonoLoader(filename=str(path), sampleRate=44100)()
    key, scale, strength = es.KeyExtractor(profileType="bgate")(audio)
    k = ALIAS.get(key, key)
    names = NOTES if scale == "major" else MINOR_NAMES
    alt = {"Eb": "D#", "D#": "Eb", "Ab": "G#", "G#": "Ab"}
    tonic = names.index(k) if k in names else names.index(alt.get(k, k))
    return {**key_info(tonic, scale == "minor", strength), "tuning_cents": 0}


# ----------------------------------------------------------------- API
def analyze(bpm_src: Path, key_src: Path | None = None) -> dict:
    """bpm_src: arquivo para medir o andamento (ideal: stem de bateria).
    key_src: arquivo para medir o tom (ideal: stems harmônicas). Padrão = bpm_src."""
    key_src = key_src or bpm_src
    out = {"engine": "essentia" if HAS_ESSENTIA else "librosa"}
    try:
        # nos testes o librosa (com bumbo/caixa) acertou mais o andamento que o essentia
        out["tempo"] = bpm_librosa(bpm_src)
    except Exception as e:  # noqa: BLE001
        out["tempo"] = {"error": str(e)[:200]}
    try:
        out["key"] = key_essentia(key_src) if HAS_ESSENTIA else key_librosa(key_src)
    except Exception as e:  # noqa: BLE001
        out["key"] = {"error": str(e)[:200]}
    return out


if __name__ == "__main__":
    import json
    import sys
    print(json.dumps({k: v for k, v in analyze(Path(sys.argv[1])).items()}, indent=1)[:1500])
