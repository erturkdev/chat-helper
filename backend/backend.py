import os
import asyncio
import psycopg # type: ignore
import json
from agent import Agent

# Configuration from environment
DB_HOST = os.getenv("DB_HOST")
DB_NAME = os.getenv("POSTGRES_DB")
DB_USER = os.getenv("POSTGRES_USER")
DB_PASS = os.getenv("POSTGRES_PASSWORD")

# TEST ONLY - Zulip credentials from environment
ZULIP_EMAIL = os.getenv("ZULIP_EMAIL")
ZULIP_API_KEY = os.getenv("ZULIP_API_KEY")
ZULIP_SITE = os.getenv("ZULIP_SITE")

class Backend:
    def __init__(self):
        self.conn = None
        self.active_agents = {}  # agent_id -> {'agent': Agent, 'task': asyncio.Task}

    async def connect_db(self):
        """Connect to database"""
        print("[Backend] Waiting for database...")
        await asyncio.sleep(15)

        self.conn = await asyncio.to_thread(
            psycopg.connect,
            host=DB_HOST, dbname=DB_NAME, user=DB_USER, password=DB_PASS
        )
        print("[Backend] Connected to database")

    # ============================================================================
    # TEST ONLY - AUTO-INSERT AGENT CONFIGURATION
    # TODO: REMOVE THIS METHOD IN PRODUCTION
    # ============================================================================
    async def setup_test_agent(self):
        """
        TEST ONLY: Automatically create test user, agent, and adapter
        REMOVE THIS METHOD BEFORE PRODUCTION DEPLOYMENT
        """
        print("[Backend] TEST MODE: Setting up test agent...")

        try:
            with self.conn.cursor() as cur:
                # Create test user
                cur.execute("""
                    INSERT INTO users (username, password_hash) 
                    VALUES ('test_user', 'test_hash_not_secure')
                    ON CONFLICT (username) DO NOTHING
                    RETURNING id
                """)
                result = cur.fetchone()

                if result:
                    user_id = result[0]
                    print(f"[Backend] TEST: Created test user with id={user_id}")
                else:
                    # User already exists, fetch id
                    cur.execute("SELECT id FROM users WHERE username = 'test_user'")
                    user_id = cur.fetchone()[0]
                    print(f"[Backend] TEST: Test user already exists with id={user_id}")

                # Check if agent already exists
                cur.execute("""
                    SELECT id, state FROM agents 
                    WHERE user_id = %s AND agent_name = 'Test Agent'
                """, (user_id,))
                existing_agent = cur.fetchone()

                if existing_agent:
                    agent_id, state = existing_agent
                    print(f"[Backend] TEST: Agent {agent_id} already exists (state={state})")

                    # Update to running if it's stopped
                    if state != 'running':
                        cur.execute("""
                            UPDATE agents 
                            SET state = 'running' 
                            WHERE id = %s
                        """, (agent_id,))
                        print(f"[Backend] TEST: Updated agent {agent_id} to 'running'")
                else:
                    # Insert new agent
                    agent_config = {
                        "personality": "helpful assistant",
                        "respond_to_all": True
                    }

                    cur.execute("""
                        INSERT INTO agents (user_id, agent_name, config, state)
                        VALUES (%s, %s, %s, %s)
                        RETURNING id
                    """, (user_id, 'Test Agent', json.dumps(agent_config), 'running'))

                    agent_id = cur.fetchone()[0]
                    print(f"[Backend] TEST: Created agent {agent_id} with state='running'")

                # Check if adapter already exists for this agent
                cur.execute("""
                    SELECT id, state FROM adapters 
                    WHERE agent_id = %s AND platform = 'zulip'
                """, (agent_id,))
                existing_adapter = cur.fetchone()

                if existing_adapter:
                    adapter_id, state = existing_adapter
                    print(f"[Backend] TEST: Adapter {adapter_id} already exists (state={state})")

                    # Update to running if it's stopped
                    if state != 'running':
                        cur.execute("""
                            UPDATE adapters 
                            SET state = 'running' 
                            WHERE id = %s
                        """, (adapter_id,))
                        print(f"[Backend] TEST: Updated adapter {adapter_id} to 'running'")
                else:
                    # Insert new adapter for this agent
                    credentials = {
                        "email": ZULIP_EMAIL,
                        "api_key": ZULIP_API_KEY,
                        "site": ZULIP_SITE
                    }

                    cur.execute("""
                        INSERT INTO adapters (agent_id, platform, adapter_name, credentials, state)
                        VALUES (%s, %s, %s, %s, %s)
                        RETURNING id
                    """, (agent_id, 'zulip', 'Test Zulip Bot', json.dumps(credentials), 'running'))

                    adapter_id = cur.fetchone()[0]
                    print(f"[Backend] TEST: Created adapter {adapter_id} for agent {agent_id}")

                self.conn.commit()
                print("[Backend] TEST: Setup complete")
                print("[Backend] TEST: ⚠️  REMEMBER TO REMOVE setup_test_agent() IN PRODUCTION ⚠️")

        except Exception as e:
            print(f"[Backend] TEST: Error setting up test agent: {e}")
            import traceback
            traceback.print_exc()
            self.conn.rollback()
    # ============================================================================
    # END OF TEST ONLY CODE
    # ============================================================================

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

                # Remove stopped agents
                for agent_id in list(self.active_agents.keys()):
                    if agent_id not in running:
                        print(f"[Backend] Stopping agent {agent_id}")
                        self.active_agents[agent_id]['task'].cancel()
                        del self.active_agents[agent_id]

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
                            import traceback
                            traceback.print_exc()

                # Check every 30 seconds
                await asyncio.sleep(30)

            except Exception as e:
                print(f"[Backend] Agent manager error: {e}")
                import traceback
                traceback.print_exc()
                await asyncio.sleep(10)

    async def run(self):
        """Main entry point"""
        await self.connect_db()

        # ============================================================================
        # TEST ONLY - AUTO-SETUP AGENT
        # TODO: REMOVE THIS LINE IN PRODUCTION
        # ============================================================================
        await self.setup_test_agent()
        # ============================================================================

        print("[Backend] Backend service started")
        await self.agent_manager()

if __name__ == "__main__":
    backend = Backend()
    asyncio.run(backend.run())
