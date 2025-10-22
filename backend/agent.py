import asyncio
import requests
import json
import os
import traceback
from typing import List

# Embedding model setup
try:
    from sentence_transformers import SentenceTransformer
    EMBEDDING_MODEL = SentenceTransformer('all-MiniLM-L6-v2')
    EMBEDDING_DIM = 384
except ImportError:
    print("[Agent] Warning: sentence-transformers not installed. Install with: pip install sentence-transformers")
    EMBEDDING_MODEL = None
    EMBEDDING_DIM = 384

LLM_HOST = "http://llm:8080"  # Internal Docker container address
LLM_TIMEOUT = int(os.getenv("LLM_TIMEOUT"))
LLM_MAX_TOKENS = int(os.getenv("LLM_MAX_TOKENS"))
LLM_TEMPERATURE = float(os.getenv("LLM_TEMPERATURE"))


# ============= RAG Helper Functions =============

def generate_embedding(text: str) -> List[float]:
    """Generate embedding for text using sentence-transformers"""
    if not EMBEDDING_MODEL:
        return [0.0] * EMBEDDING_DIM  # Fallback: zero vector

    try:
        embedding = EMBEDDING_MODEL.encode(text, convert_to_numpy=True)
        return embedding.tolist()
    except Exception as e:
        print(f"[Agent] Embedding error: {e}")
        return [0.0] * EMBEDDING_DIM


async def store_message_embedding(db_conn, agent_id: int, content: str, source: str = "chat") -> bool:
    """Store a message embedding in the documents table"""
    try:
        embedding = generate_embedding(content)
        embedding_str = json.dumps(embedding)

        with db_conn.cursor() as cur:
            cur.execute("""
                INSERT INTO documents (agent_id, content, embedding, source)
                VALUES (%s, %s, %s::vector, %s)
            """, (agent_id, content, embedding_str, source))
            db_conn.commit()

        return True
    except Exception as e:
        print(f"[Agent] Store embedding error: {e}")
        traceback.print_exc()
        return False


async def retrieve_context(db_conn, agent_id: int, query: str) -> List[str]:
    """
    Retrieve relevant context for this agent

    Strategy:
    1. Find top 3 most similar messages (by semantic similarity)
    2. For each similar message:
       - If it's a statement: include it directly
       - If it's a question: include the next 2 messages (which should contain answers)
    3. Return combined context (up to 9 messages total: 3 similar + 2*3 follow-ups)

    Examples:
    - Similar: "şifrem=1234" (statement) → Include directly
    - Similar: "şifrem ne?" (question) → Include next 2 messages (answers)
    """
    try:
        # Generate embedding for the query
        query_embedding = generate_embedding(query)
        query_str = json.dumps(query_embedding)

        # Find top 3 most similar messages (excluding exact matches to current query)
        with db_conn.cursor() as cur:
            cur.execute("""
                SELECT id, content, created_at
                FROM documents
                WHERE agent_id = %s
                AND LOWER(TRIM(content)) != LOWER(TRIM(%s))
                ORDER BY embedding <-> %s::vector
                LIMIT 3
            """, (agent_id, query.strip(), query_str))

            similar_messages = cur.fetchall()

        if not similar_messages:
            return []

        context = []

        # Process each of the top 3 similar messages
        for _, msg_content, msg_timestamp in similar_messages:
            msg_content = msg_content.strip()

            # Check if this message is a statement or question
            is_question = msg_content.endswith('?')

            if is_question:
                # If it's a question, include the next 2 messages (answers to that question)
                with db_conn.cursor() as cur:
                    cur.execute("""
                        SELECT content, source
                        FROM documents
                        WHERE agent_id = %s AND created_at > %s
                        ORDER BY created_at ASC
                        LIMIT 2
                    """, (agent_id, msg_timestamp))

                    next_messages = cur.fetchall()

                # Add the question and its answers
                context.append(msg_content)
                for row in next_messages:
                    if row:
                        content = row[0].strip()
                        source = row[1] if len(row) > 1 else None
                        # Skip bot's own responses (source='agent_response')
                        if source != 'agent_response':
                            context.append(content)
            else:
                # If it's a statement, include it directly
                # But skip if it's the bot's response
                # Check if this is likely a bot response by looking at the source
                with db_conn.cursor() as cur:
                    cur.execute("""
                        SELECT source
                        FROM documents
                        WHERE agent_id = %s AND LOWER(TRIM(content)) = LOWER(TRIM(%s))
                        LIMIT 1
                    """, (agent_id, msg_content))

                    source_row = cur.fetchone()
                    source = source_row[0] if source_row else None

                # Only include if it's not a bot response
                if source != 'agent_response':
                    context.append(msg_content)

        return context

    except Exception as e:
        print(f"[Agent] Retrieve context error: {e}")
        traceback.print_exc()
        return []


