FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HOME=/tmp

WORKDIR /app

# Install free open-source PDF/Office/OCR/Browser engines for Linux cloud execution
RUN apt-get update && apt-get install -y --no-install-recommends \
    chromium \
    libreoffice-writer \
    libreoffice-calc \
    libreoffice-impress \
    ghostscript \
    tesseract-ocr \
    tesseract-ocr-eng \
    fonts-liberation \
    fonts-dejavu-core \
    fonts-crosextra-carlito \
    fonts-crosextra-caladea \
    libgl1 \
    libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

COPY backend/requirements.txt ./backend/requirements.txt
RUN pip install --upgrade pip \
    && pip install -r backend/requirements.txt opencv-python-headless numpy

COPY backend ./backend
COPY frontend ./frontend

# Create runtime data dir inside container
RUN mkdir -p /app/data/jobs /app/data/shares /app/data/sign_requests

ENV PORT=8080
EXPOSE 8080

CMD ["sh", "-c", "uvicorn backend.app.main:app --host 0.0.0.0 --port ${PORT:-8080} --proxy-headers --forwarded-allow-ips='*'"]
