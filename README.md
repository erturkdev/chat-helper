# Chat Helper

A RAG-powered chatbot that reads channel history and answers questions using semantic search and LLM.

## Overview

Early-stage prototype that connects to Zulip (and other platforms in the future) and generates context-aware responses by retrieving relevant historical messages and passing them to a local LLM. Uses vector embeddings for semantic search across conversation history.

## Features

- Multi-platform adapters (Zulip, frontend)
- RAG with semantic search over conversation history
- Vector embeddings (sentence-transformers, pgvector)
- Concurrent async message processing

## Architecture

Five Docker services:
- **Backend**: FastAPI REST API for authentication, agent lifecycle, and message processing
- **Adapters**: Manages platform-specific connections and polls for new messages
- **Database**: PostgreSQL with pgvector for embeddings and vector search
- **LLM**: Local language model via llama.cpp (OpenAI-compatible)
- **Frontend**: Nginx static files + API proxy

## Installation

### Prerequisites

- Docker and Docker Compose
- LLM model file (specify in `.env` via `LLM_MODEL_URL`)

### Setup

1. Clone the repository:
```bash
git clone <repository>
cd chat-helper
```

2. Create `.env` file shown in example

3. Start the services:
```bash
docker-compose up
```

The system will be available at `https://localhost`

## How It Works

1. Message arrives via adapter or frontend
2. Embedded and stored in database
3. Agent filters by simple rule (e.g., contains "?")
4. RAG retrieves top 3 similar historical messages
5. LLM generates response with retrieved context
6. Response sent back to channel




## Next Steps / Roadmap

- **Event-based message processing**: Replace polling with event subscriptions 
- **Smarter message filtering**: Move beyond simple rules (contains "?")
- **Improved RAG**: Better context selection, tuning retrieval count, follow-up message handling
- **Production hardening**: Error handling, monitoring, retry logic, graceful shutdown
- **Multi-channel support**: Full support for additional platforms beyond Zulip
