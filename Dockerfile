FROM python:3.11-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
WORKDIR /app
# torch CPU (troque o índice por cu121 se o servidor tiver GPU NVIDIA)
RUN pip install --no-cache-dir torch==2.5.1 torchaudio==2.5.1 --index-url https://download.pytorch.org/whl/cpu
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# essentia: detecção de tom mais precisa (só Linux/Mac; se não instalar, usa librosa)
RUN pip install --no-cache-dir essentia || true
# baixa os modelos na construção da imagem, para o 1º pedido não esperar
RUN python -c "from demucs.pretrained import get_model; get_model('htdemucs'); get_model('htdemucs_6s')"
COPY app.py analise.py ./
COPY docs ./docs
ENV SAO_MAX_MINUTES=10 SAO_KEEP_MINUTES=60 SAO_MAX_PARALLEL=1
EXPOSE 8000
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
