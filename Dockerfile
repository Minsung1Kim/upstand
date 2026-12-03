FROM python:3.12-slim

WORKDIR /app

# Install system dependencies
RUN apt-get update && apt-get install -y gcc && rm -rf /var/lib/apt/lists/*

# Copy and install Python dependencies
COPY server/requirements.txt .
RUN python -m pip install --upgrade pip && python -m pip install --no-cache-dir -r requirements.txt

# Copy application
COPY server/ .

# Set environment
ENV PYTHONUNBUFFERED=1

# Run the app
CMD ["sh", "-c", "exec gunicorn --workers 1 --threads 32 --bind 0.0.0.0:${PORT:-5000} app:app"]