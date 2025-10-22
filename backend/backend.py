import os
import asyncio
import psycopg
import json
import traceback
import uvicorn
from agent import Agent
from api import app as api_app

# Configuration from environment with validation
DB_HOST = "db"  # Internal Docker container address
DB_NAME = os.getenv("POSTGRES_DB")
DB_USER = os.getenv("POSTGRES_USER")
DB_PASS = os.getenv("POSTGRES_PASSWORD")
AGENT_MANAGER_POLL_INTERVAL = os.getenv("AGENT_MANAGER_POLL_INTERVAL")

# Validate required environment variables
_required_vars = {
    "POSTGRES_DB": DB_NAME,
    "POSTGRES_USER": DB_USER,
    "POSTGRES_PASSWORD": DB_PASS,
    "AGENT_MANAGER_POLL_INTERVAL": AGENT_MANAGER_POLL_INTERVAL,
}
_missing = [k for k, v in _required_vars.items() if not v]
if _missing:
    raise RuntimeError(f"Missing required environment variables: {', '.join(_missing)}")

# Convert to proper types after validation
AGENT_MANAGER_POLL_INTERVAL = int(AGENT_MANAGER_POLL_INTERVAL)

class Backend:
    def __init__(self):
        self.conn = None
        self.active_agents = {}
        self.active_adapters = {}  # Will be populated by adapter_manager
        api_app.backend = self

    async def connect_db(self):
        """Connect to database (single connection)"""
        print("[Backend] Waiting for database...")
        await asyncio.sleep(5)

        self.conn = await asyncio.to_thread(
            psycopg.connect,
            host=DB_HOST, dbname=DB_NAME, user=DB_USER, password=DB_PASS
        )
        print("[Backend] Connected to database")

    async def agent_manager(self):
        """
        Manage agent lifecycle
        - Monitors agents table for state changes
        - Starts/stops agent tasks dynamically
        """
        print("[Backend] Agent manager starting...")

        while True:
            try:
                # Get all running agents
                with self.conn.cursor() as cur:
                    cur.execute("""
                        SELECT id, config 
                        FROM agents 
                        WHERE state = 'running'
                    """)
                    running = {row[0]: row[1] for row in cur.fetchall()}

                # NOTE: Agent tasks are NEVER stopped, only deleted when agent is deleted
                # Agents keep running regardless of state (running/stopped)
                # State only affects platform adapters (Zulip), not the agent or frontend

                # Add new agents
                for agent_id, config in running.items():
                    if agent_id not in self.active_agents:
                        print(f"[Backend] Starting agent {agent_id}")

                        try:
                            # Parse config if string
                            if isinstance(config, str):
                                config = json.loads(config)

                            agent = Agent(agent_id, config, self.conn)
                            task = asyncio.create_task(agent.run())
                            self.active_agents[agent_id] = {'agent': agent, 'task': task}
                            print(f"[Backend] ✓ Agent {agent_id} started")
                        except Exception as e:
                            print(f"[Backend] ✗ Failed to start agent {agent_id}: {e}")
                            traceback.print_exc()

                # Check every 30 seconds
                await asyncio.sleep(AGENT_MANAGER_POLL_INTERVAL)

            except Exception as e:
                print(f"[Backend] Agent manager error: {e}")
                traceback.print_exc()
                await asyncio.sleep(10)

    async def run(self):
        """Main entry point"""
        await self.connect_db()
        print("[Backend] Backend service started")

        # Run agent manager and API server concurrently
        await asyncio.gather(
            self.agent_manager(),
            self._run_api_server()
        )

    async def _run_api_server(self):
        """Run FastAPI server in background"""
        config = uvicorn.Config(api_app, host="0.0.0.0", port=8000, log_level="warning")
        server = uvicorn.Server(config)
        await server.serve()


if __name__ == "__main__":
    backend = Backend()
    asyncio.run(backend.run())
