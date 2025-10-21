FROM python:3.14.0-slim-bookworm

# Install dependencies
RUN pip install --no-cache-dir psycopg[binary] zulip

WORKDIR /app
COPY . .

CMD ["python", "-u", "adapter_manager.py"]
