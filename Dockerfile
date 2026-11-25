FROM python:3.12-slim

ENV HF_HOME=/app/data/hf_cache

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY web ./web

RUN mkdir -p /app/data/hf_cache

EXPOSE 8444

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8444"]