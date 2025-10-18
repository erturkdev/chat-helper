import os
import psycopg
import requests
import hashlib
import time
time.sleep(10)

# -------------------------------
# Config from environment
# -------------------------------
LLM_HOST = os.getenv("LLM_HOST", "http://llm:8080")
DB_HOST = os.getenv("DB_HOST", "db")
DB_NAME = os.getenv("POSTGRES_DB", "chat_helper_db")
DB_USER = os.getenv("POSTGRES_USER", "chat_helper")
DB_PASS = os.getenv("POSTGRES_PASSWORD", "changeme")

# -------------------------------
# Connect to Postgres
# -------------------------------
try:
    conn = psycopg.connect(
        host=DB_HOST,
        dbname=DB_NAME,
        user=DB_USER,
        password=DB_PASS
    )
    print("[DB] Connected successfully")
except Exception as e:
    print("[DB] Connection failed:", e)
    raise

# -------------------------------
# Test query: create + fetch user
# -------------------------------
with conn.cursor() as cur:
    # Create a test user table if not exists (for demo safety)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id SERIAL PRIMARY KEY,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
    """)
    conn.commit()

    # Insert a test user
    username = "demo_user"
    password = "demo_pass"
    password_hash = hashlib.sha256(password.encode()).hexdigest()

    try:
        cur.execute(
            "INSERT INTO users (username, password_hash) VALUES (%s, %s) ON CONFLICT (username) DO NOTHING;",
            (username, password_hash)
        )
        conn.commit()
        print(f"[DB] User '{username}' inserted (or already exists)")
    except Exception as e:
        print("[DB] Failed to insert user:", e)

    # Retrieve the user
    cur.execute("SELECT id, username, password_hash, created_at FROM users WHERE username = %s;", (username,))
    user = cur.fetchone()
    print("[DB] Retrieved user:", user)

# -------------------------------
# LLM API test
# -------------------------------
try:
    response = requests.post(
        f"{LLM_HOST}/v1/completions",
        json={"prompt": "Hello, world!", "max_tokens": 16}
    )
    print("[LLM] Response:", response.json())
except Exception as e:
    print("[LLM] Connection failed:", e)