def format_context(context: List[str]) -> str:
    """Format retrieved context for inclusion in prompt"""
    if not context:
        return ""

    formatted = "Context from previous messages:\n"
    for i, doc in enumerate(context, 1):
        # Truncate long documents
        truncated = doc[:200] + "..." if len(doc) > 200 else doc
        formatted += f"{i}. {truncated}\n"

    return formatted + "\n"


async def enhance_prompt_with_rag(db_conn, agent_id: int, user_query: str) -> str:
    """Enhance user query with RAG context"""
    context_docs = await retrieve_context(db_conn, agent_id, user_query)
    context_str = format_context(context_docs)

    # Build enhanced prompt with system instruction for short answers
    enhanced_prompt = f"""You are a helpful assistant. Answer questions with:
- SHORT: 1-2 sentences maximum
- DIRECT: Answer immediately, no preamble
- INFORMATIVE: Include the key information

{context_str}User Question: {user_query}

Answer:"""

    # Log the final prompt being sent to LLM for debugging
    print(f"\n[Agent {agent_id}] === RAG RETRIEVAL ===")
    if context_docs:
        print(f"Retrieved {len(context_docs)} context message(s):")
        for i, doc in enumerate(context_docs, 1):
            print(f"  {i}. {doc[:100]}...")
    else:
        print("No context retrieved (no relevant history)")
    print(f"[Agent {agent_id}] === PROMPT BEING SENT TO LLM ===")
    print(f"{enhanced_prompt}")
    print(f"[Agent {agent_id}] === END PROMPT ===\n")

    return enhanced_prompt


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

        Current logic (for POC): Only respond to messages with question marks
        Future: Can add sophisticated filtering:
        - Only if bot is mentioned
        - Only in specific rooms
        - Sentiment analysis
        - Based on agent personality/config
        """
        content = message.get('content', '').strip()
        # Check if message contains a question mark
        return '?' in content

    async def process_messages(self):
        """Process all pending messages for this agent"""
        try:
            # Get unprocessed messages for THIS agent
            # NOTE: Agent processes ALL messages (frontend + platform)
            # Platform adapters won't send new messages when agent is stopped anyway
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

                # Embed the message immediately (for RAG context)
                # Embed ALL messages, not just ones we respond to
                await store_message_embedding(
                    self.db_conn,
                    self.agent_id,
                    content,
                    source="user_message"
                )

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

    async def embed_adapter_history(self, adapter_id: int):
        """Embed all historical messages from a specific adapter (called once after history load)"""
        try:
            # Find all messages from this adapter that haven't been embedded yet
            with self.db_conn.cursor() as cur:
                cur.execute("""
                    SELECT im.id, im.content
                    FROM incoming_messages im
                    WHERE im.agent_id = %s AND im.adapter_id = %s
                    AND NOT EXISTS (
                        SELECT 1 FROM documents d
                        WHERE d.agent_id = %s
                        AND d.content = im.content
                    )
                    ORDER BY im.created_at ASC
                """, (self.agent_id, adapter_id, self.agent_id))

                messages = cur.fetchall()

            if messages:
                print(f"[Agent {self.agent_id}] Embedding {len(messages)} historical messages from adapter {adapter_id}...")

                for _, content in messages:
                    await store_message_embedding(
                        self.db_conn,
                        self.agent_id,
                        content,
                        source="historical_message"
                    )

                print(f"[Agent {self.agent_id}] ✓ Embedded {len(messages)} historical messages for RAG")

        except Exception as e:
            print(f"[Agent {self.agent_id}] Error embedding adapter history: {e}")
            self.db_conn.rollback()
            traceback.print_exc()

    async def generate_response(self, message: dict):
        """Call LLM and create outgoing message (with RAG context)"""
        try:
            print(f"[Agent {self.agent_id}] Generating response for: {message['content'][:50]}...")

            # Retrieve relevant context using RAG
            enhanced_prompt = await enhance_prompt_with_rag(
                self.db_conn,
                self.agent_id,
                message['content']
            )

            # Call LLM with RAG-enhanced prompt
            llm_response = await self.call_llm(enhanced_prompt)
            reply_text = llm_response.get('choices', [{}])[0].get('text', 'Sorry, I could not generate a response.')

            print(f"[Agent {self.agent_id}] LLM replied: {reply_text[:100]}...")

            # Store embedding of outgoing message for RAG
            await store_message_embedding(
                self.db_conn,
                self.agent_id,
                reply_text.strip(),
                source="agent_response"
            )

            # Parse metadata if string
            metadata = message['metadata']
            if isinstance(metadata, str):
                metadata = json.loads(metadata)

            # Insert outgoing message
            with self.db_conn.cursor() as cur:
                # Check if this is a frontend adapter
                cur.execute("""
                    SELECT platform FROM adapters WHERE id = %s
                """, (message['adapter_id'],))
                adapter_row = cur.fetchone()
                is_frontend = adapter_row and adapter_row[0] == 'frontend'

                # Frontend messages are marked sent immediately (no sender worker needed)
                # Platform messages (Zulip) are marked unsent (sender worker sends them)
                cur.execute("""
                    INSERT INTO outgoing_messages
                    (adapter_id, agent_id, reply_to_message_id, content, room_id, metadata, sent)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                """, (
                    message['adapter_id'],
                    self.agent_id,
                    message['id'],
                    reply_text.strip(),
                    message['room_id'],
                    json.dumps(metadata),
                    is_frontend  # TRUE for frontend, FALSE for platform adapters
                ))
                self.db_conn.commit()

            print(f"[Agent {self.agent_id}] ✓ Response queued with RAG context")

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

        # Track which adapters we've already embedded history for
        # This ensures we only embed each adapter's history once
        embedded_adapters = set()

        while True:
            try:
                await self.process_messages()

                # Check for new adapters with unembedded history (processed=TRUE messages)
                # This runs once per adapter when history is first loaded
                with self.db_conn.cursor() as cur:
                    # Find adapters that have processed=TRUE messages but unembedded content
                    cur.execute("""
                        SELECT DISTINCT im.adapter_id
                        FROM incoming_messages im
                        WHERE im.agent_id = %s AND im.processed = TRUE
                        AND NOT EXISTS (
                            SELECT 1 FROM documents d
                            WHERE d.agent_id = %s AND d.content = im.content
                        )
                    """, (self.agent_id, self.agent_id))

                    adapters_with_history = {row[0] for row in cur.fetchall()}

                # Embed history for any new adapters
                for adapter_id in adapters_with_history - embedded_adapters:
                    await self.embed_adapter_history(adapter_id)
                    embedded_adapters.add(adapter_id)

                await asyncio.sleep(1)
            except Exception as e:
                print(f"[Agent {self.agent_id}] Loop error: {e}")
                traceback.print_exc()
                await asyncio.sleep(5)
