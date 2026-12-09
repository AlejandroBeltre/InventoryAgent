FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app/backend

# Dependencies first so this layer is cached until pyproject.toml changes.
COPY backend/pyproject.toml ./
RUN pip install --no-cache-dir ".[dev]"

# The engine is a pure Python package consumed by the backend.
COPY engine /app/engine
RUN pip install --no-cache-dir -e /app/engine

COPY backend/ ./

RUN useradd --create-home app && chown -R app /app
USER app

EXPOSE 8000
CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8000"]
