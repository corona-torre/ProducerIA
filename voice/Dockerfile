FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends sox libsndfile1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
RUN pip install --no-cache-dir torch torchaudio --index-url https://download.pytorch.org/whl/cu128 \
    && pip install --no-cache-dir -U qwen-tts soundfile fastapi uvicorn
COPY server.py ./

EXPOSE 8766
CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8766"]
