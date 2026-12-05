FROM python:3.12-slim

WORKDIR /app
# CUDA 12 runtime libraries for faster-whisper on the GPU (falls back to CPU without them)
RUN pip install --no-cache-dir faster-whisper fastapi uvicorn soundfile \
    nvidia-cublas-cu12 "nvidia-cudnn-cu12==9.*"
ENV LD_LIBRARY_PATH=/usr/local/lib/python3.12/site-packages/nvidia/cublas/lib:/usr/local/lib/python3.12/site-packages/nvidia/cudnn/lib
COPY server.py ./

EXPOSE 8767
CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8767"]
