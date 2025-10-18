# backend/Dockerfile
FROM python:3.14.0-slim-bookworm

# Install dependencies
RUN pip install --no-cache-dir psycopg[binary] requests

WORKDIR /app
COPY backend_demo.py .

CMD ["python", "backend_demo.py"]