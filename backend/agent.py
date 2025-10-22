import asyncio
import requests
import json
import os
import traceback

LLM_HOST = "http://llm:8080"
LLM_TIMEOUT = int(os.getenv("LLM_TIMEOUT"))
LLM_MAX_TOKENS = int(os.getenv("LLM_MAX_TOKENS"))
LLM_TEMPERATURE = float(os.getenv("LLM_TEMPERATURE"))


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
            self.db_conn.rollback()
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

            # Insert outgoing message
            with self.db_conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO outgoing_messages
                    (adapter_id, agent_id, reply_to_message_id, content, room_id, metadata, sent)
                    VALUES (%s, %s, %s, %s, %s, %s, FALSE)
                """, (
                    message['adapter_id'],
                    self.agent_id,
                    message['id'],
                    reply_text.strip(),
                    message['room_id'],
                    json.dumps(metadata)
                ))
                self.db_conn.commit()

            print(f"[Agent {self.agent_id}] ✓ Response queued")

        except Exception as e:
            print(f"[Agent {self.agent_id}] Response generation error: {e}")
            self.db_conn.rollback()
            traceback.print_exc()

    async def call_llm(self, prompt: str) -> dict:
        """Call shared LLM service"""
        try:
            print(f"[Agent {self.agent_id}] → Calling LLM: {prompt[:50]}...")

            response = await asyncio.to_thread(
                requests.post,
                f"{LLM_HOST}/v1/chat/completions",
                json={
                    "messages": [
                        {"role": "user", "content": prompt}
                    ],
                    "max_tokens": LLM_MAX_TOKENS,
                    "temperature": LLM_TEMPERATURE
                },
                timeout=LLM_TIMEOUT
            )

            result = response.json()

            # Extract response from chat format (OpenAI compatible)
            if 'choices' in result and len(result['choices']) > 0:
                message = result['choices'][0].get('message', {})
                content = message.get('content', 'Sorry, I could not generate a response.')
                return {"choices": [{"text": content}]}
            else:
                return {"choices": [{"text": "Sorry, I could not generate a response."}]}

        except Exception as e:
            print(f"[Agent {self.agent_id}] LLM error: {e}")
            traceback.print_exc()
            return {"choices": [{"text": "Error generating response."}]}

    async def run(self):
        """Main loop for this agent"""
        print(f"[Agent {self.agent_id}] Started")

        while True:
            try:
                await self.process_messages()
                await asyncio.sleep(1)
            except Exception as e:
                print(f"[Agent {self.agent_id}] Loop error: {e}")
                traceback.print_exc()
                await asyncio.sleep(5)
