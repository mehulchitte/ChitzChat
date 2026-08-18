const socket = io();
let me = null;
let current = null;
let conversations = [];
let activePanel = "chats";
let activeFilter = "all";
let contacts = [];
const $ = id => document.getElementById(id);

async function api(url, opt = {}) {
  const options = { ...opt, headers: { "Content-Type": "application/json", ...(opt.headers || {}) } };
  const r = await fetch(url, options);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || "Something went wrong");
  return data;
}

async function boot() {
  try {
    me = await api("/api/me");
    $("myName").textContent = me.name;
    $("myUsername").textContent = me.username;
    $("myAvatar").textContent = me.avatar || "🙂";
    await loadConversations();
    setupNavigation();
    setupSearch();
    setupTabs();
    setupPeopleSearch();
  } catch (err) {
    console.error(err);
    location.href = "/login";
  }
}

async function loadConversations() {
  conversations = await api("/api/conversations");
  renderConversations();
}

function setupNavigation() {
  document.querySelectorAll(".nav[data-panel]").forEach(btn => {
    btn.addEventListener("click", () => switchPanel(btn.dataset.panel));
  });
}

async function switchPanel(panel) {
  activePanel = panel;
  document.querySelectorAll(".nav").forEach(n => n.classList.toggle("active", n.dataset.panel === panel));
  const title = $("listTitle");
  const newBtn = $("newChatBtn");
  const tabs = $("chatTabs");
  title.textContent = panel === "contacts" ? "Contacts" : panel === "calls" ? "Calls" : panel === "saved" ? "Saved Messages" : panel === "settings" ? "Settings" : "Messages";
  newBtn.style.display = panel === "chats" ? "block" : "none";
  tabs.style.display = panel === "chats" ? "flex" : "none";

  if (panel === "contacts") {
    await loadContacts($("searchUsers").value.trim());
  } else if (panel === "chats") {
    renderConversations();
  } else {
    renderUtilityPanel(panel);
  }
}

function setupSearch() {
  let timer;
  $("searchUsers").addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      const q = $("searchUsers").value.trim();
      if (activePanel === "contacts") {
        await loadContacts(q);
      } else if (activePanel === "chats") {
        renderConversations(q);
      }
    }, 150);
  });
}

function setupTabs() {
  document.querySelectorAll("#chatTabs button").forEach(btn => {
    btn.addEventListener("click", () => {
      activeFilter = btn.dataset.filter;
      document.querySelectorAll("#chatTabs button").forEach(b => b.classList.remove("active"));
      btn.classList.add("active");
      renderConversations($("searchUsers").value.trim());
    });
  });
}

function setupPeopleSearch() {
  let timer;
  $("peopleSearch").addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(searchPeople, 150);
  });
}

function renderConversations(query = "") {
  const box = $("conversationList");
  if (activePanel !== "chats") return;
  let list = [...conversations];
  if (activeFilter === "groups") list = list.filter(c => c.kind === "group");
  if (activeFilter === "unread") list = []; // unread state is not persisted yet
  if (query) {
    const q = query.toLowerCase();
    list = list.filter(c => `${c.name} ${c.username || ""} ${c.last?.body || ""}`.toLowerCase().includes(q));
  }
  list.sort((a, b) => (b.last?.id || 0) - (a.last?.id || 0));
  box.innerHTML = list.map(c => `
    <div class="chat-item ${current?.id === c.id ? "active" : ""}" onclick="openConversation(${c.id})">
      <div class="avatar">${esc(c.avatar || "💬")}</div>
      <div class="txt">
        <div><b>${esc(c.name)}</b> <span class="time">${formatTime(c.last?.created_at)}</span></div>
        <p>${esc(c.kind === "direct" ? `@${c.username || ""}` : (c.last?.body || "Start a group conversation"))}</p>
      </div>
      ${c.kind === "direct" && c.online ? '<span class="online-dot"></span>' : ''}
    </div>`).join("") || `<div class="empty-state"><div>◈</div><p>${query ? "No chats match your search." : activeFilter === "groups" ? "No groups yet." : "No conversations yet."}</p><button class="primary" onclick="openNewChat()">Find a User</button></div>`;
}

async function openConversation(cid) {
  const c = conversations.find(x => x.id === cid);
  if (!c) return;
  if (current && current.id !== cid) socket.emit("leave_conversation", { conversation_id: current.id });
  current = c;
  document.querySelector(".app").classList.add("chat-open");
  $("peerName").textContent = c.name;
  $("peerUsername").textContent = c.kind === "direct" && c.username ? `@${c.username}` : "";
  $("peerStatus").textContent = c.kind === "group" ? `${c.members.length} members` : (c.online ? "Online" : "Offline");
  $("peerAvatar").textContent = c.avatar || "💬";
  $("infoName").textContent = c.name;
  $("infoAvatar").textContent = c.avatar || "💬";
  $("infoStatus").textContent = c.kind === "group" ? `${c.members.length} members` : (c.online ? "Online" : "Offline");
  $("infoAbout").textContent = c.kind === "group" ? "ChitChat group conversation" : `@${c.username || "user"}`;
  renderMembers(c);
  $("messageInput").disabled = false;
  $("sendBtn").disabled = false;
  $("typing").textContent = "";
  socket.emit("join_conversation", { conversation_id: cid });
  try {
    const msgs = await api(`/api/conversations/${cid}/messages`);
    renderMessages(msgs);
  } catch (err) {
    console.error(err);
  }
  renderConversations($("searchUsers").value.trim());
  $("messageInput").focus();
}

