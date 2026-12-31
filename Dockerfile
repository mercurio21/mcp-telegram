# =============================================================================
# Base stage: official minimal Alpine Python runtime
# =============================================================================
FROM python:3.13-alpine AS base

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# =============================================================================
# Builder stage: build wheels / dependencies
# =============================================================================
FROM base AS builder

# cryptg has no musl wheel for this Python, so it is compiled here
RUN apk add --no-cache cargo gcc musl-dev

COPY requirements.txt ./
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir --prefix=/install -r requirements.txt

# =============================================================================
# Development / Test stage: includes dev tooling from pyproject.toml
# =============================================================================
FROM base AS development

# Copy installed production packages
COPY --from=builder /install /usr/local

# Copy dev dependencies and install test/lint tools
COPY pyproject.toml ./
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir black flake8 pytest pytest-asyncio pytest-cov

# Copy application source and tests
COPY main.py sanitize.py ./
COPY telegram_mcp ./telegram_mcp
COPY tests ./tests

CMD ["pytest", "--cov", "--cov-report=term-missing"]

# =============================================================================
# Production stage: slim runtime container with non-root appuser
# =============================================================================
FROM base AS production

# Copy only installed dependencies from builder
COPY --from=builder /install /usr/local

# Copy application source code
COPY main.py sanitize.py ./
COPY telegram_mcp ./telegram_mcp

# ffmpeg/ffprobe for view_video (frames and the sound track of videos)
RUN apk add --no-cache ffmpeg libgcc

# Fail the build if Telethon would fall back to pure-Python AES
RUN python -c "import cryptg"

# Create non-root user and setup directories
RUN adduser --disabled-password --gecos "" appuser && \
    mkdir -p /app/data/transcripts /app/data/sessions && \
    chown -R appuser:appuser /app

USER appuser

# Runtime environment variables (to be supplied at run/container start)
ENV TELEGRAM_API_ID="" \
    TELEGRAM_API_HASH="" \
    TELEGRAM_SESSION_NAME="telegram_mcp_session" \
    TELEGRAM_SESSION_STRING="" \
    TELEGRAM_SESSION_DIR="/app/data/sessions"

# QR-login sessions live here; mount a dedicated named volume (see docker-compose.yml).
VOLUME /app/data/sessions

CMD ["python", "main.py"]
