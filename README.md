# SAÔ STEMS

Cole um link do YouTube, veja a forma de onda com **tom e BPM**, escolha o **trecho exato**,
marque as stems (voz, bateria, baixo, guitarra, piano, outros) e baixe cada uma em WAV ou MP3.

- Site: https://pedroafons.github.io/sao-stems/
- `docs/index.html`: o site (GitHub Pages)
- `app.py`: o servidor que baixa (yt-dlp), separa (Demucs v4) e converte (ffmpeg)
- `analise.py`: tom e BPM (librosa; usa Essentia para o tom quando instalado)

O site sozinho roda em **modo demonstração**. Para separar música de verdade, ligue o servidor
e cole o endereço dele no rodapé do site, em **servidor**.

## Jeito grátis: seu computador + túnel do Cloudflare

O servidor roda no seu PC e o Cloudflare cria um endereço `https://...trycloudflare.com` grátis,
sem conta e sem abrir porta no roteador. Usar a sua internet de casa também evita o bloqueio
que o YouTube faz em servidores de nuvem.

### Windows (uma vez só)

Abra o **PowerShell** e rode:

    winget install Python.Python.3.12
    winget install Gyan.FFmpeg
    winget install Cloudflare.cloudflared
    winget install Git.Git

Feche e abra o PowerShell de novo, e baixe o projeto:

    git clone https://github.com/pedroafons/sao-stems
    cd sao-stems

### Toda vez que for usar

Dê dois cliques em **iniciar.bat** (ou rode `.\iniciar.bat`). Na 1ª vez ele instala tudo (~2 GB, demora).

1. Espere aparecer uma linha com `https://alguma-coisa.trycloudflare.com`
2. Abra o site no celular ou no PC, toque em **servidor** no rodapé, cole o endereço e toque em **conectar**
3. Pronto: o status muda para "conectado"

Atalho: `https://pedroafons.github.io/sao-stems/?api=https://alguma-coisa.trycloudflare.com`

O endereço muda cada vez que você liga o túnel. O PC precisa ficar ligado enquanto você usa.

### Mac / Linux

    brew install python@3.12 ffmpeg cloudflared     # no Mac
    ./iniciar.sh

## Outras opções

- **Só no seu PC, sem túnel:** rode `iniciar.bat`, feche o túnel e abra http://localhost:8000
- **Servidor 24h grátis:** Oracle Cloud Always Free (VM ARM com até 24 GB de RAM; pede cartão no cadastro).
  Rode `docker build -t sao-stems . && docker run -p 8000:8000 sao-stems`. O YouTube costuma
  bloquear IPs de nuvem; aí use `SAO_YT_COOKIES` com um cookies.txt da sua conta.
- **Hugging Face Spaces:** desde jul/2026 Spaces com Docker exigem plano pago, e o YouTube bloqueia os IPs deles.

## Trecho, tom e BPM

- O corte é exato na amostra (ex.: 0:12.34 → 0:31.50 dá exatamente 19,16 s).
- Marque o trecho arrastando na onda, puxando as bordas, digitando o tempo (aceita centésimos)
  ou com **marcar início/fim aqui** enquanto ouve. **Ajustar à batida** encaixa nas batidas detectadas.
- Tom e BPM aparecem assim que a música carrega (BPM na música toda; tom em até 5 min do meio).
  Depois da separação, são medidos de novo só no trecho: o BPM na bateria isolada e o tom
  nos instrumentos sem voz e sem bateria, o que deixa mais preciso.
- O BPM mede bumbo e caixa (ignora o chimbal, que costuma enganar e dobrar o andamento) e
  refina pela regressão das batidas, então dá valores como 97,5. Também mostra a metade/o dobro.
- Tom: nome em português, cifra, Camelot (para DJ), relativo e quanto a música está desafinada em cents.
- Testado com faixas sintéticas de tom e BPM conhecidos (Am 120, F# 87, Ebm 140, F 128 desafinado
  −30 cents, Bb 97,5, C#m 174, Gm 124): acertou todos. Em música real a precisão é alta, mas
  não é 100%: músicas com modulação ou ao vivo (andamento variável) podem confundir.

## Desempenho

Só com processador, uma música de 4 min leva ~2–5 min. Com placa NVIDIA, segundos
(instale o torch com CUDA e use `SAO_DEVICE=cuda`). Na 1ª separação o Demucs baixa o modelo (~80 MB).

## Stems

Você marca as stems. O que não for marcado vira uma faixa "Restante" (ou "Instrumental", se marcar só Voz).
Modelo: `htdemucs`, ou `htdemucs_6s` se marcar guitarra ou piano. Com uma stem só, usa `--two-stems` (mais rápido).

## Configurações (variáveis de ambiente)

| variável | padrão | o que faz |
|---|---|---|
| SAO_MAX_MINUTES | 10 | duração máxima do trecho a separar |
| SAO_MAX_SOURCE_MINUTES | 20 | duração máxima do vídeo |
| SAO_KEEP_MINUTES | 60 | tempo que os arquivos ficam no servidor |
| SAO_MAX_PARALLEL | 1 | separações ao mesmo tempo |
| SAO_DEVICE | auto | `cuda` ou `cpu` |
| SAO_YT_COOKIES | — | caminho de um cookies.txt, se o YouTube bloquear |
| SAO_CORS | * | sites que podem usar o servidor (ex.: `https://pedroafons.github.io`) |

Testar o visual sem baixar nem separar nada: `SAO_FAKE=1 uvicorn app:app`

## Observação

Baixar do YouTube vai contra os termos do site. Use com músicas suas ou que você tem direito de usar.