function renderMembers(c) {
  const box = $("memberList");
  box.innerHTML = c.members.map(m => `<div class="member-row"><span>${esc(m.avatar || "🙂")}</span><div><b>${esc(m.name)}</b><small>@${esc(m.username || "")}</small></div>${m.id === c.owner_id ? '<em>Owner</em>' : ''}</div>`).join("");
}

function renderMessages(msgs) {
  const box = $("messages");
  box.innerHTML = "";
  if (!msgs.length) {
    box.innerHTML = `<div class="empty-chat"><div>💬</div><b>Start the conversation</b><span>Press Enter to send your first message.</span></div>`;
    return;
  }
  msgs.forEach(addMessage);
}

function addMessage(m) {
  const box = $("messages");
  const empty = box.querySelector(".empty-chat");
  if (empty) empty.remove();
  const mine = m.sender_id === me.id;
  const el = document.createElement("div");
  el.className = "message " + (mine ? "mine" : "");
  el.innerHTML = `${mine ? "" : `<div class="avatar">${esc(m.avatar || "🙂")}</div>`}<div class="bubble">${esc(m.body)}<small>${formatTime(m.created_at)} ${mine ? "✓✓" : ""}</small></div>`;
  box.appendChild(el);
  box.scrollTop = box.scrollHeight;
}

$("composer").addEventListener("submit", e => {
  e.preventDefault();
  send();
});

$("messageInput").addEventListener("keydown", e => {
  // Enter sends. Shift+Enter also sends because this is a single-line composer.
  if (e.key === "Enter") {
    e.preventDefault();
    send();
  }
});

$("messageInput").addEventListener("input", () => {
  if (current) socket.emit("typing", { conversation_id: current.id, typing: $("messageInput").value.length > 0 });
});

function send() {
  const input = $("messageInput");
  const body = input.value.trim();
  if (!body || !current) return;
  socket.emit("send_message", { conversation_id: current.id, body });
  input.value = "";
  socket.emit("typing", { conversation_id: current.id, typing: false });
  input.focus();
}

socket.on("new_message", m => {
  const c = conversations.find(x => x.id === current?.id || x.id === m.conversation_id);
  if (current && current.id === m.conversation_id) addMessage(m);
  if (c) c.last = m;
  renderConversations($("searchUsers").value.trim());
});

socket.on("typing", d => {
  $("typing").textContent = d.typing ? `${d.name} is typing...` : "";
  if (d.typing) setTimeout(() => { $("typing").textContent = ""; }, 1600);
});

socket.on("presence", d => {
  conversations.forEach(c => {
    if (c.kind === "direct" && c.members.some(m => m.id === d.user_id)) c.online = d.online;
  });
  if (current?.kind === "direct" && current.members.some(m => m.id === d.user_id)) {
    current.online = d.online;
    $("peerStatus").textContent = d.online ? "Online" : "Offline";
    $("infoStatus").textContent = d.online ? "Online" : "Offline";
  }
  if (activePanel === "chats") renderConversations($("searchUsers").value.trim());
  if (activePanel === "contacts") renderContacts(contacts);
});

socket.on("conversation_available", async data => {
  const p = data.conversation;
  const i = conversations.findIndex(c => c.id === p.id);
  if (i >= 0) conversations[i] = p;
  else conversations.push(p);
  if (activePanel === "chats") renderConversations($("searchUsers").value.trim());
});

socket.on("conversation_updated", p => {
  const i = conversations.findIndex(x => x.id === p.id);
  if (i >= 0) conversations[i] = p;
  else conversations.push(p);
  renderConversations($("searchUsers").value.trim());
  if (current?.id === p.id) {
    current = p;
    renderMembers(p);
    $("peerStatus").textContent = p.kind === "group" ? `${p.members.length} members` : (p.online ? "Online" : "Offline");
  }
});

async function openNewChat() {
  $("newModal").classList.remove("hidden");
  $("peopleSearch").value = "";
  await searchPeople();
  $("peopleSearch").focus();
}

