-- Enable pgvector extension
CREATE EXTENSION IF NOT EXISTS vector;

-- User Login Table
CREATE TABLE IF NOT EXISTS users (
    id SERIAL PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Agents belong to Users (one agent per user)
CREATE TABLE IF NOT EXISTS agents (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL UNIQUE REFERENCES users(id) ON DELETE CASCADE,
    agent_name TEXT NOT NULL,
    config JSONB DEFAULT '{}',
    state TEXT DEFAULT 'stopped',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Vector / RAG Storage (for future use)
CREATE TABLE IF NOT EXISTS documents (
    id SERIAL PRIMARY KEY,
    agent_id INTEGER REFERENCES agents(id) ON DELETE CASCADE,
    content TEXT NOT NULL,
    embedding VECTOR(384),
    source TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Adapters belong to Agents
CREATE TABLE IF NOT EXISTS adapters (
    id SERIAL PRIMARY KEY,
    agent_id INTEGER NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
    platform TEXT NOT NULL,
    adapter_name TEXT NOT NULL,
    credentials JSONB NOT NULL,
    state TEXT DEFAULT 'stopped',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Incoming Messages (Adapters write, Agents read)
CREATE TABLE IF NOT EXISTS incoming_messages (
    id SERIAL PRIMARY KEY,
    adapter_id INTEGER NOT NULL REFERENCES adapters(id) ON DELETE CASCADE,
    agent_id INTEGER NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
    platform_message_id TEXT,
    sender TEXT NOT NULL,
    content TEXT NOT NULL,
    room_id TEXT,
    metadata JSONB,
    processed BOOLEAN DEFAULT FALSE,
    should_respond BOOLEAN,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(adapter_id, platform_message_id)
);

-- Outgoing Messages (Agents write, Adapters read)
CREATE TABLE IF NOT EXISTS outgoing_messages (
    id SERIAL PRIMARY KEY,
    adapter_id INTEGER NOT NULL REFERENCES adapters(id) ON DELETE CASCADE,
    agent_id INTEGER NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
    reply_to_message_id INTEGER REFERENCES incoming_messages(id),
    content TEXT NOT NULL,
    room_id TEXT,
    metadata JSONB,
    sent BOOLEAN DEFAULT FALSE,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Conversations (for frontend unified inbox)
CREATE TABLE IF NOT EXISTS conversations (
    id SERIAL PRIMARY KEY,
    agent_id INTEGER NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
    adapter_id INTEGER NOT NULL REFERENCES adapters(id) ON DELETE CASCADE,
    room_id TEXT NOT NULL,
    platform TEXT NOT NULL,
    room_name TEXT,
    last_message_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(agent_id, adapter_id, room_id)
);

-- Trigger: Update conversations.last_message_at when new incoming message
CREATE FUNCTION update_conversation_timestamp() RETURNS TRIGGER AS $$
BEGIN
    INSERT INTO conversations (agent_id, adapter_id, room_id, platform, last_message_at)
    VALUES (
        NEW.agent_id,
        NEW.adapter_id,
        COALESCE(NEW.room_id, 'default'),
        (SELECT platform FROM adapters WHERE id = NEW.adapter_id),
        NEW.created_at
    )
    ON CONFLICT (agent_id, adapter_id, room_id)
    DO UPDATE SET last_message_at = NEW.created_at;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER incoming_message_conversation_update
AFTER INSERT ON incoming_messages
FOR EACH ROW EXECUTE FUNCTION update_conversation_timestamp();

