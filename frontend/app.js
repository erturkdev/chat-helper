// ============= Configuration =============
const API_BASE_URL = '/api';
let authToken = null;
let agentId = null;
let userId = null;
let messageIntervalId = null;
let lastPolledTimestamp = null;  // Track backend timestamp for incremental loading (from server only)
let currentQuestionId = null;  // Track the last question sent for Q&A display

// ============= Auth Functions =============
function switchForm() {
    const loginForm = document.getElementById('loginForm');
    const registerForm = document.getElementById('registerForm');
    if (loginForm) loginForm.classList.toggle('active');
    if (registerForm) registerForm.classList.toggle('active');
}

async function handleLogin(e) {
    e.preventDefault();
    const username = document.getElementById('loginUsername').value;
    const password = document.getElementById('loginPassword').value;

    try {
        const response = await fetch(`${API_BASE_URL}/auth/login`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ username, password })
        });

        const data = await response.json();
        if (!response.ok) throw new Error(data.detail || 'Login failed');

        authToken = data.token;
        userId = data.user_id;
        localStorage.setItem('authToken', authToken);
        localStorage.setItem('userId', userId);

        window.location.href = 'dashboard.html';
    } catch (error) {
        showError(error.message);
    }
}

async function handleRegister(e) {
    e.preventDefault();
    const username = document.getElementById('regUsername').value;
    const password = document.getElementById('regPassword').value;

    try {
        const response = await fetch(`${API_BASE_URL}/auth/register`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ username, password })
        });

        const data = await response.json();
        if (!response.ok) throw new Error(data.detail || 'Registration failed');

        authToken = data.token;
        userId = data.user_id;
        localStorage.setItem('authToken', authToken);
        localStorage.setItem('userId', userId);

        window.location.href = 'dashboard.html';
    } catch (error) {
        showError(error.message);
    }
}

function showError(message) {
    const errorDiv = document.getElementById('errorMessage');
    errorDiv.textContent = message;
    errorDiv.classList.add('show');
}

function logout() {
    if (messageIntervalId) clearInterval(messageIntervalId);
    localStorage.removeItem('authToken');
    localStorage.removeItem('userId');
    window.location.href = 'index.html';
}

// ============= Dashboard Functions =============
async function initDashboard() {
    authToken = localStorage.getItem('authToken');
    userId = localStorage.getItem('userId');

    if (!authToken) {
        window.location.href = 'index.html';
        return;
    }

    // Setup event listeners
    document.getElementById('logoutBtn').addEventListener('click', logout);
    document.getElementById('startBtn').addEventListener('click', startAgent);
    document.getElementById('stopBtn').addEventListener('click', stopAgent);
    document.getElementById('qaForm').addEventListener('submit', sendQuestion);
    document.getElementById('addAdapterBtn').addEventListener('click', openAdapterModal);
    document.getElementById('platformSelect').addEventListener('change', showPlatformCredentials);


    // Load initial data
    await loadAgent();

    // Initialize lastPolledTimestamp to current max (skip history on frontend)
    // All timestamps from backend only - no frontend time used
    await initializeLastPolledTimestamp();

    // Poll for new messages every 2 seconds (will only get messages after this point)
    messageIntervalId = setInterval(loadMessages, 2000);
}

async function loadAgent() {
    try {
        const response = await fetch(`${API_BASE_URL}/agents`, {
            headers: { 'Authorization': `Bearer ${authToken}` }
        });

        if (!response.ok) throw new Error('Failed to load agent');

        const data = await response.json();
        if (data.agents.length === 0) {
            // Create agent automatically
            await createAgent();
        } else {
            displayAgent(data.agents[0]);
        }
    } catch (error) {
        console.error('Error loading agent:', error);
    }
}

async function createAgent() {
    try {
        const response = await fetch(`${API_BASE_URL}/agents`, {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'Authorization': `Bearer ${authToken}`
            },
            body: JSON.stringify({ agent_name: 'Chat Helper Agent' })
        });

        if (!response.ok) throw new Error('Failed to create agent');

        const data = await response.json();
        displayAgent(data);
    } catch (error) {
        console.error('Error creating agent:', error);
    }
}

