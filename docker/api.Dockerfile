# HTTP and WebSocket API.
# Build from the top folder: docker build -f docker/api.Dockerfile -t auction-api .
FROM python:3.12-slim AS build
WORKDIR /src
RUN python -m venv /venv
# The dependencies change less often than the code, so they get a layer of their own.
COPY pyproject.toml docker/dependencies.py ./
RUN python dependencies.py > requirements.txt && /venv/bin/pip install --no-cache-dir -r requirements.txt

FROM python:3.12-slim
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app
WORKDIR /srv
COPY --from=build /venv /venv
COPY app ./app
COPY alembic.ini ./
COPY migrations ./migrations
ENV PATH=/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 METRICS_PORT=9100
USER 10001
EXPOSE 8000 9100
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--ws-per-message-deflate", "false", "--timeout-keep-alive", "75", "--timeout-graceful-shutdown", "20"]
