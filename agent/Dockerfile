FROM python:3.11-slim

WORKDIR /app

RUN apt-get update && apt-get install -y \
    gcc \
    libpq-dev \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Install Python dependencies
COPY agent/requirements.txt requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

# Copy agent package
COPY agent/ ./agent/

# Copy ml_pipeline package (needed for training imports in seed scripts)
COPY ml_pipeline/ ./ml_pipeline/

# Copy scripts
COPY scripts/ ./scripts/

# Copy env example (not secrets)
COPY .env.example .env.example

# Create post-mortems directory (will be overridden by volume mount if configured)
RUN mkdir -p /app/post_mortems

CMD ["python", "-m", "agent.brain"]
