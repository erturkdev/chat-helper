-- Enable pgvector extension
CREATE EXTENSION IF NOT EXISTS vector;

-- User Login Table
CREATE TABLE IF NOT EXISTS users (
    id SERIAL PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Vector / RAG Storage
CREATE TABLE IF NOT EXISTS documents (
    id SERIAL PRIMARY KEY,
    content TEXT NOT NULL,
    embedding VECTOR(384),
    source TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);