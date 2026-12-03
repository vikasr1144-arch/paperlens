FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=7860 \
    EMBEDDING_BACKEND=fastembed \
    FASTEMBED_CACHE_DIR=/app/.cache/fastembed \
    FASTEMBED_THREADS=1

WORKDIR /app

# libgomp1 is required by onnxruntime (FastEmbed) and scikit-learn.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --upgrade pip \
    && pip install -r requirements.txt

# Bake the ONNX model into the image so the first request is fast.
RUN python -c "from fastembed import TextEmbedding; TextEmbedding(model_name='sentence-transformers/all-MiniLM-L6-v2', cache_dir='/app/.cache/fastembed', threads=1)"

COPY . .

RUN mkdir -p /app/instance

EXPOSE 7860

CMD ["sh", "-c", "gunicorn --bind 0.0.0.0:${PORT:-7860} --workers 1 --threads 4 --timeout 300 --access-logfile - app:app"]
