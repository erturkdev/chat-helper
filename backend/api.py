import os
import asyncio
import json
import time
import jwt
import bcrypt
from datetime import datetime, timedelta
from fastapi import FastAPI, HTTPException, Header
from pydantic import BaseModel, Field
from typing import Optional

app = FastAPI(title="Chat Helper API", version="0.1.0")

# ============ Config ============
JWT_SECRET = os.getenv("JWT_SECRET")
if not JWT_SECRET:
    raise RuntimeError("JWT_SECRET environment variable is required")

JWT_ALGORITHM = "HS256"
JWT_EXPIRATION_HOURS = 24

# ============ Pydantic Models ============

class RegisterRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=50)
    password: str = Field(..., min_length=3, max_length=128)

class LoginRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=50)
    password: str = Field(..., min_length=3, max_length=128)

class AuthResponse(BaseModel):
    user_id: int
    username: str
    token: str

class AgentRequest(BaseModel):
    agent_name: str = Field(..., min_length=1, max_length=100)

class AgentResponse(BaseModel):
    id: int
    name: str
    state: str
    user_id: int

class AdapterRequest(BaseModel):
    platform: str = Field(..., max_length=50)
    credentials: dict

class AdapterResponse(BaseModel):
    id: int
    platform: str
    state: str

class MessageRequest(BaseModel):
    content: str = Field(..., min_length=1, max_length=5000)

class AskResponse(BaseModel):
    message_id: int
    status: str

# ============ Security Functions ============

def hash_password(password: str) -> str:
    """Hash password with bcrypt"""
    salt = bcrypt.gensalt(rounds=12)
    return bcrypt.hashpw(password.encode(), salt).decode()

def verify_password(password: str, hash_value: str) -> bool:
    """Verify password against bcrypt hash"""
    return bcrypt.checkpw(password.encode(), hash_value.encode())

def create_token(user_id: int) -> str:
    """Create JWT token with 24-hour expiration"""
    payload = {
        "user_id": user_id,
        "exp": datetime.utcnow() + timedelta(hours=JWT_EXPIRATION_HOURS),
        "iat": datetime.utcnow()
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)

def verify_token(token: str) -> Optional[int]:
    """Verify JWT token and extract user_id"""
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        return payload.get("user_id")
    except (jwt.InvalidTokenError, jwt.ExpiredSignatureError, Exception):
        return None

def get_user_id_from_auth_header(authorization: Optional[str] = Header(None)) -> int:
    """Extract user_id from Authorization header"""
    if not authorization:
        raise HTTPException(status_code=401, detail="Missing authorization header")

    try:
        token = authorization.split(" ")[1]
        user_id = verify_token(token)
        if not user_id:
            raise HTTPException(status_code=401, detail="Invalid or expired token")
        return user_id
    except IndexError:
        raise HTTPException(status_code=401, detail="Invalid authorization header")

# ============ Auth Endpoints ============

@app.post("/auth/register", response_model=AuthResponse)
async def register(request: RegisterRequest):
    """Register new user"""
    backend = app.backend

    try:
        with backend.conn.cursor() as cur:
            cur.execute("SELECT id FROM users WHERE username = %s", (request.username,))
            if cur.fetchone():
                raise HTTPException(status_code=400, detail="User already exists")

            password_hash = hash_password(request.password)
            cur.execute(
                "INSERT INTO users (username, password_hash) VALUES (%s, %s) RETURNING id",
                (request.username, password_hash)
            )
            result = cur.fetchone()
            if not result:
                raise HTTPException(status_code=500, detail="Failed to create user")
            user_id = result[0]
            backend.conn.commit()

        token = create_token(user_id)
        return AuthResponse(user_id=user_id, username=request.username, token=token)
    except HTTPException:
        raise
    except Exception as e:
        print(f"[Auth] Register error: {e}")
        backend.conn.rollback()
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/auth/login", response_model=AuthResponse)
async def login(request: LoginRequest):
    """Login user"""
    backend = app.backend

    try:
        with backend.conn.cursor() as cur:
            cur.execute("SELECT id, password_hash FROM users WHERE username = %s", (request.username,))
            row = cur.fetchone()

            if not row or len(row) < 2:
                raise HTTPException(status_code=401, detail="Invalid credentials")

            user_id, password_hash = row

            if not password_hash or not verify_password(request.password, password_hash):
                raise HTTPException(status_code=401, detail="Invalid credentials")

        token = create_token(user_id)
        return AuthResponse(user_id=user_id, username=request.username, token=token)
    except HTTPException:
        raise
    except Exception as e:
        print(f"[Auth] Login error: {e}")
        backend.conn.rollback()
        raise HTTPException(status_code=500, detail=str(e))

# ============ Agent Endpoints ============

