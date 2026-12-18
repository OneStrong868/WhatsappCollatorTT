const $ = (id) => document.getElementById(id);

const state = {
  joinedGroups: [],
  wizardIdx: 0,
  existingChats: [],
  selectedReceivers: [],
  collatorState: { actions: {}, lists: {}, rules: [] },
  activeStreamList: "",
  activeStreamGroupJids: new Set(),
  renderedStreamMsgIds: new Set(),
  callBuiltinReplies: [],
  callForwardReceivers: [],
  activePopupCallId: null,
  editingListName: "",
  editingAllGroups: [],
  editingCheckedJids: new Set(),
};

function authHeaders() {
  const token = $("adminTokenInput").value.trim();
  return token ? { Authorization: `Bearer ${token}` } : {};
}

async function api(path, options = {}) {
  const resp = await fetch(path, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      ...authHeaders(),
      ...(options.headers || {}),
    },
  });
  if (!resp.ok) {
    let msg = resp.statusText;
    try {
      const err = await resp.json();
      msg = err.detail || msg;
    } catch {}
    throw new Error(msg);
  }
  return resp.json();
}

function toast(msg) {
  const el = $("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  setTimeout(() => el.classList.add("hidden"), 3200);
}

// --- Tabs ---
document.querySelectorAll(".tab").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
    btn.classList.add("active");
    $(`tab-${btn.dataset.tab}`).classList.add("active");
  });
});

// --- Admin Token persistence ---
$("adminTokenInput").value = localStorage.getItem("agy_wa_admin_token") || "";
$("adminTokenInput").addEventListener("change", () => {
  localStorage.setItem("agy_wa_admin_token", $("adminTokenInput").value.trim());
  refreshAll();
});

// --- Status & SSE ---
function applyStatus(s) {
  const waPill = $("waStatusPill");
  waPill.textContent = `WhatsApp: ${s.state}`;
  waPill.className = "pill " + (s.state === "connected" ? "pill-ok" : s.state === "qr_ready" ? "pill-warn" : "pill-muted");

  $("bridgeStatusPill").textContent = `Bridge: ${s.bridge_enabled ? "on" : "off"}`;
  $("bridgeStatusPill").className = "pill " + (s.bridge_enabled ? "pill-ok" : "pill-muted");
  $("bridgeToggle").checked = Boolean(s.bridge_enabled);

  $("collatorStatusPill").textContent = `Collator: ${s.collator_enabled ? "on" : "off"}`;
  $("collatorStatusPill").className = "pill " + (s.collator_enabled ? "pill-ok" : "pill-muted");
  $("collatorToggle").checked = Boolean(s.collator_enabled);
  if ($("forwardMetadataToggle")) {
    $("forwardMetadataToggle").checked = Boolean(s.include_forward_metadata);
  }

  if (s.qr_data_url && s.state === "qr_ready") {
    $("qrImg").src = s.qr_data_url;
    $("qrBox").classList.remove("hidden");
  } else {
    $("qrBox").classList.add("hidden");
  }
}

function appendFeed(containerId, html) {
  const el = $(containerId);
  const row = document.createElement("div");
  row.className = "feed-entry";
  row.innerHTML = html;
  el.prepend(row);
  while (el.children.length > 50) el.removeChild(el.lastChild);
}

function startSSE() {
  const es = new EventSource("/api/events");
  es.addEventListener("status", (e) => applyStatus(JSON.parse(e.data).data || JSON.parse(e.data)));
  es.addEventListener("qr", (e) => {
    const payload = JSON.parse(e.data);
    const url = payload.data?.qr_data_url;
    if (url) {
      $("qrImg").src = url;
      $("qrBox").classList.remove("hidden");
    }
  });
  es.addEventListener("activity", (e) => {
    const p = JSON.parse(e.data);
    const d = p.data || {};
    appendFeed("activityFeed", `<strong>[${d.kind}]</strong> ${d.group || d.sender || ""}: ${escapeHtml(d.text || "")}`);
  });
  es.addEventListener("log", (e) => {
    const p = JSON.parse(e.data);
    const d = p.data || {};
    appendFeed("logFeed", `<span class="mono">[${d.level}]</span> ${escapeHtml(d.message || "")}`);
  });
  es.onopen = () => {
    syncActiveStream();
  };
  es.addEventListener("group_message", (e) => {
    const p = JSON.parse(e.data);
    const d = p.data || {};
    if (state.activeStreamGroupJids.has(d.group_jid)) {
      appendStreamMessage(d.group_name, d.sender, d.text, p.timestamp, d.msg_id, d.media_url, d.media_kind);
    }
    const activeTarget = getDirectTarget();
    if (activeTarget && activeTarget === d.group_jid) {
      appendDirectChatRow(`${d.sender}: ${d.text}`);
    }
  });
  es.addEventListener("direct_message", (e) => {
    const p = JSON.parse(e.data);
    const d = p.data || {};
    const activeTarget = getDirectTarget();
    if (activeTarget && activeTarget === d.chat_jid) {
      const who = d.is_from_me ? "Me" : d.sender;
      appendDirectChatRow(`${who}: ${d.text}`);
    }
  });
  es.addEventListener("call_offer", (e) => {
    const p = JSON.parse(e.data);
    if (p.data) showCallPopup(p.data);
    refreshCallConfig();
  });
  es.addEventListener("call_terminate", (e) => {
    const p = JSON.parse(e.data);
    const d = p.data || {};
    if (state.activePopupCallId && d.call_id === state.activePopupCallId) {
      $("callPopupStatus").textContent = d.reason || "Ended";
      $("callPopupStatus").className = "pill pill-muted";
    }
    refreshCallConfig();
  });
}

