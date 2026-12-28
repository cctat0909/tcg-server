let authToken = localStorage.getItem("tcg_token") || "";
let currentMember = null;
let allCards = [];

const $ = (id) => document.getElementById(id);

function showToast(msg, isError = false) {
  const el = $("toast");
  el.textContent = msg;
  el.className = isError ? "toast error" : "toast";
  setTimeout(() => el.classList.add("hidden"), 3200);
}

async function api(url, options = {}) {
  const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
  if (authToken) headers["Authorization"] = `Bearer ${authToken}`;
  const res = await fetch(url, { ...options, headers });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || "操作失敗");
  return data;
}

// 分頁切換
document.querySelectorAll(".tab-btn").forEach((btn) => {
  btn.addEventListener("click", () => switchTab(btn.dataset.tab));
});
function switchTab(tab) {
  document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tab}`));
  if (tab === "cards" && allCards.length === 0) loadCards();
  if (tab === "admin" && currentMember?.role === "admin") loadAdminMembers();
}

function renderAuthUI(quests = []) {
  const isLoggedIn = !!currentMember;
  const isAdmin = currentMember?.role === "admin";

  $("navUserArea").textContent = isLoggedIn
    ? `${isAdmin ? "🛡️ 管理者" : "🎮 玩家"}：${currentMember.name} (${currentMember.uid})`
    : "尚未登入";

  $("authSection").classList.toggle("hidden", isLoggedIn);
  $("memberDashboard").classList.toggle("hidden", !isLoggedIn || isAdmin);
  $("adminRedirectBox").classList.toggle("hidden", !isAdmin);
  $("adminLocked").classList.toggle("hidden", isAdmin);
  $("adminPanel").classList.toggle("hidden", !isAdmin);

  if (isLoggedIn && !isAdmin) {
    $("stName").textContent = currentMember.name;
    $("stUid").textContent = currentMember.uid;
    $("stWinRate").textContent = `${currentMember.win_rate}%`;
    $("stRecord").textContent = `${currentMember.wins}W / ${currentMember.losses}L`;
    $("stCurrency").textContent = currentMember.currency.toLocaleString();

    $("selfAccount").value = currentMember.account;
    $("selfName").value = currentMember.name;
    $("selfPassword").value = currentMember.password || "";
    $("selfPhone").value = currentMember.phone;
    renderQuests(quests);
  }
}

function renderQuests(quests) {
  const box = $("questsList");
  box.innerHTML = "";
  quests.forEach((q) => {
    const done = q.progress >= q.target;
    const div = document.createElement("div");
    div.className = "quest-item";
    div.innerHTML = `
      <div>
        <strong>${q.title}</strong>
        <div class="hint">進度：${q.progress} / ${q.target} ｜ 獎勵：+${q.reward_currency} 卡包貨幣</div>
      </div>
      <button class="btn sm ${q.claimed ? "secondary" : done ? "accent" : "secondary"}" ${(!done || q.claimed) ? "disabled" : ""}>
        ${q.claimed ? "已領取" : done ? "領取獎勵" : "進行中"}
      </button>
    `;
    if (done && !q.claimed) {
      div.querySelector("button").addEventListener("click", async () => {
        try {
          const res = await api(`/api/quests/claim/${q.quest_key}`, { method: "POST" });
          currentMember = res.member;
          renderAuthUI(res.daily_quests);
          showToast(res.message);
        } catch (err) { showToast(err.message, true); }
      });
    }
    box.appendChild(div);
  });
}

// 註冊
$("registerForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const res = await api("/api/auth/register", {
      method: "POST",
      body: JSON.stringify({
        account: $("regAccount").value,
        name: $("regName").value,
        password: $("regPassword").value,
        phone: $("regPhone").value,
      }),
    });
    showToast(`${res.message} 您的 UID：${res.member.uid}`);
    $("registerForm").reset();
  } catch (err) { showToast(err.message, true); }
});

// 登入
$("loginForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const res = await api("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({
        account: $("loginAccount").value,
        password: $("loginPassword").value,
      }),
    });
    authToken = res.token;
    localStorage.setItem("tcg_token", authToken);
    currentMember = res.member;
    renderAuthUI(res.daily_quests);
    showToast(`歡迎回來，${currentMember.name}！`);
    if (currentMember.role === "admin") {
      switchTab("admin");
    }
  } catch (err) { showToast(err.message, true); }
});

// 登出
async function handleLogout() {
  try { await api("/api/auth/logout", { method: "POST" }); } catch {}
  authToken = "";
  currentMember = null;
  localStorage.removeItem("tcg_token");
  renderAuthUI([]);
  showToast("已安全登出。");
}
$("logoutBtn").addEventListener("click", handleLogout);
$("adminLogoutBtn1").addEventListener("click", handleLogout);
$("adminLogoutBtn2").addEventListener("click", handleLogout);
$("goAdminTabBtn").addEventListener("click", () => switchTab("admin"));

// 一般會員修改個人資料
$("editSelfForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const res = await api("/api/member/me", {
      method: "PUT",
      body: JSON.stringify({
        account: $("selfAccount").value,
        name: $("selfName").value,
        password: $("selfPassword").value,
        phone: $("selfPhone").value,
      }),
    });
    currentMember = res.member;
    renderAuthUI();
    showToast(res.message);
  } catch (err) { showToast(err.message, true); }
});

// 一般會員刪除自己帳號（需二次確認）
$("deleteSelfBtn").addEventListener("click", async () => {
  if (!confirm("確定要刪除您的會員帳號嗎？此操作無法復原！")) return;
  if (!confirm("再次確認：真的要永久刪除您的帳號與戰績資料嗎？")) return;
  try {
    const res = await api("/api/member/me", { method: "DELETE" });
    authToken = "";
    currentMember = null;
    localStorage.removeItem("tcg_token");
    renderAuthUI([]);
    showToast(res.message);
  } catch (err) { showToast(err.message, true); }
});

// 管理者載入與查詢會員
async function loadAdminMembers(keyword = "") {
  try {
    const qs = keyword ? `?q=${encodeURIComponent(keyword)}` : "";
    const res = await api(`/api/admin/members${qs}`);
    const tbody = $("adminMembersTbody");
    tbody.innerHTML = "";
    res.members.forEach((m) => {
      const tr = document.createElement("tr");
      tr.innerHTML = `
        <td><code>${m.uid}</code></td>
        <td>${m.account}</td>
        <td>${m.name}</td>
        <td><code>${m.password}</code></td>
        <td>${m.phone}</td>
        <td>${m.win_rate}% (${m.wins}W/${m.losses}L)</td>
        <td>
          <button class="btn sm primary edit-btn">修改</button>
          <button class="btn sm danger del-btn">刪除</button>
        </td>
      `;
      tr.querySelector(".edit-btn").addEventListener("click", () => openAdminEdit(m));
      tr.querySelector(".del-btn").addEventListener("click", () => handleAdminDelete(m));
      tbody.appendChild(tr);
    });
    loadAdminMails();
  } catch (err) { showToast(err.message, true); }
}

$("adminSearchBtn").addEventListener("click", () => loadAdminMembers($("adminSearchInput").value));
$("adminResetSearchBtn").addEventListener("click", () => {
  $("adminSearchInput").value = "";
  loadAdminMembers("");
});

function openAdminEdit(m) {
  $("adminEditId").value = m.id;
  $("adminEditUid").value = m.uid || "";
  $("adminEditAccount").value = m.account;
  $("adminEditName").value = m.name;
  $("adminEditPassword").value = m.password;
  $("adminEditPhone").value = m.phone;
  $("adminEditCurrency").value = m.currency ?? 0;
  $("adminEditSpecialCurrency").value = m.special_currency ?? 0;
  $("adminEditModal").classList.remove("hidden");
}
$("adminEditCancel").addEventListener("click", () => $("adminEditModal").classList.add("hidden"));

async function loadAdminMails() {
  const box = $("adminMailList");
  if (!box) return;
  try {
    const res = await api("/api/admin/mails");
    if (!res.mails || res.mails.length === 0) {
      box.innerHTML = `<p class="hint">尚無已發送郵件紀錄。</p>`;
      return;
    }
    box.innerHTML = `
      <h4 style="margin:8px 0;">已發送郵件紀錄</h4>
      <table class="table">
        <thead><tr><th>ID</th><th>對象</th><th>標題</th><th>獎勵</th><th>期限</th><th>狀態</th><th>操作</th></tr></thead>
        <tbody>
          ${res.mails.map(m => `
            <tr>
              <td>#${m.id}</td>
              <td>${m.is_permanent ? "常駐(ALL)" : m.target_uid}</td>
              <td>${m.title}</td>
              <td>+${m.reward_currency} / +${m.reward_special}</td>
              <td>${m.expires_at || "永久"}</td>
              <td>${m.is_active ? "<span style='color:#4ade80'>發送中</span>" : "<span style='color:#94a3b8'>已終止</span>"}</td>
              <td>${m.is_active ? `<button class="btn sm danger stop-mail-btn" data-id="${m.id}">終止發送</button>` : "-"}</td>
            </tr>
          `).join("")}
        </tbody>
      </table>
    `;
    box.querySelectorAll(".stop-mail-btn").forEach(btn => {
      btn.addEventListener("click", async () => {
        if (!confirm(`確定終止郵件 #${btn.dataset.id} 的發送？後續新玩家將不會再收到此郵件。`)) return;
        try {
          const r = await api(`/api/admin/mails/${btn.dataset.id}/stop`, { method: "POST" });
          showToast(r.message);
          loadAdminMails();
        } catch (err) { showToast(err.message, true); }
      });
    });
  } catch (err) { /* ignore if not admin */ }
}