@app.get("/agents", response_model=dict)
async def list_agents(authorization: Optional[str] = Header(None)):
    """List agents for authenticated user"""
    backend = app.backend
    user_id = get_user_id_from_auth_header(authorization)

    try:
        with backend.conn.cursor() as cur:
            cur.execute("SELECT id, agent_name, state FROM agents WHERE user_id = %s", (user_id,))
            agents = cur.fetchall()

        return {
            "agents": [
                {
                    "id": row[0],
                    "name": row[1],
                    "state": row[2],
                    "active": row[0] in backend.active_agents
                }
                for row in agents
            ]
        }
    except Exception as e:
        print(f"[Agent] List error: {e}")
        backend.conn.rollback()
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/agents", response_model=AgentResponse, status_code=201)
async def create_agent(request: AgentRequest, authorization: Optional[str] = Header(None)):
    """Create new agent (one per user)"""
    backend = app.backend
    user_id = get_user_id_from_auth_header(authorization)

    try:
        with backend.conn.cursor() as cur:
            cur.execute("SELECT id FROM agents WHERE user_id = %s", (user_id,))
            if cur.fetchone():
                raise HTTPException(status_code=400, detail="User already has an agent")

            agent_config = json.dumps({
                "personality": "helpful assistant",
                "respond_to_all": True
            })

            cur.execute(
                "INSERT INTO agents (user_id, agent_name, config, state) VALUES (%s, %s, %s, %s) RETURNING id",
                (user_id, request.agent_name, agent_config, "running")
            )

            result = cur.fetchone()
            if not result:
                raise HTTPException(status_code=500, detail="Failed to create agent")
            agent_id = result[0]

            # AUTO-CREATE FRONTEND ADAPTER FOR THIS AGENT
            cur.execute(
                "INSERT INTO adapters (agent_id, platform, adapter_name, credentials, state) VALUES (%s, %s, %s, %s, %s) RETURNING id",
                (agent_id, 'frontend', 'Frontend Chat', json.dumps({}), 'running')
            )
            result = cur.fetchone()
            if not result:
                raise HTTPException(status_code=500, detail="Failed to create frontend adapter")
            frontend_adapter_id = result[0]

            backend.conn.commit()

        return AgentResponse(id=agent_id, name=request.agent_name, state="running", user_id=user_id)
    except HTTPException:
        raise
    except Exception as e:
        print(f"[Agent] Create error: {e}")
        backend.conn.rollback()
        raise HTTPException(status_code=500, detail=str(e))

@app.delete("/agents/{agent_id}")
async def delete_agent(agent_id: int, authorization: Optional[str] = Header(None)):
    """Delete agent"""
    backend = app.backend
    user_id = get_user_id_from_auth_header(authorization)

    try:
        with backend.conn.cursor() as cur:
            cur.execute("SELECT user_id FROM agents WHERE id = %s", (agent_id,))
            row = cur.fetchone()
            if not row or row[0] != user_id:
                raise HTTPException(status_code=403, detail="Agent does not belong to this user")

            if agent_id in backend.active_agents:
                backend.active_agents[agent_id]['task'].cancel()
                del backend.active_agents[agent_id]

            cur.execute("DELETE FROM agents WHERE id = %s", (agent_id,))
            backend.conn.commit()

        return {"status": "deleted", "agent_id": agent_id}
    except HTTPException:
        raise
    except Exception as e:
        print(f"[Agent] Delete error: {e}")
        backend.conn.rollback()
        raise HTTPException(status_code=500, detail=str(e))

@app.put("/agents/{agent_id}/start")
async def start_agent(agent_id: int, authorization: Optional[str] = Header(None)):
    """Start agent"""
    backend = app.backend
    user_id = get_user_id_from_auth_header(authorization)

    try:
        with backend.conn.cursor() as cur:
            cur.execute("SELECT user_id FROM agents WHERE id = %s", (agent_id,))
            row = cur.fetchone()
            if not row or row[0] != user_id:
                raise HTTPException(status_code=403, detail="Agent does not belong to this user")

            cur.execute("UPDATE agents SET state = %s WHERE id = %s", ("running", agent_id))

            # Restart platform adapters (Zulip, etc) - not frontend
            cur.execute("""
                UPDATE adapters
                SET state = %s
                WHERE agent_id = %s AND platform != 'frontend'
            """, ("running", agent_id))

            backend.conn.commit()

        return {"status": "started", "agent_id": agent_id}
    except HTTPException:
        raise
    except Exception as e:
        print(f"[Agent] Start error: {e}")
        backend.conn.rollback()
        raise HTTPException(status_code=500, detail=str(e))

