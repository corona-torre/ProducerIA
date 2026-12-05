FROM python:3.12-slim

WORKDIR /app
RUN pip install --no-cache-dir google-genai numpy soundfile fastapi uvicorn pyyaml
COPY *.py ./

EXPOSE 8768
CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8768"]
