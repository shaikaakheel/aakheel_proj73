const $ = (id) => document.getElementById(id);
let token = "";
let myName = "";
let activeUser = "";
let lastMessageId = 0;
let pollTimer = null;
let toastTimer = null;

async function api(path, body) {
  const response = await fetch(path, {
    method: body ? "POST" : "GET",
    headers: body ? {"Content-Type": "application/json"} : {},
    body: body ? JSON.stringify(body) : undefined,
    cache: "no-store"
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `Request failed (${response.status})`);
  return data;
}

function showToast(message) {
  $("toast").textContent = message;
  $("toast").classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $("toast").classList.remove("show"), 2600);
}

function initials(name) {
  return (name || "?").trim().slice(0, 1).toUpperCase();
}

$("login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  $("login-error").textContent = "";
  const button = event.currentTarget.querySelector("button");
  button.disabled = true;
  try {
    const result = await api("/api/join", {name: $("display-name").value});
    token = result.token;
    myName = result.name;
    $("my-name").textContent = myName;
    $("my-avatar").textContent = initials(myName);
    $("login-screen").classList.add("hidden");
    $("chat-screen").classList.remove("hidden");
    await refreshUsers();
    poll();
    pollTimer = setInterval(poll, 900);
  } catch (error) {
    $("login-error").textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

function renderUsers(users) {
  const others = users.filter(user => user.name.toLowerCase() !== myName.toLowerCase());
  $("online-count").textContent = users.length;
  const list = $("users-list");
  list.replaceChildren();
  if (!others.length) {
    const empty = document.createElement("p");
    empty.className = "muted empty-users";
    empty.textContent = "No one else is online yet.";
    list.append(empty);
    return;
  }
  for (const user of others) {
    const row = document.createElement("div");
    row.className = "user-row" + (activeUser.toLowerCase() === user.name.toLowerCase() ? " active" : "");
    const avatar = document.createElement("div");
    avatar.className = "user-avatar";
    avatar.textContent = initials(user.name);
    const details = document.createElement("div");
    details.className = "user-details";
    const name = document.createElement("b");
    name.textContent = user.name;
    const status = document.createElement("small");
    status.textContent = "● Online";
    details.append(name, status);
    const button = document.createElement("button");
    button.className = "chat-user";
    button.textContent = "Chat";
    button.addEventListener("click", () => openChat(user.name));
    row.append(avatar, details, button);
    row.addEventListener("click", (event) => {
      if (event.target !== button) openChat(user.name);
    });
    list.append(row);
  }
}

async function refreshUsers() {
  const result = await api("/api/users");
  renderUsers(result.users);
}

async function openChat(name) {
  activeUser = name;
  lastMessageId = 0;
  $("chat-title").textContent = name;
  $("chat-subtitle").textContent = "Private one-to-one conversation";
  $("peer-avatar").textContent = initials(name);
  $("message-input").disabled = false;
  $("message-input").placeholder = `Message ${name}...`;
  $("send-button").disabled = false;
  $("message-input").focus();
  $("messages").replaceChildren();
  const loading = document.createElement("div");
  loading.className = "welcome-state";
  loading.textContent = "Loading conversation...";
  $("messages").append(loading);
  renderUsers((await api("/api/users")).users);
  try {
    const result = await api("/api/history", {token, target: name});
    renderMessages(result.messages, true);
    if (!result.online) $("chat-subtitle").textContent = "Conversation history · user offline";
  } catch (error) {
    showToast(error.message);
  }
}

function renderMessages(messages, replace = false) {
  const container = $("messages");
  if (replace) container.replaceChildren();
  if (replace && messages.length === 0) {
    const empty = document.createElement("div");
    empty.className = "welcome-state";
    empty.innerHTML = '<div class="welcome-icon">✦</div><h2>Say hello.</h2><p>Your conversation starts here.</p>';
    container.append(empty);
    return;
  }
  for (const message of messages) {
    if (message.id <= lastMessageId) continue;
    const empty = container.querySelector(".welcome-state");
    if (empty) empty.remove();
    const row = document.createElement("div");
    const mine = message.from.toLowerCase() === myName.toLowerCase();
    row.className = "message-row" + (mine ? " mine" : "");
    const bubble = document.createElement("div");
    bubble.className = "bubble";
    const text = document.createElement("p");
    text.textContent = message.text;
    const time = document.createElement("time");
    time.textContent = `${mine ? "You" : message.from} · ${message.time}`;
    bubble.append(text, time);
    row.append(bubble);
    container.append(row);
    lastMessageId = Math.max(lastMessageId, message.id);
  }
  container.scrollTop = container.scrollHeight;
}

async function poll() {
  if (!token) return;
  try {
    const query = new URLSearchParams({token, since: String(lastMessageId), with: activeUser});
    const response = await fetch(`/api/poll?${query}`, {cache: "no-store"});
    const data = await response.json();
    if (response.status === 401) {
      showToast(data.error || "Session expired.");
      await leaveChat(false);
      return;
    }
    renderUsers(data.users || []);
    if (activeUser && data.messages?.length) renderMessages(data.messages);
  } catch (error) {
    // Brief network interruptions are retried by the next poll.
  }
}

$("compose-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const input = $("message-input");
  const text = input.value.trim();
  if (!text || !activeUser) return;
  $("send-button").disabled = true;
  try {
    await api("/api/send", {token, target: activeUser, text});
    input.value = "";
    $("char-count").textContent = "0/2000";
    await poll();
  } catch (error) {
    showToast(error.message);
  } finally {
    $("send-button").disabled = !activeUser;
    input.focus();
  }
});

$("message-input").addEventListener("input", () => {
  $("char-count").textContent = `${$("message-input").value.length}/2000`;
});

async function leaveChat(notify = true) {
  clearInterval(pollTimer);
  const oldToken = token;
  token = "";
  activeUser = "";
  if (oldToken && notify) {
    try { await api("/api/leave", {token: oldToken}); } catch (_) {}
  }
  $("chat-screen").classList.add("hidden");
  $("login-screen").classList.remove("hidden");
  $("message-input").disabled = true;
  $("send-button").disabled = true;
  $("messages").replaceChildren();
  $("chat-title").textContent = "Welcome to Chat";
  $("chat-subtitle").textContent = "Choose someone to start a conversation";
  if (notify) showToast("You left the chat.");
}
$("leave-button").addEventListener("click", () => leaveChat(true));
window.addEventListener("beforeunload", () => {
  if (token) navigator.sendBeacon("/api/leave", new Blob([JSON.stringify({token})], {type:"application/json"}));
});