function escapeHtml(str) {
  return String(str).replace(/[&<>"']/g, (m) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[m]));
}

// --- Connection Controls ---
$("connectWaBtn").addEventListener("click", async () => {
  try {
    applyStatus(await api("/api/whatsapp/connect", { method: "POST" }));
    toast("Connecting to WhatsApp...");
  } catch (e) { toast(e.message); }
});

$("disconnectWaBtn").addEventListener("click", async () => {
  try {
    applyStatus(await api("/api/whatsapp/disconnect", { method: "POST" }));
    toast("Disconnected");
  } catch (e) { toast(e.message); }
});

$("bridgeToggle").addEventListener("change", async (e) => {
  applyStatus(await api("/api/local-bridge/toggle", { method: "POST", body: JSON.stringify({ enabled: e.target.checked }) }));
});

$("collatorToggle").addEventListener("change", async (e) => {
  applyStatus(await api("/api/collator/toggle", { method: "POST", body: JSON.stringify({ enabled: e.target.checked }) }));
});

$("forwardMetadataToggle").addEventListener("change", async (e) => {
  applyStatus(await api("/api/collator/forward-metadata", { method: "POST", body: JSON.stringify({ enabled: e.target.checked }) }));
});

// --- Collator: Lists & Wizard ---
async function refreshCollator() {
  state.collatorState = await api("/api/collator/state");
  renderLists();
  renderRuleBuilder();
  renderRules();
}

function renderLists() {
  const container = $("savedListsContainer");
  const lists = Object.values(state.collatorState.lists || {});
  container.innerHTML = lists.length ? "" : '<p class="muted">No group lists yet. Create one or load joined groups.</p>';

  const select = $("ruleListSelect");
  select.innerHTML = "";
  lists.forEach((gl) => {
    const opt = document.createElement("option");
    opt.value = gl.name;
    opt.textContent = `${gl.name} (${gl.groups.length})`;
    select.appendChild(opt);

    const card = document.createElement("div");
    card.className = "item-card";
    card.innerHTML = `
      <div class="item-card-head">
        <div class="btn-row" style="margin: 0;">
          <strong>${escapeHtml(gl.name)} (${gl.groups.length})</strong>
          <button class="btn btn-sm btn-secondary" data-edit-list="${escapeHtml(gl.name)}">Edit</button>
        </div>
        <button class="btn btn-sm btn-danger" data-del-list="${escapeHtml(gl.name)}">Delete List</button>
      </div>
      <div class="chips">
        ${gl.groups.map((g) => `<span class="chip">${escapeHtml(g.name)} <button data-rm-list="${escapeHtml(gl.name)}" data-rm-jid="${escapeHtml(g.jid)}">×</button></span>`).join("")}
      </div>
    `;
    container.appendChild(card);
  });

  container.querySelectorAll("[data-edit-list]").forEach((btn) => {
    btn.addEventListener("click", () => openEditListModal(btn.dataset.editList));
  });
  container.querySelectorAll("[data-del-list]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      await api(`/api/collator/lists/${encodeURIComponent(btn.dataset.delList)}`, { method: "DELETE" });
      refreshCollator();
    });
  });
  container.querySelectorAll("[data-rm-jid]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      await api(`/api/collator/lists/${encodeURIComponent(btn.dataset.rmList)}/groups/${encodeURIComponent(btn.dataset.rmJid)}`, { method: "DELETE" });
      refreshCollator();
    });
  });
  updateWizardListOptions();
  updateStreamListOptions();
}

function updateStreamListOptions() {
  const sel = $("streamListSelect");
  const prev = sel.value || state.activeStreamList;
  sel.innerHTML = '<option value="">-- Select a group list --</option>';
  Object.keys(state.collatorState.lists || {}).forEach((name) => {
    const opt = document.createElement("option");
    opt.value = name;
    opt.textContent = name;
    sel.appendChild(opt);
  });
  if (prev && state.collatorState.lists?.[prev]) {
    sel.value = prev;
  }
}