function displayAgent(agent) {
    agentId = agent.id;

    // Enable/disable buttons based on adapter state
    document.getElementById('startBtn').disabled = agent.state === 'running';
    document.getElementById('stopBtn').disabled = agent.state === 'stopped';

    // Load adapters for this agent
    loadAdapters(agent.id);
}

async function startAgent() {
    try {
        const response = await fetch(`${API_BASE_URL}/agents/${agentId}/start`, {
            method: 'PUT',
            headers: { 'Authorization': `Bearer ${authToken}` }
        });

        if (!response.ok) throw new Error('Failed to start agent');

        await loadAgent();
    } catch (error) {
        console.error('Error starting agent:', error);
    }
}

async function stopAgent() {
    try {
        const response = await fetch(`${API_BASE_URL}/agents/${agentId}/stop`, {
            method: 'PUT',
            headers: { 'Authorization': `Bearer ${authToken}` }
        });

        if (!response.ok) throw new Error('Failed to stop agent');

        await loadAgent();
    } catch (error) {
        console.error('Error stopping agent:', error);
    }
}

async function initializeLastPolledTimestamp() {
    if (!agentId) return;

    try {
        // Fetch latest message timestamp to establish baseline
        const response = await fetch(`${API_BASE_URL}/agents/${agentId}/messages`, {
            headers: { 'Authorization': `Bearer ${authToken}` }
        });

        if (!response.ok) return;

        const data = await response.json();

        // Backend always returns latest_timestamp (either from latest message or current time)
        // This ensures history loaded later won't be fetched
        if (data.latest_timestamp) {
            lastPolledTimestamp = data.latest_timestamp;
        }

        // Don't display messages during initialization - only set timestamp
        // This prevents duplicate message display when sendQuestion reinitializes
    } catch (error) {
        console.error('Error initializing timestamp:', error);
    }
}

async function loadMessages() {
    if (!agentId) return;

    try {
        // Use 'since' parameter with backend timestamp to only get new messages
        const url = new URL(`${API_BASE_URL}/agents/${agentId}/messages`, window.location.origin);

        if (lastPolledTimestamp) {
            url.searchParams.append('since', lastPolledTimestamp);
        }

        const response = await fetch(url.toString(), {
            headers: { 'Authorization': `Bearer ${authToken}` }
        });

        if (!response.ok) throw new Error('Failed to load messages');

        const data = await response.json();
        if (data.messages.length > 0) {
            // Separate messages: responses to current question vs history
            const qaResponses = [];
            const historyMessages = [];

            for (const msg of data.messages) {
                // If this is an outgoing message and we have a pending question, treat it as a Q&A response
                if (msg.type === 'outgoing' && currentQuestionId !== null) {
                    qaResponses.push(msg);
                } else if (msg.type === 'incoming' && msg.sender.startsWith('user_')) {
                    // Skip incoming messages from frontend (Ask Question area) - they're only for Q&A
                    // Only show messages from actual adapters (Zulip, etc)
                    continue;
                } else {
                    // Add to history (messages from adapters like Zulip)
                    historyMessages.push(msg);
                }
            }

            // Display Q&A responses in the Q&A area
            if (qaResponses.length > 0) {
                displayAnswer(qaResponses[qaResponses.length - 1].content);
                currentQuestionId = null; // Clear the pending question
            }

            // Display history messages
            if (historyMessages.length > 0) {
                displayMessages(historyMessages);
            }

            // Update lastPolledTimestamp to the latest message's created_at (backend time)
            lastPolledTimestamp = data.messages[data.messages.length - 1].created_at;
        }
    } catch (error) {
        console.error('Error loading messages:', error);
    }
}

function displayAnswer(answerText) {
    const answerDiv = document.getElementById('currentAnswer');
    if (answerDiv) {
        answerDiv.innerHTML = `Agent: ${escapeHtml(stripHtmlTags(answerText))}`;
        answerDiv.style.fontStyle = 'normal';
    }
}

