FROM python:3.14-slim

WORKDIR /app

RUN pip install --no-cache-dir fastapi uvicorn[standard] httpx pydantic

COPY agent_server.py .

EXPOSE 5000

CMD ["uvicorn", "agent_server:app", "--host", "0.0.0.0", "--port", "5000"]
