FROM python:3.14.0-slim-bookworm

# Install dependencies
RUN pip install --no-cache-dir psycopg[binary] requests fastapi uvicorn pyjwt bcrypt

WORKDIR /app
COPY *.py .

CMD ["python", "-u", "backend.py"]