function displayMessages(messages) {
    const container = document.getElementById('messagesContainer');

    // If this is the first time (no messages shown), clear the "loading" message
    if (container.innerHTML.includes('message-loading') || container.innerHTML.includes('No messages yet')) {
        container.innerHTML = '';
    }

    // Append new messages (don't replace existing ones)
    const newMessagesHtml = messages.map(msg => `
        <div class="message ${msg.type}">
            <div class="message-header">${msg.sender}</div>
            <div class="message-content">${escapeHtml(stripHtmlTags(msg.content))}</div>
            <div class="message-time">${formatTime(msg.created_at)}</div>
        </div>
    `).join('');

    container.innerHTML += newMessagesHtml;

    // Scroll to bottom
    container.scrollTop = container.scrollHeight;
}

async function sendQuestion(e) {
    e.preventDefault();
    const input = document.getElementById('qaInput');
    const content = input.value.trim();

    if (!content) return;

    try {
        // Send question to backend
        const response = await fetch(`${API_BASE_URL}/agents/${agentId}/ask`, {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'Authorization': `Bearer ${authToken}`
            },
            body: JSON.stringify({ content })
        });

        if (!response.ok) throw new Error('Failed to send message');

        const data = await response.json();
        currentQuestionId = data.message_id;

        // Display the question in Q&A area
        displayQuestion(content);

        // Clear input
        input.value = '';

        // Don't reinitialize timestamp - let normal polling handle the response
        // Reinitializing would skip any messages from adapters that came in between
    } catch (error) {
        console.error('Error sending question:', error);
    }
}

function displayQuestion(questionText) {
    const qaDisplay = document.getElementById('qaDisplay');

    // Clear placeholder if it exists
    if (qaDisplay.innerHTML.includes('qa-placeholder')) {
        qaDisplay.innerHTML = '';
    }

    // Create Q&A item
    const qaItem = document.createElement('div');
    qaItem.className = 'qa-item';
    qaItem.innerHTML = `
        <div class="qa-question">You: ${escapeHtml(questionText)}</div>
        <div class="qa-answer" id="currentAnswer">Waiting for response...</div>
    `;

    // Replace content with new question
    qaDisplay.innerHTML = '';
    qaDisplay.appendChild(qaItem);
}

// ============= Adapter Functions =============
async function loadAdapters(agent_id) {
    try {
        const response = await fetch(`${API_BASE_URL}/agents/${agent_id}/adapters`, {
            headers: { 'Authorization': `Bearer ${authToken}` }
        });

        if (!response.ok) {
            console.error('Failed to load adapters');
            return;
        }

        const data = await response.json();
        displayAdapters(data.adapters || []);
    } catch (error) {
        console.error('Error loading adapters:', error);
    }
}

function displayAdapters(adapters) {
    const container = document.getElementById('adaptersList');

    // Filter out frontend adapter (it's default/internal)
    const platformAdapters = adapters.filter(a => a.platform !== 'frontend');

    if (platformAdapters.length === 0) {
        container.innerHTML = '<p class="empty-text">No adapters added</p>';
        return;
    }

    container.innerHTML = platformAdapters.map(adapter => `
        <div class="adapter-item">
            <div class="adapter-item-content">
                <div class="adapter-item-platform">${adapter.platform.toUpperCase()}</div>
                <div class="adapter-item-state">State: ${adapter.state}</div>
            </div>
            <div class="adapter-item-buttons">
                <button class="adapter-delete-btn" onclick="deleteAdapter(${adapter.id})" title="Delete adapter">×</button>
            </div>
        </div>
    `).join('');
}

function openAdapterModal() {
    document.getElementById('adapterModal').classList.add('show');
}

function closeAdapterModal() {
    document.getElementById('adapterModal').classList.remove('show');
    document.getElementById('platformSelect').value = '';
    document.getElementById('zulipCredsInput').value = '';
    document.getElementById('zulipCredentials').style.display = 'none';
}

function showPlatformCredentials() {
    const platform = document.getElementById('platformSelect').value;
    document.getElementById('zulipCredentials').style.display = platform === 'zulip' ? 'block' : 'none';
}

