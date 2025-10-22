import os
import asyncio
import psycopg
import traceback
import json
from zulip_adapter import ZulipAdapter

DB_HOST = os.getenv("DB_HOST")
DB_NAME = os.getenv("POSTGRES_DB")
DB_USER = os.getenv("POSTGRES_USER")
DB_PASS = os.getenv("POSTGRES_PASSWORD")
ADAPTER_MANAGER_POLL_INTERVAL = int(os.getenv("ADAPTER_MANAGER_POLL_INTERVAL"))
LISTENER_POLL_INTERVAL = int(os.getenv("LISTENER_POLL_INTERVAL"))
SENDER_POLL_INTERVAL = int(os.getenv("SENDER_POLL_INTERVAL"))

# Global state
active_adapters = {}
db_conn = None

async def listener_worker():
    """
    Single worker that polls ALL active Zulip adapters concurrently
    Uses asyncio.gather() to poll multiple Zulip event queues
    """
    print("[Listener Worker] Starting...")

    while True:
        try:
            # Filter only Zulip adapters for polling
            zulip_adapters = {
                adapter_id: adapter
                for adapter_id, adapter in active_adapters.items()
                if isinstance(adapter, ZulipAdapter)
            }

            if not zulip_adapters:
                await asyncio.sleep(LISTENER_POLL_INTERVAL)
                continue

            # Poll all Zulip adapters concurrently
            tasks = [
                adapter.poll_events(db_conn)
                for adapter in zulip_adapters.values()
            ]

            results = await asyncio.gather(*tasks, return_exceptions=True)

            # Log any errors
            for adapter_id, result in zip(zulip_adapters.keys(), results):
                if isinstance(result, Exception):
                    print(f"[Listener Worker] Adapter {adapter_id} error: {result}")

            await asyncio.sleep(LISTENER_POLL_INTERVAL)


        except Exception as e:
            print(f"[Listener Worker] Error: {e}")
            db_conn.rollback()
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

                    # Skip frontend adapters - they don't send via this worker
                    if isinstance(adapter, dict) and adapter.get('platform') == 'frontend':
                        continue

                    # Parse metadata
                    if isinstance(metadata, str):
                        metadata = json.loads(metadata)

                    # Create send task (only for real adapters with send_message method)
                    if hasattr(adapter, 'send_message'):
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
                                print(f"[Sender Worker] ✗ Failed to send message {msg_id}: {result}")
                        db_conn.commit()

            await asyncio.sleep(SENDER_POLL_INTERVAL)

        except Exception as e:
            print(f"[Sender Worker] Error: {e}")
            db_conn.rollback()
            traceback.print_exc()
            await asyncio.sleep(5)

async def adapter_manager():
    """
    Monitor adapter lifecycle for ALL platforms
    - Reads active adapters from database
    - Starts/stops adapters based on state and platform type
    - Supports: Zulip, Frontend (API), and future adapters
    """
    print("[Adapter Manager] Starting...")

    while True:
        try:
            # Get all active (running) adapters from database
            with db_conn.cursor() as cur:
                cur.execute("""
                    SELECT id, agent_id, platform, credentials
                    FROM adapters
                    WHERE state = 'running'
                """)

                running = {
                    row[0]: (row[1], row[2], json.loads(row[3]) if isinstance(row[3], str) else row[3])
                    for row in cur.fetchall()
                }

            # Stop adapters that are no longer running
            for adapter_id in list(active_adapters.keys()):
                if adapter_id not in running:
                    print(f"[Adapter Manager] Stopping adapter {adapter_id}")
                    del active_adapters[adapter_id]

        except Exception as e:
            print(f"[Adapter Manager] Error updating adapters: {e}")
            db_conn.rollback()
            traceback.print_exc()

        try:
            # Add new adapters based on platform type
            for adapter_id, (agent_id, platform, creds) in running.items():
                if adapter_id in active_adapters:
                    continue

                print(f"[Adapter Manager] Starting {platform} adapter {adapter_id} for agent {agent_id}")

                try:
                    # Handle Frontend adapter (API-based, no polling needed)
                    if platform == 'frontend':
                        adapter = {
                            'id': adapter_id,
                            'platform': 'frontend',
                            'agent_id': agent_id,
                            'type': 'api'
                        }
                        active_adapters[adapter_id] = adapter
                        print(f"[Adapter Manager] ✓ Frontend adapter {adapter_id} registered (API-based, messages via /ask endpoint)")
                        continue

                    # Handle Zulip adapter (polling-based)
                    elif platform == 'zulip':
                        adapter = ZulipAdapter(adapter_id, agent_id, creds)
                        await asyncio.to_thread(adapter.connect)
                        await adapter.fetch_history(db_conn)
                        active_adapters[adapter_id] = adapter
                        print(f"[Adapter Manager] ✓ Zulip adapter {adapter_id} ready (polling-based)")
                        continue

                    # Unknown platform
                    else:
                        print(f"[Adapter Manager] ✗ Unknown platform: {platform}")
                        continue

                except Exception as e:
                    print(f"[Adapter Manager] ✗ Failed to start {platform} adapter {adapter_id}: {e}")
                    db_conn.rollback()
                    traceback.print_exc()

        except Exception as e:
            print(f"[Adapter Manager] Error updating adapters: {e}")
            db_conn.rollback()
            traceback.print_exc()

        await asyncio.sleep(ADAPTER_MANAGER_POLL_INTERVAL)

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