function appendStreamMessage(groupName, sender, text, ts, msgId, mediaUrl, mediaKind) {
  if (msgId && state.renderedStreamMsgIds.has(msgId)) return;
  if (msgId) state.renderedStreamMsgIds.add(msgId);
  const box = $("listStreamBox");
  if (box.querySelector("p.muted")) box.innerHTML = "";
  const row = document.createElement("div");
  row.className = "feed-entry";
  const timeStr = ts ? new Date(ts).toLocaleTimeString() : "";
  let mediaHtml = "";
  if (mediaUrl) {
    const safeUrl = escapeHtml(mediaUrl);
    if (mediaKind === "image") {
      mediaHtml = `<div><img src="${safeUrl}" alt="image" style="max-width:260px;border-radius:8px;margin-top:6px;" /></div>`;
    } else if (mediaKind === "audio") {
      mediaHtml = `<div><audio controls src="${safeUrl}" style="margin-top:6px;max-width:100%;"></audio></div>`;
    } else if (mediaKind === "video") {
      mediaHtml = `<div><video controls src="${safeUrl}" style="max-width:300px;border-radius:8px;margin-top:6px;"></video></div>`;
    } else {
      mediaHtml = `<div><a href="${safeUrl}" target="_blank" download>Download attachment</a></div>`;
    }
  }
  row.innerHTML = `<span class="mono muted">[${escapeHtml(timeStr)}]</span> <strong>[${escapeHtml(groupName || "")}]</strong> <span>${escapeHtml(sender || "")}:</span> ${escapeHtml(text || "")}${mediaHtml}`;
  // Append in exact arrival order; only auto-scroll if the checkbox is checked
  box.appendChild(row);
  if ($("streamAutoScrollToggle")?.checked) {
    box.scrollTop = box.scrollHeight;
  }
}

$("streamAutoScrollToggle").addEventListener("change", (e) => {
  if (e.target.checked) {
    const box = $("listStreamBox");
    box.scrollTop = box.scrollHeight;
  }
});

async function syncActiveStream(reset = false) {
  const listName = state.activeStreamList;
  if (!listName) return;
  const box = $("listStreamBox");
  try {
    const data = await api(`/api/collator/stream/${encodeURIComponent(listName)}`);
    state.activeStreamGroupJids = new Set(data.group_jids || []);
    if (reset) {
      box.innerHTML = "";
      state.renderedStreamMsgIds.clear();
    }
    const msgs = data.messages || [];
    if (!msgs.length && reset) {
      box.innerHTML = '<p class="muted">Listening for incoming messages in this list...</p>';
      return;
    }
    msgs.forEach((m) => {
      const d = m.data || {};
      appendStreamMessage(d.group_name, d.sender, d.text, m.timestamp, d.msg_id, d.media_url, d.media_kind);
    });
  } catch (e) {
    if (reset) toast(e.message);
  }
}

$("streamListSelect").addEventListener("change", async () => {
  const listName = $("streamListSelect").value;
  state.activeStreamList = listName;
  state.activeStreamGroupJids = new Set();
  state.renderedStreamMsgIds.clear();
  $("editStreamListBtn").classList.toggle("hidden", !listName);
  const box = $("listStreamBox");
  if (!listName) {
    box.innerHTML = '<p class="muted">Select a group list above to stream all incoming messages from its groups in arrival order.</p>';
    return;
  }
  await syncActiveStream(true);
});

$("syncStreamBtn").addEventListener("click", () => syncActiveStream(false));
setInterval(() => syncActiveStream(false), 60000);

$("editStreamListBtn").addEventListener("click", () => {
  if (state.activeStreamList) openEditListModal(state.activeStreamList);
});

async function openEditListModal(listName) {
  const gl = state.collatorState.lists?.[listName];
  if (!gl) return;
  state.editingListName = listName;
  state.editingCheckedJids = new Set((gl.groups || []).map((g) => g.jid));
  $("editListTitle").textContent = `Edit List: ${listName}`;
  $("editListFilter").value = "";
  $("editListChecklist").innerHTML = '<p class="muted">Loading joined groups...</p>';
  $("editListModal").classList.remove("hidden");

  let allGroups = [];
  try {
    const data = await api("/api/whatsapp/groups");
    allGroups = data.groups || [];
    state.joinedGroups = allGroups;
  } catch {
    allGroups = [...(state.joinedGroups || [])];
  }

  // Merge any groups already saved in the list so none are hidden if offline
  const seen = new Set(allGroups.map((g) => g.jid));
  (gl.groups || []).forEach((g) => {
    if (!seen.has(g.jid)) allGroups.push(g);
  });
  state.editingAllGroups = allGroups;
  renderEditListChecklist();
}

function renderEditListChecklist() {
  const q = $("editListFilter").value.trim().toLowerCase();
  const box = $("editListChecklist");
  const filtered = state.editingAllGroups.filter(
    (g) => !q || g.name.toLowerCase().includes(q) || g.jid.toLowerCase().includes(q)
  );
  if (!filtered.length) {
    box.innerHTML = '<p class="muted">No groups available. Connect WhatsApp to load joined groups.</p>';
    return;
  }
  box.innerHTML = "";
  filtered.forEach((g) => {
    const lbl = document.createElement("label");
    const checked = state.editingCheckedJids.has(g.jid) ? "checked" : "";
    lbl.innerHTML = `<input type="checkbox" value="${escapeHtml(g.jid)}" ${checked} /> <span>${escapeHtml(g.name)} <span class="mono muted">(${escapeHtml(g.jid)})</span></span>`;
    lbl.querySelector("input").addEventListener("change", (e) => {
      if (e.target.checked) state.editingCheckedJids.add(g.jid);
      else state.editingCheckedJids.delete(g.jid);
    });
    box.appendChild(lbl);
  });
}

