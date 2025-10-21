import os
import asyncio
import psycopg
from zulip_adapter import ZulipAdapter
import json

DB_HOST = os.getenv("DB_HOST")
DB_NAME = os.getenv("POSTGRES_DB")
DB_USER = os.getenv("POSTGRES_USER")
DB_PASS = os.getenv("POSTGRES_PASSWORD")

# Global state
active_adapters = {}
db_conn = None

async def listener_worker():
    """
    Single worker that polls ALL active adapters concurrently
    Uses asyncio.gather() to poll multiple Zulip event queues
    """
    print("[Listener Worker] Starting...")

    while True:
        try:
            if not active_adapters:
                await asyncio.sleep(1)
                continue

            # Poll all adapters concurrently
            tasks = [
                adapter.poll_events(db_conn)
                for adapter in active_adapters.values()
            ]

            results = await asyncio.gather(*tasks, return_exceptions=True)

            # Log any errors
            for adapter_id, result in zip(active_adapters.keys(), results):
                if isinstance(result, Exception):
                    print(f"[Listener Worker] Adapter {adapter_id} error: {result}")

            # Poll every 2 seconds
            await asyncio.sleep(2)

        except Exception as e:
            print(f"[Listener Worker] Error: {e}")
            import traceback
            traceback.print_exc()
            await asyncio.sleep(5)

async def sender_worker():
    """
    Single worker that sends messages for ALL adapters
    Periodically checks for pending messages
    """
    print("[Sender Worker] Starting...")

    while True:
        try:
            # Check for ALL pending outgoing messages
            with db_conn.cursor() as cur:
                cur.execute("""
                    SELECT id, adapter_id, content, metadata
                    FROM outgoing_messages
                    WHERE sent = FALSE
                    ORDER BY created_at ASC
                """)

                pending = cur.fetchall()

            if pending:
                # Group by adapter_id for parallel sending
                send_tasks = []
                message_ids = []

                for msg_id, adapter_id, content, metadata in pending:
                    adapter = active_adapters.get(adapter_id)
                    if not adapter:
                        print(f"[Sender Worker] Adapter {adapter_id} not active, skipping message {msg_id}")
                        continue

                    # Parse metadata
                    if isinstance(metadata, str):
                        metadata = json.loads(metadata)

                    # Create send task
                    send_tasks.append(adapter.send_message(content, metadata))
                    message_ids.append((msg_id, adapter_id))

                # Send all messages concurrently
                if send_tasks:
                    results = await asyncio.gather(*send_tasks, return_exceptions=True)

                    # Update database
                    with db_conn.cursor() as cur:
                        for (msg_id, adapter_id), result in zip(message_ids, results):
                            if result is True:
                                cur.execute("UPDATE outgoing_messages SET sent = TRUE WHERE id = %s", (msg_id,))
                                print(f"[Sender Worker] → Sent message {msg_id} (adapter {adapter_id})")
                            elif isinstance(result, Exception):
                                print(f"[Sender Worker] ✗ Failed {msg_id}: {result}")
                            else:
                                print(f"[Sender Worker] ✗ Failed {msg_id}: API returned error")

                    db_conn.commit()

            # Check every 1 seconds for fast response
            await asyncio.sleep(1)

        except Exception as e:
            print(f"[Sender Worker] Error: {e}")
            import traceback
            traceback.print_exc()
            await asyncio.sleep(1)

async def adapter_manager():
    """
    Manages adapter lifecycle based on database state
    Creates/destroys adapters, but workers handle the I/O
    """
    print("[Adapter Manager] Starting...")

    # Initial load
    await update_adapters()

    while True:
        try:
            # Periodically check for adapter changes
            await update_adapters()

            # Check every 30 seconds
            await asyncio.sleep(30)

        except Exception as e:
            print(f"[Adapter Manager] Error: {e}")
            import traceback
            traceback.print_exc()
            await asyncio.sleep(10)

async def update_adapters():
    """Check database and add/remove adapters"""
    try:
        with db_conn.cursor() as cur:
            cur.execute("""
                SELECT a.id, a.agent_id, a.platform, a.credentials 
                FROM adapters a
                JOIN agents ag ON a.agent_id = ag.id
                WHERE a.state = 'running' AND ag.state = 'running'
            """)
            running = {row[0]: (row[1], row[2], row[3]) for row in cur.fetchall()}

        # Remove stopped adapters
        for adapter_id in list(active_adapters.keys()):
            if adapter_id not in running:
                print(f"[Adapter Manager] Removing adapter {adapter_id}")
                del active_adapters[adapter_id]

        # Add new adapters
        for adapter_id, (agent_id, platform, creds) in running.items():
            if adapter_id in active_adapters:
                continue

            if platform != 'zulip':
                print(f"[Adapter Manager] Unknown platform: {platform}")
                continue

            print(f"[Adapter Manager] Starting Zulip adapter {adapter_id} for agent {agent_id}")

            try:
                adapter = ZulipAdapter(adapter_id, agent_id, creds)
                await asyncio.to_thread(adapter.connect)
                await adapter.fetch_history(db_conn)
                active_adapters[adapter_id] = adapter
                print(f"[Adapter Manager] ✓ Adapter {adapter_id} ready")
            except Exception as e:
                print(f"[Adapter Manager] ✗ Failed to start adapter {adapter_id}: {e}")
                import traceback
                traceback.print_exc()

    except Exception as e:
        print(f"[Adapter Manager] Error updating adapters: {e}")
        import traceback
        traceback.print_exc()

async def main():
    global db_conn

    print("[Main] Waiting for database...")
    await asyncio.sleep(15)

    # Single shared connection for queries
    db_conn = await asyncio.to_thread(
        psycopg.connect,
        host=DB_HOST, dbname=DB_NAME, user=DB_USER, password=DB_PASS
    )
    print("[Main] Connected to database")

    # Start all workers concurrently
    await asyncio.gather(
        listener_worker(),
        sender_worker(),
        adapter_manager()
    )

if __name__ == "__main__":
    asyncio.run(main())
