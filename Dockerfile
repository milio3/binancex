FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Europe/Madrid

WORKDIR /app

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

COPY requirements.txt ./
RUN uv pip install --system --no-cache -r requirements.txt

COPY app ./app

RUN useradd --create-home --shell /bin/bash appuser \
    && mkdir -p /app/data/boveda_cruda/api_json /app/data/boveda_cruda/csv_mayor /app/data/exportaciones \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8050

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8050"]