$("editListFilter").addEventListener("input", renderEditListChecklist);

function closeEditListModal() {
  $("editListModal").classList.add("hidden");
  state.editingListName = "";
}

$("editListCancelBtn").addEventListener("click", closeEditListModal);
$("editListCancelTopBtn").addEventListener("click", closeEditListModal);
$("editListBackdrop").addEventListener("click", closeEditListModal);

$("editListSaveBtn").addEventListener("click", async () => {
  const listName = state.editingListName;
  if (!listName) return;
  const groups = state.editingAllGroups.filter((g) => state.editingCheckedJids.has(g.jid));
  try {
    await api(`/api/collator/lists/${encodeURIComponent(listName)}/groups`, {
      method: "PUT",
      body: JSON.stringify({ groups }),
    });
    closeEditListModal();
    await refreshCollator();
    if (state.activeStreamList === listName) {
      state.activeStreamGroupJids = new Set(groups.map((g) => g.jid));
    }
    toast(`Updated list "${listName}" (${groups.length} group(s)).`);
  } catch (e) { toast(e.message); }
});

$("clearStreamBtn").addEventListener("click", () => {
  $("listStreamBox").innerHTML = '<p class="muted">View cleared. Waiting for new messages...</p>';
});

// --- Direct WhatsApp Chat ---
function getDirectTarget() {
  return $("directManualTarget").value.trim() || $("directChatSelect").value || "";
}

function appendDirectChatRow(line) {
  const box = $("directChatHistory");
  if (box.querySelector("p.muted")) box.innerHTML = "";
  const row = document.createElement("div");
  row.className = "feed-entry";
  row.textContent = line;
  box.appendChild(row);
  box.scrollTop = box.scrollHeight;
}

async function loadDirectChatHistory(jid) {
  const box = $("directChatHistory");
  box.innerHTML = "";
  if (!jid) return;
  try {
    const data = await api(`/api/whatsapp/direct/${encodeURIComponent(jid)}`);
    const msgs = data.messages || [];
    if (!msgs.length) {
      box.innerHTML = '<p class="muted">No saved messages for this chat yet.</p>';
      return;
    }
    msgs.forEach((m) => {
      const who = m.is_from_me ? "Me" : (m.sender || jid);
      appendDirectChatRow(`${who}: ${m.text}`);
    });
  } catch (e) {
    box.innerHTML = `<p class="muted">${escapeHtml(e.message)}</p>`;
  }
}

function renderDirectChatsSelect() {
  const q = $("directChatFilter").value.trim().toLowerCase();
  const sel = $("directChatSelect");
  sel.innerHTML = "";
  state.existingChats
    .filter((c) => !q || c.name.toLowerCase().includes(q) || c.jid.toLowerCase().includes(q))
    .forEach((c) => {
      const opt = document.createElement("option");
      opt.value = c.jid;
      opt.textContent = c.name;
      sel.appendChild(opt);
    });
}

$("chatLoadBtn").addEventListener("click", async () => {
  try {
    const data = await api("/api/whatsapp/chats");
    state.existingChats = data.chats || [];
    renderDirectChatsSelect();
    renderExistingChatsSelect();
    const sel = $("directChatSelect");
    if (sel.value && !$("directManualTarget").value.trim()) {
      const opt = sel.selectedOptions[0];
      if (opt) $("directChatTargetLabel").textContent = `Sending to: ${opt.textContent} (${opt.value})`;
      loadDirectChatHistory(sel.value);
    }
    toast(`Loaded ${state.existingChats.length} chat(s)`);
  } catch (e) { toast(e.message); }
});

$("directChatFilter").addEventListener("input", renderDirectChatsSelect);

$("directChatSelect").addEventListener("change", () => {
  const opt = $("directChatSelect").selectedOptions[0];
  if (opt) {
    $("directManualTarget").value = "";
    $("directChatTargetLabel").textContent = `Sending to: ${opt.textContent} (${opt.value})`;
    loadDirectChatHistory(opt.value);
  }
});

$("directManualTarget").addEventListener("change", () => {
  const manual = $("directManualTarget").value.trim();
  if (manual) {
    $("directChatTargetLabel").textContent = `Sending to: ${manual}`;
    loadDirectChatHistory(manual);
  }
});

$("directSendBtn").addEventListener("click", async () => {
  const target = getDirectTarget();
  const text = $("directMsgInput").value.trim();
  if (!target) return toast("Select a group/contact or enter a phone/JID.");
  if (!text) return;
  try {
    await api("/api/whatsapp/send", { method: "POST", body: JSON.stringify({ target, text }) });
    appendDirectChatRow(`Me: ${text}`);
    $("directMsgInput").value = "";
  } catch (e) { toast(e.message); }
});

function updateWizardListOptions() {
  const sel = $("wizardListSelect");
  sel.innerHTML = "";
  Object.keys(state.collatorState.lists || {}).forEach((name) => {
    const opt = document.createElement("option");
    opt.value = name;
    opt.textContent = name;
    sel.appendChild(opt);
  });
}