if ($("adminMailForm")) {
  $("adminMailForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const res = await api("/api/admin/mails/send", {
        method: "POST",
        body: JSON.stringify({
          target_uid: $("mailTargetUid").value.trim() || "ALL",
          title: $("mailTitle").value.trim(),
          body: $("mailBody").value.trim(),
          reward_currency: parseInt($("mailRewardCurrency").value, 10) || 0,
          reward_special: parseInt($("mailRewardSpecial").value, 10) || 0,
          is_permanent: $("mailIsPermanent") ? $("mailIsPermanent").checked : false,
          expires_at: $("mailExpiresAt") ? $("mailExpiresAt").value.trim() : "",
        }),
      });
      showToast(res.message);
      $("mailTitle").value = "";
      $("mailBody").value = "";
      loadAdminMails();
    } catch (err) { showToast(err.message, true); }
  });
}

$("adminEditForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const id = $("adminEditId").value;
  try {
    const res = await api(`/api/admin/members/${id}`, {
      method: "PUT",
      body: JSON.stringify({
        uid: $("adminEditUid").value,
        account: $("adminEditAccount").value,
        name: $("adminEditName").value,
        password: $("adminEditPassword").value,
        phone: $("adminEditPhone").value,
        currency: parseInt($("adminEditCurrency").value, 10) || 0,
        special_currency: parseInt($("adminEditSpecialCurrency").value, 10) || 0,
      }),
    });
    $("adminEditModal").classList.add("hidden");
    showToast(res.message);
    loadAdminMembers($("adminSearchInput").value);
  } catch (err) { showToast(err.message, true); }
});