function parseZulipCredentials(text) {
    /**
     * Parse Zulip .zuliprc format to JSON
     * Input format:
     *   [api]
     *   email=bot@example.com
     *   key=abc123
     *   site=https://example.zulipchat.com
     */
    const credentials = {};
    const lines = text.split('\n');

    for (const line of lines) {
        const trimmed = line.trim();
        if (!trimmed || trimmed.startsWith('[') || trimmed.startsWith('#')) {
            continue; // Skip section headers and comments
        }

        const [key, value] = trimmed.split('=');
        if (key && value) {
            const cleanKey = key.trim();
            const cleanValue = value.trim();

            // Map 'key' to 'api_key' for the API
            if (cleanKey === 'key') {
                credentials['api_key'] = cleanValue;
            } else {
                credentials[cleanKey] = cleanValue;
            }
        }
    }

    return credentials;
}

async function saveAdapter() {
    const platform = document.getElementById('platformSelect').value;

    if (!platform) {
        alert('Please select a platform');
        return;
    }

    let credentials = {};

    try {
        if (platform === 'zulip') {
            const credsText = document.getElementById('zulipCredsInput').value;
            if (!credsText.trim()) {
                alert('Please enter Zulip credentials');
                return;
            }
            credentials = parseZulipCredentials(credsText);

            // Validate required fields
            if (!credentials.email || !credentials.api_key || !credentials.site) {
                alert('Missing required fields. Please provide: email, key, and site');
                return;
            }
        }
    } catch (error) {
        alert('Invalid credentials format: ' + error.message);
        return;
    }

    try {
        const response = await fetch(`${API_BASE_URL}/agents/${agentId}/adapters`, {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'Authorization': `Bearer ${authToken}`
            },
            body: JSON.stringify({
                platform: platform,
                credentials: credentials
            })
        });

        if (!response.ok) {
            const error = await response.json();
            alert('Failed to add adapter: ' + (error.detail || 'Unknown error'));
            return;
        }

        closeAdapterModal();
        await loadAdapters(agentId);
    } catch (error) {
        console.error('Error adding adapter:', error);
        alert('Error adding adapter: ' + error.message);
    }
}

async function deleteAdapter(adapterId) {
    if (!confirm('Are you sure you want to delete this adapter and its credentials?')) {
        return;
    }

    try {
        const response = await fetch(`${API_BASE_URL}/agents/${agentId}/adapters/${adapterId}`, {
            method: 'DELETE',
            headers: {
                'Authorization': `Bearer ${authToken}`
            }
        });

        if (!response.ok) {
            const error = await response.json();
            alert('Failed to delete adapter: ' + (error.detail || 'Unknown error'));
            return;
        }

        // Reload adapters list
        await loadAdapters(agentId);
    } catch (error) {
        console.error('Error deleting adapter:', error);
        alert('Error deleting adapter: ' + error.message);
    }
}

// ============= Utility Functions =============
function stripHtmlTags(html) {
    /**
     * Strip HTML tags and decode HTML entities
     * Handles content from platforms like Zulip that include <p>, <br>, etc.
     */
    if (!html) return '';

    // Create a temporary element to parse HTML
    const temp = document.createElement('div');
    temp.innerHTML = html;

    // Get text content (removes all tags)
    let text = temp.textContent || temp.innerText || '';

    // Clean up excessive whitespace
    text = text.replace(/\s+/g, ' ').trim();

    return text;
}

function escapeHtml(text) {
    const div = document.createElement('div');
    div.textContent = text;
    return div.innerHTML;
}

function formatTime(datetime) {
    const date = new Date(datetime);
    return date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}

// ============= Event Listeners =============
if (document.getElementById('loginSubmit')) {
    document.getElementById('loginSubmit').addEventListener('submit', handleLogin);
}

if (document.getElementById('registerSubmit')) {
    document.getElementById('registerSubmit').addEventListener('submit', handleRegister);
}

// Initialize dashboard if on dashboard page
if (document.getElementById('messagesContainer')) {
    initDashboard();
}