function showWizardGroup() {
  if (state.wizardIdx >= state.joinedGroups.length) {
    $("groupWizard").classList.add("hidden");
    toast("Finished reviewing all joined groups!");
    return;
  }
  const g = state.joinedGroups[state.wizardIdx];
  $("wizardProgress").textContent = `Group ${state.wizardIdx + 1} of ${state.joinedGroups.length}`;
  $("wizardGroupName").textContent = g.name;
  $("wizardGroupJid").textContent = g.jid;
  updateWizardListOptions();
  $("groupWizard").classList.remove("hidden");
}

$("loadGroupsBtn").addEventListener("click", async () => {
  try {
    const data = await api("/api/whatsapp/groups");
    state.joinedGroups = data.groups || [];
    state.wizardIdx = 0;
    if (!state.joinedGroups.length) return toast("No joined groups found.");
    showWizardGroup();
  } catch (e) { toast(e.message); }
});

$("wizardAddBtn").addEventListener("click", async () => {
  const listName = $("wizardListSelect").value;
  if (!listName) return toast("Create a list first!");
  const g = state.joinedGroups[state.wizardIdx];
  await api(`/api/collator/lists/${encodeURIComponent(listName)}/groups`, {
    method: "POST",
    body: JSON.stringify(g),
  });
  state.wizardIdx += 1;
  await refreshCollator();
  showWizardGroup();
});

$("wizardSkipBtn").addEventListener("click", () => {
  state.wizardIdx += 1;
  showWizardGroup();
});

$("closeWizardBtn").addEventListener("click", () => $("groupWizard").classList.add("hidden"));

$("createListBtn").addEventListener("click", async () => {
  const name = $("newListNameInput").value.trim();
  if (!name) return;
  try {
    await api("/api/collator/lists", { method: "POST", body: JSON.stringify({ name }) });
    $("newListNameInput").value = "";
    await refreshCollator();
    toast(`Created list "${name}"`);
  } catch (e) { toast(e.message); }
});

// --- Rule Builder ---
function renderRuleBuilder() {
  const box = $("actionCheckboxes");
  if (box.children.length) return;
  Object.entries(state.collatorState.actions || {}).forEach(([act, desc]) => {
    const lbl = document.createElement("label");
    lbl.innerHTML = `<input type="checkbox" value="${act}" /> <span><strong>${act}</strong> — ${escapeHtml(desc)}</span>`;
    lbl.querySelector("input").addEventListener("change", renderActionOptions);
    box.appendChild(lbl);
  });
}

function renderActionOptions() {
  const selected = [...$("actionCheckboxes").querySelectorAll("input:checked")].map((i) => i.value);
  const optBox = $("actionOptionsBox");
  optBox.innerHTML = "";
  if (selected.includes("digest")) {
    optBox.innerHTML += `<label>Digest interval (minutes) <input id="optBatchMinutes" type="number" value="15" min="1" /></label>`;
  }
  if (selected.includes("agy_reply")) {
    optBox.innerHTML += `<label>Antigravity prompt prefix <input id="optAgyPrefix" type="text" value="Summarize or respond concisely to this WhatsApp group message:" /></label>`;
  }
  if (selected.includes("react_emoji")) {
    optBox.innerHTML += `<label>Reaction emoji <input id="optEmoji" type="text" value="👍" /></label>`;
  }
  if (selected.includes("log_file")) {
    optBox.innerHTML += `<label>JSONL log path <input id="optLogPath" type="text" value="collated_messages.jsonl" /></label>`;
  }
}

function renderExistingChatsSelect() {
  const q = $("chatFilterInput").value.trim().toLowerCase();
  const sel = $("existingChatsSelect");
  sel.innerHTML = "";
  state.existingChats
    .filter((c) => !q || c.name.toLowerCase().includes(q) || c.jid.toLowerCase().includes(q))
    .forEach((c) => {
      const opt = document.createElement("option");
      opt.value = c.jid;
      opt.textContent = c.name;
      sel.appendChild(opt);
    });
}

function renderSelectedReceivers() {
  $("selectedReceivers").innerHTML = state.selectedReceivers
    .map((r, i) => `<span class="chip">${escapeHtml(r.name)} <button data-rm-rec="${i}">×</button></span>`)
    .join("");
  $("selectedReceivers").querySelectorAll("[data-rm-rec]").forEach((b) => {
    b.addEventListener("click", () => {
      state.selectedReceivers.splice(Number(b.dataset.rmRec), 1);
      renderSelectedReceivers();
    });
  });
}

$("loadChatsBtn").addEventListener("click", async () => {
  try {
    const data = await api("/api/whatsapp/chats");
    state.existingChats = data.chats || [];
    renderExistingChatsSelect();
    toast(`Loaded ${state.existingChats.length} chat(s)`);
  } catch (e) { toast(e.message); }
});

$("chatFilterInput").addEventListener("input", renderExistingChatsSelect);

$("existingChatsSelect").addEventListener("change", () => {
  [...$("existingChatsSelect").selectedOptions].forEach((opt) => {
    if (!state.selectedReceivers.some((r) => r.jid === opt.value)) {
      state.selectedReceivers.push({ jid: opt.value, name: opt.textContent });
    }
  });
  renderSelectedReceivers();
});

