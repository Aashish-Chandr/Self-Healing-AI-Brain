FROM python:3.11-slim

WORKDIR /app

RUN apt-get update && apt-get install -y curl && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir \
    fastapi==0.111.0 \
    uvicorn==0.29.0 \
    kafka-python==2.0.2 \
    requests==2.32.3 \
    python-dotenv==1.0.1

COPY prometheus_to_kafka.py .
COPY prediction_summary_producer.py .

EXPOSE 9095

CMD ["uvicorn", "prometheus_to_kafka:app", "--host", "0.0.0.0", "--port", "9095"]