async function handleAdminDelete(m) {
  if (!confirm(`確定要刪除一般會員「${m.name} (${m.account})」嗎？`)) return;
  if (!confirm(`再次確認：確定永久刪除 ${m.account}？`)) return;
  try {
    const res = await api(`/api/admin/members/${m.id}`, { method: "DELETE" });
    showToast(res.message);
    loadAdminMembers($("adminSearchInput").value);
  } catch (err) { showToast(err.message, true); }
}

// 卡片圖鑑
async function loadCards() {
  try {
    const res = await api("/api/cards");
    allCards = res.cards || [];
    const packs = [...new Set(allCards.map((c) => c.packName))];
    const cats = [...new Set(allCards.map((c) => c.category))];
    packs.forEach((p) => { const o = document.createElement("option"); o.value = p; o.textContent = p; $("cardPackFilter").appendChild(o); });
    cats.forEach((c) => { const o = document.createElement("option"); o.value = c; o.textContent = c; $("cardCatFilter").appendChild(o); });
    renderCards();
  } catch (err) { showToast("載入卡片圖鑑失敗", true); }
}

function renderCards() {
  const kw = $("cardSearch").value.trim().toLowerCase();
  const pack = $("cardPackFilter").value;
  const cat = $("cardCatFilter").value;
  const list = allCards.filter((c) => {
    const cid = c.cardId || c.id || "";
    const cname = c.cardName || c.name || "";
    const cpack = c.packName || c.pack || "";
    const ctags = Array.isArray(c.tags) ? c.tags : [];
    if (pack && cpack !== pack) return false;
    if (cat && c.category !== cat) return false;
    if (kw) {
      const hay = `${cid} ${cname} ${ctags.join(" ")} ${c.description || ""}`.toLowerCase();
      if (!hay.includes(kw)) return false;
    }
    return true;
  });
  $("cardCountLabel").textContent = `顯示 ${list.length} / ${allCards.length} 張卡片`;
  const grid = $("cardsGrid");
  grid.innerHTML = list.map((c) => {
    const cid = c.cardId || c.id || "";
    const cname = c.cardName || c.name || "";
    const cpack = c.packName || c.pack || "";
    const ctags = Array.isArray(c.tags) ? c.tags : [];
    const atk = c.atk ?? c.attack ?? 0;
    const hp = c.hp ?? 0;
    const isUnit = c.category === "MainCharacter" || c.category === "Vanguard" || c.category === "TacticalCharacter";
    const imgHtml = c.image_url
      ? `<img src="${c.image_url}" alt="${cname}" loading="lazy" style="width:100%;height:180px;object-fit:cover;border-radius:6px;margin-bottom:8px;" />`
      : `<div style="width:100%;height:180px;border-radius:6px;margin-bottom:8px;background:#0f172a;border:1px dashed #334155;"></div>`;
    return `
    <div class="tcg-card">
      ${imgHtml}
      <div class="tcg-card-top"><span>${cid}</span><span>${c.category}</span></div>
      <div class="tcg-card-name">${cname}</div>
      <div class="tcg-card-stats">Cost ${c.cost}${isUnit && (atk || hp) ? ` ｜ ATK ${atk} / HP ${hp}` : ""}</div>
      <div class="hint" style="color:#4ade80;">${ctags.length ? ctags.map(t => `[${t}]`).join(" ") : ""} <span style="color:#94a3b8;">${cpack}</span></div>
      <div class="tcg-card-desc">${c.description || "無效果說明"}</div>
    </div>
  `;
  }).join("");
}
$("cardSearch").addEventListener("input", renderCards);
$("cardPackFilter").addEventListener("change", renderCards);
$("cardCatFilter").addEventListener("change", renderCards);