@app.put("/agents/{agent_id}/stop")
async def stop_agent(agent_id: int, authorization: Optional[str] = Header(None)):
    """Stop agent"""
    backend = app.backend
    user_id = get_user_id_from_auth_header(authorization)

    try:
        with backend.conn.cursor() as cur:
            cur.execute("SELECT user_id FROM agents WHERE id = %s", (agent_id,))
            row = cur.fetchone()
            if not row or row[0] != user_id:
                raise HTTPException(status_code=403, detail="Agent does not belong to this user")

            cur.execute("UPDATE agents SET state = %s WHERE id = %s", ("stopped", agent_id))

            # Stop platform adapters (Zulip, etc) - not frontend
            # Frontend always accepts messages even when agent is stopped
            cur.execute("""
                UPDATE adapters
                SET state = %s
                WHERE agent_id = %s AND platform != 'frontend'
            """, ("stopped", agent_id))

            # Mark unprocessed messages as processed (prevents reprocessing on restart)
            cur.execute("""
                UPDATE incoming_messages
                SET processed = TRUE, should_respond = FALSE
                WHERE agent_id = %s AND processed = FALSE
            """, (agent_id,))

            # Mark pending outgoing messages as sent (prevents console spam)
            cur.execute("""
                UPDATE outgoing_messages
                SET sent = TRUE
                WHERE agent_id = %s AND sent = FALSE
            """, (agent_id,))

            backend.conn.commit()

            # NOTE: Agent task continues running in background
            # It will process ONLY frontend messages (platform adapters are stopped)
            # Frontend adapter stays active and responsive

        return {"status": "stopped", "agent_id": agent_id}
    except HTTPException:
        raise
    except Exception as e:
        print(f"[Agent] Stop error: {e}")
        backend.conn.rollback()
        raise HTTPException(status_code=500, detail=str(e))

# ============ Adapter Endpoints ============

@app.post("/agents/{agent_id}/adapters", response_model=AdapterResponse, status_code=201)
async def add_adapter(agent_id: int, request: AdapterRequest, authorization: Optional[str] = Header(None)):
    """Add adapter to agent"""
    backend = app.backend
    user_id = get_user_id_from_auth_header(authorization)

    try:
        with backend.conn.cursor() as cur:
            cur.execute("SELECT user_id FROM agents WHERE id = %s", (agent_id,))
            row = cur.fetchone()
            if not row or row[0] != user_id:
                raise HTTPException(status_code=403, detail="Agent does not belong to this user")

            adapter_name = f"{request.platform}_adapter"
            credentials_json = json.dumps(request.credentials)

            cur.execute(
                "INSERT INTO adapters (agent_id, platform, adapter_name, credentials, state) VALUES (%s, %s, %s, %s, %s) RETURNING id",
                (agent_id, request.platform, adapter_name, credentials_json, "running")
            )

            result = cur.fetchone()
            if not result:
                raise HTTPException(status_code=500, detail="Failed to create adapter")
            adapter_id = result[0]
            backend.conn.commit()

        return AdapterResponse(id=adapter_id, platform=request.platform, state="running")
    except HTTPException:
        raise
    except Exception as e:
        print(f"[Adapter] Add error: {e}")
        backend.conn.rollback()
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/agents/{agent_id}/adapters")
async def list_adapters(agent_id: int, authorization: Optional[str] = Header(None)):
    """List adapters for agent"""
    backend = app.backend
    user_id = get_user_id_from_auth_header(authorization)

    try:
        with backend.conn.cursor() as cur:
            cur.execute("SELECT user_id FROM agents WHERE id = %s", (agent_id,))
            row = cur.fetchone()
            if not row or row[0] != user_id:
                raise HTTPException(status_code=403, detail="Agent does not belong to this user")

            cur.execute(
                "SELECT id, platform, state FROM adapters WHERE agent_id = %s ORDER BY created_at ASC",
                (agent_id,)
            )
            adapters = cur.fetchall()

        return {
            "adapters": [
                {
                    "id": row[0],
                    "platform": row[1],
                    "state": row[2]
                }
                for row in adapters
            ]
        }
    except HTTPException:
        raise
    except Exception as e:
        print(f"[Adapter] List error: {e}")
        backend.conn.rollback()
        raise HTTPException(status_code=500, detail=str(e))

@app.delete("/agents/{agent_id}/adapters/{adapter_id}")
async def remove_adapter(agent_id: int, adapter_id: int, authorization: Optional[str] = Header(None)):
    """Remove adapter from agent"""
    backend = app.backend
    user_id = get_user_id_from_auth_header(authorization)

    try:
        with backend.conn.cursor() as cur:
            cur.execute("SELECT user_id FROM agents WHERE id = %s", (agent_id,))
            row = cur.fetchone()
            if not row or row[0] != user_id:
                raise HTTPException(status_code=403, detail="Agent does not belong to this user")

            cur.execute("SELECT agent_id FROM adapters WHERE id = %s", (adapter_id,))
            row = cur.fetchone()
            if not row or row[0] != agent_id:
                raise HTTPException(status_code=403, detail="Adapter does not belong to this agent")

            cur.execute("DELETE FROM adapters WHERE id = %s", (adapter_id,))
            backend.conn.commit()

        return {"status": "deleted", "adapter_id": adapter_id}
    except HTTPException:
        raise
    except Exception as e:
        print(f"[Adapter] Remove error: {e}")
        backend.conn.rollback()
        raise HTTPException(status_code=500, detail=str(e))

