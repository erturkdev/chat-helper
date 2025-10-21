import asyncio
import requests
import json
import os

LLM_HOST = os.getenv("LLM_HOST")

class Agent:
    """
    An agent that processes messages for a specific user
    - Filters messages (decides which to respond to)
    - Calls LLM to generate responses
    - Runs as concurrent asyncio task
    """

    def __init__(self, agent_id: int, config: dict, db_conn):
        self.agent_id = agent_id
        self.config = config
        self.db_conn = db_conn
        self.running = False

    def filter_message(self, message: dict) -> bool:
        """
        Decide if this message should be responded to
        
        Current logic (for testing): Respond to ALL messages
        Future: Can add sophisticated filtering:
        - Only if bot is mentioned
        - Only in specific rooms
        - Only certain keywords
        - Based on agent personality/config
        """
        return True

    async def process_messages(self):
        """Process all pending messages for this agent"""
        try:
            # Get unprocessed messages for THIS agent
            with self.db_conn.cursor() as cur:
                cur.execute("""
                    SELECT id, content, room_id, metadata, adapter_id, sender
                    FROM incoming_messages
                    WHERE agent_id = %s AND processed = FALSE
                    ORDER BY created_at ASC
                """, (self.agent_id,))

                messages = cur.fetchall()

            if not messages:
                return

            print(f"[Agent {self.agent_id}] Processing {len(messages)} messages")

            # Process each message
            for msg_id, content, room_id, metadata, adapter_id, sender in messages:
                message_data = {
                    'id': msg_id,
                    'content': content,
                    'room_id': room_id,
                    'metadata': metadata,
                    'adapter_id': adapter_id,
                    'sender': sender
                }

                # Filter: Should I respond?
                should_respond = self.filter_message(message_data)

                print(f"[Agent {self.agent_id}] Message {msg_id}: should_respond={should_respond}")

                # Mark as processed, record decision
                with self.db_conn.cursor() as cur:
                    cur.execute("""
                        UPDATE incoming_messages 
                        SET processed = TRUE, should_respond = %s 
                        WHERE id = %s
                    """, (should_respond, msg_id))
                    self.db_conn.commit()

                # If yes, generate response
                if should_respond:
                    await self.generate_response(message_data)

        except Exception as e:
            print(f"[Agent {self.agent_id}] Error processing messages: {e}")
            import traceback
            traceback.print_exc()

    async def generate_response(self, message: dict):
        """Call LLM and create outgoing message"""
        try:
            print(f"[Agent {self.agent_id}] Generating response for: {message['content'][:50]}...")

            # Call LLM
            llm_response = await self.call_llm(message['content'])
            reply_text = llm_response.get('choices', [{}])[0].get('text', 'Sorry, I could not generate a response.')

            print(f"[Agent {self.agent_id}] LLM replied: {reply_text[:100]}...")

            # Parse metadata if string
            metadata = message['metadata']
            if isinstance(metadata, str):
                metadata = json.loads(metadata)

            # Create outgoing message
            with self.db_conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO outgoing_messages 
                    (agent_id, adapter_id, reply_to_message_id, content, room_id, metadata)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    RETURNING id
                """, (
                    self.agent_id,
                    message['adapter_id'],
                    message['id'],
                    reply_text.strip(),
                    message['room_id'],
                    json.dumps(metadata) if isinstance(metadata, dict) else metadata
                ))

                outgoing_id = cur.fetchone()[0]
                self.db_conn.commit()

            print(f"[Agent {self.agent_id}] Created outgoing message {outgoing_id}")

        except Exception as e:
            print(f"[Agent {self.agent_id}] Response generation error: {e}")
            import traceback
            traceback.print_exc()

    async def call_llm(self, prompt: str) -> dict:
        """Call shared LLM service"""
        try:
            response = await asyncio.to_thread(
                requests.post,
                f"{LLM_HOST}/v1/chat/completions",
                json={
                    "messages": [
                        {"role": "user", "content": prompt}
                    ],
                    "max_tokens": 300,
                    "temperature": 0.7
                },
                timeout=30
            )

            result = response.json()

            # Extract response from chat format
            if 'choices' in result and len(result['choices']) > 0:
                message = result['choices'][0].get('message', {})
                content = message.get('content', 'Sorry, I could not generate a response.')
                return {"choices": [{"text": content}]}
            else:
                return {"choices": [{"text": "Sorry, I could not generate a response."}]}

        except Exception as e:
            print(f"[Agent {self.agent_id}] LLM error: {e}")
            import traceback
            traceback.print_exc()
            return {"choices": [{"text": "Error generating response."}]}

    async def run(self):
        """Main loop for this agent"""
        self.running = True
        print(f"[Agent {self.agent_id}] Started")

        while self.running:
            try:
                await self.process_messages()
                await asyncio.sleep(1)
            except Exception as e:
                print(f"[Agent {self.agent_id}] Loop error: {e}")
                import traceback
                traceback.print_exc()
                await asyncio.sleep(5)
