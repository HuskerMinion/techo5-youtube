# YouTube resolver for TECHO5 Echo Shows: yt-dlp + deno + ffmpeg + a small Python server.
ARG DENO_VERSION=2.5.6
FROM denoland/deno:bin-${DENO_VERSION} AS deno

FROM python:3.13-slim
# ffmpeg remuxes (no re-encode); DejaVu draws the tile titles and the loading card.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg ca-certificates fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/*
# deno: yt-dlp's JavaScript runtime for YouTube's player challenges.
COPY --from=deno /deno /usr/local/bin/deno
RUN deno --version

# A virtualenv the app user owns, so yt-dlp can update itself at runtime without root.
RUN useradd --create-home --uid 10001 app \
 && python -m venv /opt/venv \
 && /opt/venv/bin/pip install --no-cache-dir -U pip "yt-dlp[default]" pillow \
 && chown -R app:app /opt/venv \
 && mkdir -p /config /home/app/.cache && chown app:app /config /home/app/.cache
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

COPY resolver/ /app/
USER app
WORKDIR /app
EXPOSE 8099
HEALTHCHECK --interval=60s --timeout=10s --start-period=90s --retries=3 \
  CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/health' % os.environ.get('PORT','8099'), timeout=8)" || exit 1
CMD ["python", "/app/yt_resolver.py"]