# ============ Message Endpoints ============

@app.get("/agents/{agent_id}/messages", response_model=dict)
async def get_messages(agent_id: int, since: Optional[str] = None, limit: int = 50, authorization: Optional[str] =
Header(None)):
    """Get messages for agent (timestamp-based filtering - all timestamps from backend)"""
    backend = app.backend
    user_id = get_user_id_from_auth_header(authorization)

    try:
        with backend.conn.cursor() as cur:
            cur.execute("SELECT user_id FROM agents WHERE id = %s", (agent_id,))
            row = cur.fetchone()
            if not row or row[0] != user_id:
                raise HTTPException(status_code=403, detail="Agent does not belong to this user")

            if since:
                # 'since' is a backend timestamp string (ISO format)
                # Filter messages where created_at > since_timestamp
                cur.execute("""
                    SELECT 'incoming' as type, id, sender, content, created_at
                    FROM incoming_messages
                    WHERE agent_id = %s AND created_at > %s
                    UNION ALL
                    SELECT 'outgoing' as type, id, 'agent' as sender, content, created_at
                    FROM outgoing_messages
                    WHERE agent_id = %s AND created_at > %s
                    ORDER BY created_at ASC
                    LIMIT %s
                """, (agent_id, since, agent_id, since, limit))
            else:
                # First call - get the LATEST message timestamp for baseline
                # This is sent back to frontend so it knows not to fetch history
                cur.execute("""
                    SELECT created_at FROM incoming_messages WHERE agent_id = %s
                    UNION ALL
                    SELECT created_at FROM outgoing_messages WHERE agent_id = %s
                    ORDER BY created_at DESC
                    LIMIT 1
                """, (agent_id, agent_id))

                latest_row = cur.fetchone()
                if latest_row:
                    # Return the latest message timestamp in response so frontend can use it as baseline
                    latest_timestamp = str(latest_row[0])
                else:
                    # No messages yet - use current timestamp as baseline
                    # This ensures history loaded later won't be fetched
                    latest_timestamp = datetime.utcnow().isoformat()

                return {
                    "messages": [],
                    "latest_timestamp": latest_timestamp
                }

            messages = cur.fetchall()

        return {
            "messages": [
                {
                    "id": row[1],
                    "type": row[0],
                    "sender": row[2],
                    "content": row[3],
                    "created_at": str(row[4])
                }
                for row in messages
            ]
        }
    except HTTPException:
        raise
    except Exception as e:
        print(f"[Message] Get error: {e}")
        backend.conn.rollback()
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/agents/{agent_id}/ask", response_model=AskResponse, status_code=202)
async def ask_question(agent_id: int, request: MessageRequest, authorization: Optional[str] = Header(None)):
    """Ask question directly"""
    backend = app.backend
    user_id = get_user_id_from_auth_header(authorization)

    try:
        with backend.conn.cursor() as cur:
            cur.execute("SELECT user_id FROM agents WHERE id = %s", (agent_id,))
            row = cur.fetchone()
            if not row or row[0] != user_id:
                raise HTTPException(status_code=403, detail="Agent does not belong to this user")

            # Get frontend adapter for this agent
            cur.execute(
                "SELECT id FROM adapters WHERE agent_id = %s AND platform = 'frontend'",
                (agent_id,)
            )
            adapter_row = cur.fetchone()
            if not adapter_row or not adapter_row[0]:
                raise HTTPException(status_code=500, detail="Frontend adapter not found")

            adapter_id = adapter_row[0]

            cur.execute("""
                INSERT INTO incoming_messages
                (adapter_id, agent_id, platform_message_id, sender, content, room_id, metadata)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                RETURNING id
            """, (
                adapter_id,
                agent_id,
                f"frontend_{int(time.time() * 1000)}",
                f"user_{user_id}",
                request.content,
                "frontend",
                json.dumps({"platform": "frontend", "source": "api"})
            ))

            msg_id = cur.fetchone()[0]
            backend.conn.commit()

        return AskResponse(message_id=msg_id, status="queued")
    except HTTPException:
        raise
    except Exception as e:
        print(f"[Message] Ask error: {e}")
        backend.conn.rollback()
        raise HTTPException(status_code=500, detail=str(e))

# ============ Utility Endpoints ============

@app.get("/health")
async def health():
    """Check backend health"""
    backend = app.backend
    return {
        "status": "healthy",
        "active_agents": len(backend.active_agents) if backend else 0
    }