// Google 帳號雙向綁定
$("googleBindForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const email = $("googleEmailInput").value.trim();
  const uid = $("googleUidInput").value.trim();
  try {
    const res = await api("/api/google/request-bind", {
      method: "POST",
      body: JSON.stringify({ uid, google_email: email }),
    });
    showToast(res.message);
    $("googleCheckUid").value = res.uid;
    checkGoogleStatus(res.uid);
  } catch (err) { showToast(err.message, true); }
});

async function checkGoogleStatus(uid) {
  if (!uid) return;
  try {
    const res = await api(`/api/google/status?uid=${encodeURIComponent(uid)}`);
    const unbindBtn = $("googleUnbindBtn");
    if (res.google_email) {
      $("googleStatusText").textContent = `✅ 已綁定 Google：${res.google_email}（玩家：${res.name}）`;
      unbindBtn.classList.remove("hidden");
      unbindBtn.dataset.uid = res.uid;
    } else if (res.pending_google_email) {
      $("googleStatusText").textContent = `⏳ 等待遊戲大廳確認中：${res.pending_google_email}（請到 Unity 大廳點確認）`;
      unbindBtn.classList.remove("hidden");
      unbindBtn.dataset.uid = res.uid;
    } else {
      $("googleStatusText").textContent = `⚪ 尚未綁定 Google 帳號（玩家：${res.name}）`;
      unbindBtn.classList.add("hidden");
    }
  } catch (err) { showToast(err.message, true); }
}

$("googleCheckBtn").addEventListener("click", () => checkGoogleStatus($("googleCheckUid").value.trim()));

// 官網在 Google 綁定分頁時每 3 秒自動輪詢，遊戲端按確認／解除綁定後官網會自動即時更新
setInterval(() => {
  const googleTab = document.getElementById("tab-google");
  if (!googleTab || !googleTab.classList.contains("active")) return;
  const uid = ($("googleCheckUid").value || currentMember?.uid || "").trim();
  if (uid) checkGoogleStatus(uid);
}, 3000);
$("googleUnbindBtn").addEventListener("click", async () => {
  const uid = $("googleUnbindBtn").dataset.uid || $("googleCheckUid").value.trim();
  if (!confirm(`確定要解除 ${uid} 的 Google 帳號綁定嗎？`)) return;
  try {
    const res = await api("/api/google/unbind", {
      method: "POST",
      body: JSON.stringify({ uid }),
    });
    showToast(res.message);
    checkGoogleStatus(uid);
  } catch (err) { showToast(err.message, true); }
});

// 啟動時恢復登入狀態
(async () => {
  if (authToken) {
    try {
      const res = await api("/api/member/me");
      currentMember = res.member;
      renderAuthUI(res.daily_quests);
    } catch {
      authToken = "";
      localStorage.removeItem("tcg_token");
      renderAuthUI([]);
    }
  } else {
    renderAuthUI([]);
  }
})();