$("addManualReceiverBtn").addEventListener("click", () => {
  const val = $("manualReceiverInput").value.trim();
  if (!val) return;
  if (!state.selectedReceivers.some((r) => r.jid === val)) {
    state.selectedReceivers.push({ jid: val, name: val });
  }
  $("manualReceiverInput").value = "";
  renderSelectedReceivers();
});

$("saveRuleBtn").addEventListener("click", async () => {
  const list_name = $("ruleListSelect").value;
  const chosen = [...$("actionCheckboxes").querySelectorAll("input:checked")].map((i) => i.value);
  if (!list_name || !chosen.length) return toast("Select a list and at least one action.");

  const actions = chosen.map((act) => ({
    action_type: act,
    receivers: ["forward", "digest", "agy_reply"].includes(act) ? state.selectedReceivers : [],
    batch_minutes: Number($("optBatchMinutes")?.value || 15),
    agy_prompt_prefix: $("optAgyPrefix")?.value || "Summarize or respond concisely to this WhatsApp group message:",
    emoji: $("optEmoji")?.value || "👍",
    log_path: $("optLogPath")?.value || "collated_messages.jsonl",
  }));

  const dedupe_enabled = Boolean($("ruleDedupeToggle")?.checked);
  const dedupe_window_minutes = Math.max(1, Number($("ruleDedupeMinutes")?.value || 120));

  try {
    await api("/api/collator/rules", {
      method: "POST",
      body: JSON.stringify({ list_name, actions, dedupe_enabled, dedupe_window_minutes }),
    });
    toast("Saved trigger rule!");
    refreshCollator();
  } catch (e) { toast(e.message); }
});

function renderRules() {
  const container = $("rulesContainer");
  const rules = state.collatorState.rules || [];
  container.innerHTML = rules.length ? "" : '<p class="muted">No rules configured yet.</p>';
  rules.forEach((r) => {
    const acts = r.actions.map((a) => a.action_type).join(", ");
    const dedupeTag = r.dedupe_enabled !== false ? `dedupe ${r.dedupe_window_minutes || 120}m` : "no dedupe";
    const card = document.createElement("div");
    card.className = "item-card";
    card.innerHTML = `
      <div class="item-card-head">
        <span><strong>${escapeHtml(r.list_name)}</strong> → [${escapeHtml(acts)}] <span class="muted">(${escapeHtml(dedupeTag)})</span></span>
        <div class="btn-row">
          <button class="btn btn-sm" data-toggle-rule="${r.id}" data-next="${!r.enabled}">${r.enabled ? "Disable" : "Enable"}</button>
          <button class="btn btn-sm btn-danger" data-del-rule="${r.id}">Delete</button>
        </div>
      </div>
    `;
    container.appendChild(card);
  });
  container.querySelectorAll("[data-toggle-rule]").forEach((b) => {
    b.addEventListener("click", async () => {
      await api(`/api/collator/rules/${b.dataset.toggleRule}`, {
        method: "PATCH",
        body: JSON.stringify({ enabled: b.dataset.next === "true" }),
      });
      refreshCollator();
    });
  });
  container.querySelectorAll("[data-del-rule]").forEach((b) => {
    b.addEventListener("click", async () => {
      await api(`/api/collator/rules/${b.dataset.delRule}`, { method: "DELETE" });
      refreshCollator();
    });
  });
}

// --- Export Group Links ---
$("exportLinksBtn").addEventListener("click", async () => {
  try {
    const res = await api("/api/export-links", { method: "POST" });
    $("exportSummary").textContent = `Exported ${res.exported} group URL(s) to ${res.filename} (${res.skipped} skipped — non-admin).`;
    $("exportPreview").textContent = (res.urls || []).join("\n") || "(no admin group links found)";
    $("exportPreview").classList.remove("hidden");
    if (res.exported > 0) $("downloadLinksBtn").classList.remove("hidden");
  } catch (e) { toast(e.message); }
});

// --- Config, Sessions, Agy Test ---
async function refreshSettings() {
  const cfg = await api("/api/config");
  const form = $("configForm");
  form.innerHTML = "";
  Object.entries(cfg.values || {}).forEach(([k, v]) => {
    const lbl = document.createElement("label");
    lbl.innerHTML = `<span class="mono">${escapeHtml(k)}</span><input data-env-key="${escapeHtml(k)}" value="${escapeHtml(v)}" />`;
    form.appendChild(lbl);
  });
}

$("saveConfigBtn").addEventListener("click", async () => {
  const values = {};
  $("configForm").querySelectorAll("[data-env-key]").forEach((inp) => {
    values[inp.dataset.envKey] = inp.value;
  });
  await api("/api/config", { method: "POST", body: JSON.stringify({ values }) });
  toast("Saved .env settings (restart server for port/provider changes).");
});

