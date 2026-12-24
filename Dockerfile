# The web app as one small service. Games and leagues live in /data, which
# should be a volume; the player database is baked into the image. Real games are
# optional and go on the volume too: see docs/deploy-railway.md.

FROM python:3.13-slim AS players
WORKDIR /build
COPY scripts/build_lahman_db.py .
# Pinned, so every build gets the same players (seasons 1871-2022).
RUN python build_lahman_db.py --output-path lahman.sqlite \
    --sqlite-url https://github.com/jknecht/baseball-archive-sqlite/releases/download/2022/lahman_1871-2022.sqlite

FROM python:3.13-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 LAHMAN_DB=/app/lahman.sqlite APP_DATA_DIR=/data \
    RETRO_DB=/data/retrosheet.sqlite
COPY requirements-web.lock .
RUN pip install --no-cache-dir -r requirements-web.lock
COPY --from=players /build/lahman.sqlite .
COPY src src
COPY scripts/build_retro_db.py scripts/
EXPOSE 8000
# One worker: the app keeps two requests from changing one game with a lock.
CMD ["sh", "-c", "exec uvicorn --factory src.web.app:create_app --host 0.0.0.0 --port ${PORT:-8000}"]
