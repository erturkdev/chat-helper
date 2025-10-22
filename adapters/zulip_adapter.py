import zulip
import asyncio
import json
from typing import Dict, Any, Optional

class ZulipAdapter:
    """
    Simplified Zulip adapter for worker pool pattern
    - No threading, pure async
    - Manual event queue management
    """

    def __init__(self, adapter_id: int, agent_id: int, credentials: dict):
        self.adapter_id = adapter_id
        self.agent_id = agent_id 
        self.credentials = credentials
        self.client = None
        self.queue_id = None
        self.last_event_id = -1

    def connect(self):
        """Initialize Zulip client and register event queue"""
        self.client = zulip.Client(
            email=self.credentials['email'],
            api_key=self.credentials['api_key'],
            site=self.credentials['site']
        )

        # Register event queue
        result = self.client.register(event_types=['message'])
        if result.get('result') == 'success':
            self.queue_id = result['queue_id']
            self.last_event_id = result['last_event_id']
            print(f"[Zulip Adapter {self.adapter_id}] Registered queue {self.queue_id}")
        else:
            raise Exception(f"Failed to register queue: {result}")

    async def fetch_history(self, db_conn, max_messages: int = 1000) -> int:
        """Fetch recent chat history (called once on startup) with original timestamps"""
        print(f"[Zulip Adapter {self.adapter_id}] Fetching history...")

        result = await asyncio.to_thread(
            self.client.get_messages,
            {
                "anchor": "newest",
                "num_before": max_messages,
                "num_after": 0,
                "narrow": [{"operator": "streams", "operand": "public"}]
            }
        )

        if result.get('result') != 'success':
            print(f"[Zulip Adapter {self.adapter_id}] History fetch failed: {result}")
            return 0

        messages = result.get('messages', [])
        bot_email = self.credentials['email']
        inserted = 0

        for msg in reversed(messages):
            if msg.get('sender_email') == bot_email:
                continue

            # Extract room_id (stream name)
            room_id = msg.get('display_recipient', 'unknown')

            # Use Zulip's original timestamp (Unix epoch to PostgreSQL timestamp)
            # Zulip timestamp is seconds since epoch - convert to PostgreSQL format
            zulip_timestamp = msg.get('timestamp', None)

            with db_conn.cursor() as cur:
                try:
                    if zulip_timestamp:
                        # Use parameterized query with to_timestamp() - prevents SQL injection
                        # Mark as processed=TRUE to skip normal response flow
                        # Separate embedding loop will handle these for RAG context
                        cur.execute("""
                            INSERT INTO incoming_messages
                            (adapter_id, agent_id, platform_message_id, sender, content, room_id, metadata, processed, created_at)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, TRUE, to_timestamp(%s))
                            ON CONFLICT (adapter_id, platform_message_id) DO NOTHING
                        """, (
                            self.adapter_id,
                            self.agent_id,
                            str(msg['id']),
                            msg['sender_email'],
                            msg['content'],
                            room_id,
                            json.dumps({
                                'stream': msg.get('display_recipient'),
                                'topic': msg.get('subject'),
                                'timestamp': msg.get('timestamp')
                            }),
                            zulip_timestamp
                        ))
                    else:
                        # No timestamp - use current time
                        # Mark as processed=TRUE to skip normal response flow
                        cur.execute("""
                            INSERT INTO incoming_messages
                            (adapter_id, agent_id, platform_message_id, sender, content, room_id, metadata, processed, created_at)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, TRUE, CURRENT_TIMESTAMP)
                            ON CONFLICT (adapter_id, platform_message_id) DO NOTHING
                        """, (
                            self.adapter_id,
                            self.agent_id,
                            str(msg['id']),
                            msg['sender_email'],
                            msg['content'],
                            room_id,
                            json.dumps({
                                'stream': msg.get('display_recipient'),
                                'topic': msg.get('subject'),
                                'timestamp': msg.get('timestamp')
                            })
                        ))
                    if cur.rowcount > 0:
                        inserted += 1
                except Exception as e:
                    print(f"[Zulip Adapter {self.adapter_id}] History insert error: {e}")

        db_conn.commit()
        print(f"[Zulip Adapter {self.adapter_id}] Loaded {inserted} historical messages with original timestamps")
        return inserted

    async def poll_events(self, db_conn) -> int:
        """
        Poll for new events (non-blocking)
        Returns number of new messages received
        """
        try:
            # Get events without blocking
            result = await asyncio.to_thread(
                self.client.get_events,
                queue_id=self.queue_id,
                last_event_id=self.last_event_id,
                dont_block=True
            )

            if result.get('result') != 'success':
                # Queue expired, need to re-register
                if result.get('code') == 'BAD_EVENT_QUEUE_ID':
                    print(f"[Zulip Adapter {self.adapter_id}] Queue expired, re-registering...")
                    await asyncio.to_thread(self.connect)
                return 0

            events = result.get('events', [])
            message_count = 0

            for event in events:
                # Update last_event_id
                self.last_event_id = max(self.last_event_id, event['id'])

                # Only process message events
                if event['type'] != 'message':
                    continue

                msg = event['message']

                # Skip bot's own messages
                if msg['sender_email'] == self.credentials['email']:
                    continue

                # Extract room_id (stream name)
                room_id = msg.get('display_recipient', 'unknown')

                # Insert into database
                with db_conn.cursor() as cur:
                    cur.execute("""
                        INSERT INTO incoming_messages 
                        (adapter_id, agent_id, platform_message_id, sender, content, room_id, metadata)
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (adapter_id, platform_message_id) DO NOTHING
                    """, (
                        self.adapter_id,
                        self.agent_id,
                        str(msg['id']),
                        msg['sender_email'],
                        msg['content'],
                        room_id,
                        json.dumps({
                            'stream': msg.get('display_recipient'),
                            'topic': msg.get('subject'),
                            'timestamp': msg.get('timestamp')
                        })
                    ))

                    if cur.rowcount > 0:
                        message_count += 1
                        db_conn.commit()
                        print(f"[Zulip Adapter {self.adapter_id}] ← '{msg['content'][:50]}...'")

            return message_count

        except Exception as e:
            print(f"[Zulip Adapter {self.adapter_id}] Poll error: {e}")
            import traceback
            traceback.print_exc()
            return 0

    async def send_message(self, content: str, metadata: dict) -> bool:
        """Send a single message"""
        try:
            result = await asyncio.to_thread(
                self.client.send_message,
                {
                    "type": "stream",
                    "to": metadata.get('stream', 'general'),
                    "topic": metadata.get('topic', 'bot'),
                    "content": content
                }
            )
            return result.get('result') == 'success'
        except Exception as e:
            print(f"[Zulip Adapter {self.adapter_id}] Send error: {e}")
            import traceback
            traceback.print_exc()
            return False