async function refreshSessions() {
  const data = await api("/api/sessions");
  const container = $("sessionsContainer");
  const entries = Object.entries(data.sessions || {});
  container.innerHTML = entries.length ? "" : '<p class="muted">No active sessions.</p>';
  entries.forEach(([sender, sess]) => {
    const div = document.createElement("div");
    div.className = "item-card item-card-head";
    div.innerHTML = `<span class="mono">${escapeHtml(sender)} → ${escapeHtml(sess.conversation_id || "none")}</span><button class="btn btn-sm" data-reset="${escapeHtml(sender)}">Reset</button>`;
    container.appendChild(div);
  });
  container.querySelectorAll("[data-reset]").forEach((b) => {
    b.addEventListener("click", async () => {
      await api(`/api/sessions/${encodeURIComponent(b.dataset.reset)}`, { method: "DELETE" });
      refreshSessions();
    });
  });
}

$("refreshSessionsBtn").addEventListener("click", refreshSessions);

$("agyTestBtn").addEventListener("click", async () => {
  const prompt = $("agyTestPrompt").value.trim();
  if (!prompt) return;
  $("agyTestOutput").textContent = "Running agy...";
  $("agyTestOutput").classList.remove("hidden");
  try {
    const res = await api("/api/agy/test", { method: "POST", body: JSON.stringify({ prompt }) });
    $("agyTestOutput").textContent = res.reply;
  } catch (e) { $("agyTestOutput").textContent = e.message; }
});

