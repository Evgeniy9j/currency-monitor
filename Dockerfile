FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src

WORKDIR /app

COPY requirements.txt pyproject.toml ./
RUN pip install --no-cache-dir -r requirements.txt

COPY config.yaml ./
COPY migrations ./migrations
COPY src ./src

RUN mkdir -p /app/data /app/logs /app/output

ENTRYPOINT ["python", "-m", "currency_monitor"]
CMD ["--help"]
