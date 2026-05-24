# KycAI business metrics exporter — Phase 9C
#
# Tiny image: python:slim + asyncpg + prometheus_client. No bot code is
# bundled so a DB schema shift that breaks the bot cannot take the exporter
# down in the same rebuild.
FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY exporter.py .

# :9201 is the Prometheus scrape port; bound only to the kus-internal docker
# network, never exposed on the host interface.
EXPOSE 9201

# Unbuffered so log lines appear in `docker logs` without stalls.
ENV PYTHONUNBUFFERED=1

CMD ["python", "-u", "exporter.py"]