// --- README Modal (Top-Right Button) ---
function renderSimpleMarkdown(md) {
  let html = escapeHtml(md);
  html = html.replace(/```(\w*)\n([\s\S]*?)```/g, "<pre><code>$2</code></pre>");
  html = html.replace(/`([^`]+)`/g, "<code>$1</code>");
  html = html.replace(/^### (.*)$/gm, "<h3>$1</h3>");
  html = html.replace(/^## (.*)$/gm, "<h2>$1</h2>");
  html = html.replace(/^# (.*)$/gm, "<h1>$1</h1>");
  html = html.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  html = html.replace(/^- (.*)$/gm, "<li>$1</li>");
  html = html.replace(/\n\n/g, "<br/><br/>");
  return html;
}

$("readmeBtn").addEventListener("click", async () => {
  $("readmeModal").classList.remove("hidden");
  try {
    const data = await api("/api/readme");
    $("readmeBody").innerHTML = renderSimpleMarkdown(data.markdown || "");
  } catch (e) {
    $("readmeBody").textContent = e.message;
  }
});
$("closeReadmeBtn").addEventListener("click", () => $("readmeModal").classList.add("hidden"));
$("readmeBackdrop").addEventListener("click", () => $("readmeModal").classList.add("hidden"));

// --- Init ---
async function refreshAll() {
  try {
    const s = await api("/api/status");
    applyStatus(s);
    $("webhookInfo").innerHTML = `
      <div><strong>Provider:</strong> ${escapeHtml(s.webhook_provider)}</div>
      <div><strong>Allowed Senders:</strong> ${s.allowed_senders.length ? escapeHtml(s.allowed_senders.join(", ")) : "<em>any (set ALLOWED_SENDERS!)</em>"}</div>
      <div><strong>Workdir:</strong> <span class="mono">${escapeHtml(s.agy_workdir)}</span></div>
    `;
    await refreshCollator();
    await refreshCallConfig();
    await refreshSettings();
    await refreshSessions();
  } catch (e) {
    toast(`Status error: ${e.message}`);
  }
}

// --- Calls & Incoming Call Popup ---
function populateCallReplySelects(replies) {
  [$("callBuiltinSelect"), $("popupBuiltinReply")].forEach((sel) => {
    sel.innerHTML = "";
    replies.forEach((txt, idx) => {
      const opt = document.createElement("option");
      opt.value = String(idx);
      opt.textContent = txt;
      sel.appendChild(opt);
    });
  });
}

function renderCallForwardChips() {
  $("callForwardChips").innerHTML = state.callForwardReceivers
    .map((r, i) => `<span class="chip">${escapeHtml(r.name || r.jid)} <button data-rm-cf="${i}">×</button></span>`)
    .join("");
  $("callForwardChips").querySelectorAll("[data-rm-cf]").forEach((b) => {
    b.addEventListener("click", () => {
      state.callForwardReceivers.splice(Number(b.dataset.rmCf), 1);
      renderCallForwardChips();
    });
  });
}

async function refreshCallConfig() {
  const data = await api("/api/calls/config");
  state.callBuiltinReplies = data.builtin_replies || [];
  populateCallReplySelects(state.callBuiltinReplies);
  const c = data.config || {};
  $("callAutoReject").checked = Boolean(c.auto_reject_enabled);
  $("callRejectScope").value = c.auto_reject_scope || "all";
  $("callSpecificNumbers").value = (c.specific_numbers || []).join(", ");
  $("callQuietEnabled").checked = Boolean(c.quiet_hours_enabled);
  $("callQuietStart").value = c.quiet_start || "22:00";
  $("callQuietEnd").value = c.quiet_end || "07:00";
  $("callAutoReply").checked = Boolean(c.auto_reply_enabled);
  $("callReplyMode").value = c.reply_mode || "builtin";
  $("callBuiltinSelect").value = String(c.builtin_reply_index || 0);
  $("callCustomReply").value = c.custom_reply_text || "";
  $("callForwardMissed").checked = Boolean(c.forward_missed_enabled);
  state.callForwardReceivers = c.forward_receivers || [];
  renderCallForwardChips();

  const hist = $("callHistoryList");
  const rows = data.history || [];
  hist.innerHTML = rows.length ? "" : '<p class="muted">No calls recorded yet.</p>';
  rows.forEach((h) => {
    const div = document.createElement("div");
    div.className = "item-card";
    div.innerHTML = `<strong>${escapeHtml(h.caller_name || "")} (+${escapeHtml(h.caller_digits || "")})</strong> <span class="pill pill-muted">${escapeHtml(h.status || "")}</span><div class="muted mono">${escapeHtml(h.timestamp || "")}</div>${h.reply_sent ? `<div class="muted">Replied: ${escapeHtml(h.reply_sent)}</div>` : ""}`;
    hist.appendChild(div);
  });
}

$("callLoadChatsBtn").addEventListener("click", async () => {
  try {
    const data = await api("/api/whatsapp/chats");
    const sel = $("callChatsSelect");
    sel.innerHTML = "";
    (data.chats || []).forEach((c) => {
      const opt = document.createElement("option");
      opt.value = c.jid;
      opt.textContent = c.name;
      sel.appendChild(opt);
    });
  } catch (e) { toast(e.message); }
});

$("callChatsSelect").addEventListener("change", () => {
  [...$("callChatsSelect").selectedOptions].forEach((opt) => {
    if (!state.callForwardReceivers.some((r) => r.jid === opt.value)) {
      state.callForwardReceivers.push({ jid: opt.value, name: opt.textContent });
    }
  });
  renderCallForwardChips();
});

$("callAddForwardBtn").addEventListener("click", () => {
  const val = $("callManualForward").value.trim();
  if (!val) return;
  if (!state.callForwardReceivers.some((r) => r.jid === val)) {
    state.callForwardReceivers.push({ jid: val, name: val });
  }
  $("callManualForward").value = "";
  renderCallForwardChips();
});

$("saveCallConfigBtn").addEventListener("click", async () => {
  const specific = $("callSpecificNumbers").value
    .split(",")
    .map((s) => s.replace(/\D/g, ""))
    .filter(Boolean);
  await api("/api/calls/config", {
    method: "POST",
    body: JSON.stringify({
      auto_reject_enabled: $("callAutoReject").checked,
      auto_reject_scope: $("callRejectScope").value,
      specific_numbers: specific,
      quiet_hours_enabled: $("callQuietEnabled").checked,
      quiet_start: $("callQuietStart").value,
      quiet_end: $("callQuietEnd").value,
      auto_reply_enabled: $("callAutoReply").checked,
      reply_mode: $("callReplyMode").value,
      builtin_reply_index: Number($("callBuiltinSelect").value || 0),
      custom_reply_text: $("callCustomReply").value,
      forward_missed_enabled: $("callForwardMissed").checked,
      forward_receivers: state.callForwardReceivers,
    }),
  });
  toast("Saved call settings!");
});

$("refreshCallsBtn").addEventListener("click", refreshCallConfig);

function showCallPopup(info) {
  state.activePopupCallId = info.call_id;
  $("callPopupName").textContent = info.caller_name || "Unknown";
  $("callPopupNumber").textContent = `+${info.caller_digits || ""}`;
  $("callPopupId").textContent = info.call_id;
  $("callPopupStatus").textContent = info.status || "Ringing";
  $("callPopupStatus").className = "pill pill-warn";
  $("popupCustomReply").value = "";
  $("callPopupModal").classList.remove("hidden");
}

function getPopupReplyText() {
  const custom = $("popupCustomReply").value.trim();
  if (custom) return custom;
  const idx = Number($("popupBuiltinReply").value || 0);
  return state.callBuiltinReplies[idx] || "";
}

async function sendCallPopupAction(action) {
  if (!state.activePopupCallId) return;
  try {
    await api(`/api/calls/${encodeURIComponent(state.activePopupCallId)}/action`, {
      method: "POST",
      body: JSON.stringify({ action, reply_text: getPopupReplyText() }),
    });
    if (action !== "reply_only" && action !== "forward_alert") {
      $("callPopupModal").classList.add("hidden");
      state.activePopupCallId = null;
    }
    toast(`Call action '${action}' executed.`);
    refreshCallConfig();
  } catch (e) { toast(e.message); }
}

$("popupRejectBtn").addEventListener("click", () => sendCallPopupAction("reject"));
$("popupRejectReplyBtn").addEventListener("click", () => sendCallPopupAction("reject_and_reply"));
$("popupReplyOnlyBtn").addEventListener("click", () => sendCallPopupAction("reply_only"));
$("popupForwardBtn").addEventListener("click", () => sendCallPopupAction("forward_alert"));
$("popupDismissBtn").addEventListener("click", () => {
  $("callPopupModal").classList.add("hidden");
  state.activePopupCallId = null;
});

refreshAll();
startSSE();