async function searchPeople() {
  const q = $("peopleSearch").value.trim();
  const box = $("people");
  try {
    const arr = await api("/api/users?q=" + encodeURIComponent(q));
    box.innerHTML = arr.map(u => `
      <div class="person user-result">
        <div class="avatar">${esc(u.avatar || "🙂")}</div>
        <div class="person-main"><b>${esc(u.name)}</b><small>@${esc(u.username)}</small><small>${esc(u.email)}</small></div>
        <span class="presence-pill ${u.online ? "online" : ""}">${u.online ? "Online" : "Offline"}</span>
        <button onclick="startDirect(${u.id})">Chat</button>
      </div>`).join("") || "<p class='muted'>No registered users found.</p>";
  } catch (err) {
    box.innerHTML = `<p class="muted">${esc(err.message)}</p>`;
  }
}

async function startDirect(id) {
  try {
    const c = await api("/api/direct", { method: "POST", body: JSON.stringify({ user_id: id }) });
    closeModal("newModal");
    const i = conversations.findIndex(x => x.id === c.id);
    if (i >= 0) conversations[i] = c;
    else conversations.push(c);
    activePanel = "chats";
    document.querySelectorAll(".nav").forEach(n => n.classList.toggle("active", n.dataset.panel === "chats"));
    $("listTitle").textContent = "Messages";
    $("newChatBtn").style.display = "block";
    $("chatTabs").style.display = "flex";
    await openConversation(c.id);
  } catch (err) {
    alert(err.message);
  }
}

async function openGroupModal() {
  $("groupModal").classList.remove("hidden");
  try {
    const arr = await api("/api/users");
    $("groupPeople").innerHTML = arr.map(u => `
      <label class="person">
        <div class="avatar">${esc(u.avatar || "🙂")}</div>
        <div class="person-main"><b>${esc(u.name)}</b><small>@${esc(u.username)}</small></div>
        <span class="presence-pill ${u.online ? "online" : ""}">${u.online ? "Online" : "Offline"}</span>
        <input type="checkbox" value="${u.id}">
      </label>`).join("") || "<p class='muted'>No other registered users yet.</p>";
  } catch (err) {
    alert(err.message);
  }
}

async function createGroup() {
  const name = $("groupName").value.trim();
  const members = [...document.querySelectorAll("#groupPeople input:checked")].map(x => x.value);
  if (!name) return alert("Enter a group name.");
  if (!members.length) return alert("Select at least one member.");
  try {
    const c = await api("/api/groups", { method: "POST", body: JSON.stringify({ name, members }) });
    closeModal("groupModal");
    $("groupName").value = "";
    conversations.push(c);
    renderConversations();
    await openConversation(c.id);
  } catch (err) {
    alert(err.message);
  }
}

async function loadContacts(q = "") {
  try {
    contacts = await api("/api/users?q=" + encodeURIComponent(q));
    renderContacts(contacts);
  } catch (err) {
    $("conversationList").innerHTML = `<p class="muted">${esc(err.message)}</p>`;
  }
}

function renderContacts(arr) {
  if (activePanel !== "contacts") return;
  $("conversationList").innerHTML = arr.map(u => `
    <div class="contact-card">
      <div class="avatar">${esc(u.avatar || "🙂")}</div>
      <div class="contact-main"><b>${esc(u.name)}</b><strong>@${esc(u.username)}</strong><small>${esc(u.email)}</small><span class="contact-status ${u.online ? "online" : ""}">${u.online ? "● Online" : "○ Offline"}</span></div>
      <button class="chat-now" onclick="startDirect(${u.id})">Message</button>
    </div>`).join("") || `<div class="empty-state"><div>♧</div><p>No registered users found.</p><button class="primary" onclick="openNewChat()">Find a User</button></div>`;
}

function renderUtilityPanel(panel) {
  const content = {
    calls: `<div class="empty-state"><div>☎</div><h3>No calls yet</h3><p>Audio/video call history will appear here.</p></div>`,
    saved: `<div class="empty-state"><div>▱</div><h3>Saved Messages</h3><p>Save important messages here in a future update.</p></div>`,
    settings: `<div class="settings-card"><h3>Account</h3><p><b>${esc(me.name)}</b></p><p>@${esc(me.username)}</p><p>${esc(me.email)}</p><hr><h3>Chat</h3><p>Real-time messaging: <span class="ok">Connected</span></p><p>Enter key: <span class="ok">Send enabled</span></p></div>`
  };
  $("conversationList").innerHTML = content[panel] || "";
}

function focusCurrentChat() {
  if (current) $("messageInput").focus();
}

function closeModal(id) { $(id).classList.add("hidden"); }
function showInfo() { $("infoPanel").style.display = "block"; }
function closeInfo() { $("infoPanel").style.display = "none"; }
function mobileBack() { document.querySelector(".app").classList.remove("chat-open"); }
function fakeCall(type) { alert(type + " call UI is ready to connect to WebRTC."); }
function logout() { location.href = "/logout"; }
function formatTime(value) {
  if (!value) return "";
  const d = new Date(value.replace(" ", "T") + (value.endsWith("Z") ? "" : "Z"));
  if (Number.isNaN(d.getTime())) return value;
  return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}
function esc(s) { return String(s ?? "").replace(/[&<>"']/g, m => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[m])); }

boot();
