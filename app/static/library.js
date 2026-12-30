(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const cfg = {
    maxArchiveMb: Number(document.body.dataset.maxArchiveMb) || 1024,
    maxDemoMb: Number(document.body.dataset.maxDemoMb) || 600,
    supportedMaps: document.body.dataset.supportedMaps || "de_dust2",
  };

  const state = {
    library: null,
    tab: "matches",
    search: "",
    token: null,
    uploadMeta: null,
    selectedIndex: null,
    importing: false,
    pollTimer: null,
    pollStarted: 0,
    pollDemoId: null,
    playerSteamid: null,
    refreshTimer: null,
    flashTimer: null,
    completedImport: null,
  };

  const dom = {
    importBtn: $("importBtn"),
    libStats: $("libStats"),
    libFlash: $("libFlash"),
    libSearch: $("libSearch"),
    matchView: $("matchView"),
    playerView: $("playerView"),
    importModal: $("importModal"),
    importCloseBtn: $("importCloseBtn"),
    importStep1: $("importStep1"),
    importStep2: $("importStep2"),
    importStep3: $("importStep3"),
    libDropZone: $("libDropZone"),
    libFileInput: $("libFileInput"),
    libUploadProgress: $("libUploadProgress"),
    libProgressFill: $("libProgressFill"),
    libProgressText: $("libProgressText"),
    importError1: $("importError1"),
    importError2: $("importError2"),
    importError3: $("importError3"),
    archiveSummary: $("archiveSummary"),
    existingMatchNote: $("existingMatchNote"),
    demoPickList: $("demoPickList"),
    metaEvent: $("metaEvent"),
    metaTeamA: $("metaTeamA"),
    metaTeamB: $("metaTeamB"),
    metaDate: $("metaDate"),
    metaBestOf: $("metaBestOf"),
    metaSourceUrl: $("metaSourceUrl"),
    importBackBtn: $("importBackBtn"),
    startImportBtn: $("startImportBtn"),
    importProgressTitle: $("importProgressTitle"),
    importProgressMeta: $("importProgressMeta"),
    importDoneActions: $("importDoneActions"),
    importDoneBtn: $("importDoneBtn"),
    playerModal: $("playerModal"),
    playerCloseBtn: $("playerCloseBtn"),
    playerModalTitle: $("playerModalTitle"),
    playerModalSub: $("playerModalSub"),
    playerDetail: $("playerDetail"),
  };

  function esc(value) {
    return String(value ?? "").replace(/[&<>"']/g, (char) => (
      { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[char]
    ));
  }

  function norm(value) {
    try {
      return String(value ?? "").normalize("NFKC").trim();
    } catch (_err) {
      return String(value ?? "").trim();
    }
  }

  function fmtBytes(bytes) {
    const value = Number(bytes) || 0;
    if (value >= 1024 * 1024 * 1024) return `${(value / 1024 / 1024 / 1024).toFixed(2)} GB`;
    if (value >= 1024 * 1024) return `${(value / 1024 / 1024).toFixed(1)} MB`;
    if (value >= 1024) return `${(value / 1024).toFixed(1)} KB`;
    return `${value} B`;
  }

  function fmtDate(value) {
    if (!value) return "";
    const text = String(value);
    if (/^\d{4}-\d{2}-\d{2}/.test(text)) return text.slice(0, 10);
    const date = new Date(text);
    if (Number.isNaN(date.getTime())) return text;
    const pad = (n) => String(n).padStart(2, "0");
    return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
  }

  function showAlert(el, message) {
    if (!el) return;
    el.textContent = message;
    el.classList.remove("hidden");
  }

  function clearAlert(el) {
    if (!el) return;
    el.textContent = "";
    el.classList.add("hidden");
  }

  function showFlash(message, kind = "ok") {
    if (!dom.libFlash) return;
    if (state.flashTimer) clearTimeout(state.flashTimer);
    dom.libFlash.textContent = message;
    dom.libFlash.className = `alert ${kind === "error" ? "alert-error" : "alert-ok"}`;
    dom.libFlash.classList.remove("hidden");
    state.flashTimer = setTimeout(() => {
      dom.libFlash.classList.add("hidden");
    }, kind === "error" ? 10000 : 6000);
  }

  function errorMessage(err) {
    let message = err && err.message ? err.message : "请求失败";
    if (err && err.detail && err.code !== "rar_extract_failed") {
      message += `（${err.detail}）`;
    }
    return message;
  }

  async function api(url, options = {}) {
    let response;
    try {
      response = await fetch(url, { cache: "no-store", ...options });
    } catch (_err) {
      throw new Error("网络请求失败，请确认本地服务仍在运行。");
    }
    let data = null;
    try {
      data = await response.json();
    } catch (_err) {
      data = null;
    }
    if (!response.ok) {
      const error = new Error((data && data.error) || `请求失败（HTTP ${response.status}）`);
      error.code = data && data.code;
      error.detail = data && data.detail;
      error.status = response.status;
      throw error;
    }
    return data;
  }

  function statusLabel(slot) {
    if (slot.status === "ready") {
      const parts = [];
      if (slot.round_count) parts.push(`${slot.round_count} 回合`);
      if (slot.tickrate) parts.push(`${slot.tickrate} tick`);
      if (slot.player_count) parts.push(`${slot.player_count} 位玩家`);
      if (slot.size_bytes) parts.push(fmtBytes(slot.size_bytes));
      return `已导入${parts.length ? " · " + parts.join(" · ") : ""}`;
    }
    if (slot.status === "queued") return "排队等待解析";
    if (slot.status === "parsing") return "后台解析中...";
    if (slot.status === "error") return `解析失败${slot.parse_error ? "：" + slot.parse_error : ""}`;
    if (slot.status === "unsupported") return `未配置地图（当前仅支持 ${cfg.supportedMaps}）`;
    return "未导入（再次上传同一压缩包可补充）";
  }

  function renderStats() {
    const stats = (state.library && state.library.stats) || {};
    const items = [
      ["比赛", stats.matches || 0],
      ["已导入地图", stats.demos || 0],
      ["选手", stats.players || 0],
      ["demo 占用", fmtBytes(stats.total_size || 0)],
    ];
    dom.libStats.innerHTML = items.map(([label, value]) => (
      `<div class="lib-stat"><span>${esc(label)}</span><strong>${esc(value)}</strong></div>`
    )).join("");
  }

  function matchHaystack(match) {
    const mapText = (match.maps || []).map((slot) => `${slot.map_display} ${slot.map_name} ${slot.demo_filename} ${slot.status}`).join(" ");
    return [match.event, match.team_a, match.team_b, match.match_date, match.best_of, match.archive_filename, mapText]
      .join(" ").toLowerCase();
  }

  function renderMatches() {
    const matches = (state.library && state.library.matches) || [];
    const q = state.search;
    const filtered = matches.filter((match) => !q || matchHaystack(match).toLowerCase().includes(q));

    if (!matches.length) {
      dom.matchView.innerHTML = `
        <div class="empty-state card">
          <div class="empty-icon">▤</div>
          <h3>素材库还是空的</h3>
          <p class="muted">上传一个 HLTV 等多地图压缩包，选择一张地图导入后，这里会出现比赛卡片。</p>
          <button class="btn btn-primary" type="button" data-action="open-import">＋ 导入职业素材</button>
        </div>`;
      return;
    }
    if (!filtered.length) {
      dom.matchView.innerHTML = `<div class="empty-state card"><h3>没有匹配的比赛</h3><p class="muted">换个关键词试试。</p></div>`;
      return;
    }

    dom.matchView.innerHTML = filtered.map((match) => {
      const title = match.event || "未命名赛事";
      const teams = [match.team_a, match.team_b].filter(Boolean).join(" vs ") || "队伍未填写";
      const sub = [teams, match.match_date, match.best_of, `创建于 ${fmtDate(match.uploaded_at)}`].filter(Boolean).join(" · ");
      const slotsHtml = (match.maps || []).map((slot) => {
        const statusClass = `status-${esc(slot.status)}`;
        const hasDemo = Boolean(slot.demo_id);
        const actions = [];
        if (slot.status === "ready" && slot.demo_id) {
          actions.push(`<a class="btn btn-primary btn-sm" href="/?demo=${encodeURIComponent(slot.demo_id)}">打开回放</a>`);
        }
        if (hasDemo) {
          actions.push(`<button class="btn btn-ghost btn-sm" type="button" data-action="delete-demo" data-demo-id="${esc(slot.demo_id)}" data-match-id="${esc(match.id)}">删除</button>`);
        }
        return `
          <div class="map-slot ${statusClass}">
            <div class="map-slot-main">
              <div class="map-slot-name">${esc(slot.map_display || "未知地图")} <code>${esc(slot.map_name || "")}</code></div>
              <div class="map-slot-file mono">${esc(slot.demo_filename || "")}</div>
              <div class="map-slot-status">${esc(statusLabel(slot))}</div>
            </div>
            <div class="map-slot-actions">${actions.join("")}</div>
          </div>`;
      }).join("");

      const metaParts = [];
      if (match.archive_sha256_short) metaParts.push(`归档 SHA-256 ${match.archive_sha256_short}...`);
      if (match.archive_filename) metaParts.push(match.archive_filename);
      if (match.archive_size) metaParts.push(`压缩包 ${fmtBytes(match.archive_size)}`);
      if (match.total_size) metaParts.push(`已存 ${fmtBytes(match.total_size)}`);

      return `
        <article class="match-card card" data-match-id="${esc(match.id)}">
          <div class="match-head">
            <div class="match-title-wrap">
              <h3>${esc(title)}</h3>
              <div class="match-sub">${esc(sub)}</div>
              ${match.source_url ? `<a class="match-source" href="${esc(match.source_url)}" target="_blank" rel="noreferrer">来源页面 ↗</a>` : ""}
            </div>
            <button class="btn btn-ghost btn-sm" type="button" data-action="delete-match" data-match-id="${esc(match.id)}">删除比赛</button>
          </div>
          <div class="map-slots">${slotsHtml}</div>
          <div class="match-foot muted small">${metaParts.map(esc).join(" · ")}</div>
        </article>`;
    }).join("");
  }

  function renderPlayers() {
    const players = (state.library && state.library.players) || [];
    const q = state.search;
    const filtered = players.filter((player) => {
      if (!q) return true;
      return `${player.name} ${player.steamid}`.toLowerCase().includes(q);
    });
    if (!players.length) {
      dom.playerView.innerHTML = `
        <div class="empty-state card">
          <h3>还没有选手索引</h3>
          <p class="muted">导入至少一张地图后，会按 SteamID 自动整理职业选手。</p>
        </div>`;
      return;
    }
    if (!filtered.length) {
      dom.playerView.innerHTML = `<div class="empty-state card"><h3>没有匹配的选手</h3><p class="muted">换个名字或 SteamID 片段试试。</p></div>`;
      return;
    }
    dom.playerView.innerHTML = filtered.map((player) => {
      const name = norm(player.name) || "未知选手";
      const initial = Array.from(name)[0] || "?";
      return `
        <article class="player-card card" data-steamid="${esc(player.steamid)}">
          <div class="player-avatar">${esc(initial.toUpperCase())}</div>
          <div class="player-main">
            <strong>${esc(name)}</strong>
            <span class="mono player-sid">${esc(player.steamid)}</span>
            <span class="muted small">${Number(player.demo_count) || 0} 张地图 · ${Number(player.match_count) || 0} 场比赛</span>
          </div>
          <button class="btn btn-ghost btn-sm" type="button" data-action="open-player" data-steamid="${esc(player.steamid)}">查看选手</button>
        </article>`;
    }).join("");
  }

  function renderCurrentView() {
    const isMatches = state.tab === "matches";
    dom.matchView.classList.toggle("hidden", !isMatches);
    dom.playerView.classList.toggle("hidden", isMatches);
    document.querySelectorAll(".lib-tab").forEach((btn) => {
      btn.classList.toggle("is-active", btn.dataset.tab === state.tab);
    });
    if (isMatches) renderMatches();
    else renderPlayers();
  }

  function scheduleLibraryRefresh() {
    if (state.refreshTimer) {
      clearTimeout(state.refreshTimer);
      state.refreshTimer = null;
    }
    const matches = (state.library && state.library.matches) || [];
    const pending = matches.some((match) => (match.maps || []).some((slot) => slot.status === "queued" || slot.status === "parsing"));
    if (pending) {
      state.refreshTimer = setTimeout(() => {
        loadLibrary({ quiet: true }).catch(() => {});
      }, 3000);
    }
  }

  async function loadLibrary(options = {}) {
    try {
      const data = await api("/api/library");
      state.library = data;
      renderStats();
      renderCurrentView();
      scheduleLibraryRefresh();
      return data;
    } catch (err) {
      if (!options.quiet) {
        dom.matchView.classList.remove("hidden");
        dom.matchView.innerHTML = `
          <div class="empty-state card">
            <h3>素材库读取失败</h3>
            <p class="muted">${esc(errorMessage(err))}</p>
            <button class="btn btn-ghost" type="button" data-action="reload-library">重试</button>
          </div>`;
      }
      throw err;
    }
  }

  async function openPlayer(steamid) {
    state.playerSteamid = steamid;
    dom.playerModal.classList.remove("hidden");
    dom.playerModalTitle.textContent = "加载中...";
    dom.playerModalSub.textContent = steamid;
    dom.playerDetail.innerHTML = `<div class="loading-line"><span class="spinner"></span><span>正在读取选手素材...</span></div>`;
    try {
      const data = await api(`/api/library/players/${encodeURIComponent(steamid)}`);
      if (state.playerSteamid !== steamid) return;
      const name = norm(data.name) || "未知选手";
      dom.playerModalTitle.textContent = name;
      dom.playerModalSub.textContent = `${steamid} · ${(data.demos || []).length} 张已导入地图`;
      renderPlayerDetail(data);
    } catch (err) {
      dom.playerModalTitle.textContent = "读取失败";
      dom.playerDetail.innerHTML = `<div class="alert alert-error">${esc(errorMessage(err))}</div>`;
    }
  }

  function renderPlayerDetail(player) {
    const demos = player.demos || [];
    if (!demos.length) {
      dom.playerDetail.innerHTML = `<div class="empty-state"><p class="muted">这个选手还没有已导入的地图。</p></div>`;
      return;
    }
    const groups = new Map();
    demos.forEach((item) => {
      if (!groups.has(item.match_id)) groups.set(item.match_id, []);
      groups.get(item.match_id).push(item);
    });
    const html = [];
    groups.forEach((items) => {
      const first = items[0];
      const teams = [first.team_a, first.team_b].filter(Boolean).join(" vs ") || "队伍未填写";
      html.push(`
        <div class="player-match">
          <div class="player-match-head">
            <strong>${esc(first.event || "未命名赛事")}</strong>
            <span class="muted small">${esc([teams, first.match_date, first.best_of].filter(Boolean).join(" · "))}</span>
          </div>
          ${items.map((item) => `
            <div class="player-demo-row">
              <div>
                <span class="map-pill">${esc(item.map_display)} <small>${esc(item.map_name)}</small></span>
                <span class="muted small">${Number(item.round_count) || 0} 回合 · ${Number(item.tickrate) || 0} tick · ${Number(item.player_count) || 0} 位玩家</span>
              </div>
              <a class="btn btn-primary btn-sm" href="/?demo=${encodeURIComponent(item.demo_id)}&focus=${encodeURIComponent(player.steamid)}">只看该选手回放</a>
            </div>`).join("")}
        </div>`);
    });
    dom.playerDetail.innerHTML = html.join("");
  }

  function closePlayerModal() {
    state.playerSteamid = null;
    dom.playerModal.classList.add("hidden");
  }

  function setImportStep(step) {
    dom.importStep1.classList.toggle("hidden", step !== 1);
    dom.importStep2.classList.toggle("hidden", step !== 2);
    dom.importStep3.classList.toggle("hidden", step !== 3);
    document.querySelectorAll(".import-step-tag").forEach((el) => {
      const n = Number(el.dataset.step);
      el.classList.toggle("is-active", n === step);
      el.classList.toggle("is-done", n < step);
    });
  }

  function stopImportPoll() {
    if (state.pollTimer) {
      clearTimeout(state.pollTimer);
      state.pollTimer = null;
    }
  }

  function resetImportState() {
    stopImportPoll();
    state.token = null;
    state.uploadMeta = null;
    state.selectedIndex = null;
    state.importing = false;
    state.pollDemoId = null;
    state.completedImport = null;
    dom.libFileInput.value = "";
    dom.libUploadProgress.classList.add("hidden");
    dom.libProgressFill.style.width = "0%";
    dom.libProgressText.textContent = "";
    clearAlert(dom.importError1);
    clearAlert(dom.importError2);
    clearAlert(dom.importError3);
    dom.importDoneActions.classList.add("hidden");
    dom.startImportBtn.disabled = true;
    dom.startImportBtn.textContent = "开始导入";
    dom.libDropZone.classList.remove("uploading");
    setImportStep(1);
  }

  function openImportModal() {
    resetImportState();
    dom.importModal.classList.remove("hidden");
    setTimeout(() => dom.libDropZone.focus(), 30);
  }

  function discardUploadToken() {
    const token = state.token;
    state.token = null;
    if (token) {
      fetch(`/api/library/archive/${encodeURIComponent(token)}`, { method: "DELETE", keepalive: true }).catch(() => {});
    }
  }

  function closeImportModal() {
    stopImportPoll();
    const wasParsing = Boolean(state.pollDemoId && !state.completedImport);
    discardUploadToken();
    dom.importModal.classList.add("hidden");
    if (state.completedImport) {
      showFlash(`导入完成：${state.completedImport.map_display}`);
    }
    if (wasParsing) {
      loadLibrary({ quiet: true }).catch(() => {});
    }
    resetImportState();
  }

  function updateUploadProgress(pct, text) {
    dom.libUploadProgress.classList.remove("hidden");
    dom.libProgressFill.style.width = `${Math.max(0, Math.min(100, pct))}%`;
    dom.libProgressText.textContent = text;
  }

  function uploadArchive(file) {
    if (!file) return;
    clearAlert(dom.importError1);
    const lower = file.name.toLowerCase();
    if (!lower.endsWith(".rar") && !lower.endsWith(".zip") && !lower.endsWith(".dem")) {
      showAlert(dom.importError1, "只支持 .rar、.zip 或 .dem 文件。");
      return;
    }
    if (file.size > cfg.maxArchiveMb * 1024 * 1024) {
      showAlert(dom.importError1, `文件过大：${fmtBytes(file.size)}，压缩包上限为 ${cfg.maxArchiveMb} MB。`);
      return;
    }
    dom.libDropZone.classList.add("uploading");
    updateUploadProgress(0, "正在上传...");
    const form = new FormData();
    form.append("file", file);
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/library/archive/upload", true);
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable) {
        const pct = Math.min(100, Math.round((event.loaded / event.total) * 100));
        updateUploadProgress(pct, `正在上传 ${fmtBytes(event.loaded)} / ${fmtBytes(event.total)}（${pct}%）`);
      }
    };
    xhr.upload.onload = () => {
      updateUploadProgress(100, "上传完成，正在读取压缩包目录...");
    };
    xhr.onload = () => {
      let data = null;
      try {
        data = JSON.parse(xhr.responseText || "{}");
      } catch (_err) {
        data = null;
      }
      if (xhr.status >= 200 && xhr.status < 300 && data) {
        handleUploadSuccess(data);
        return;
      }
      dom.libDropZone.classList.remove("uploading");
      dom.libUploadProgress.classList.add("hidden");
      const error = new Error((data && data.error) || `上传失败（HTTP ${xhr.status}）`);
      error.code = data && data.code;
      error.detail = data && data.detail;
      showAlert(dom.importError1, errorMessage(error));
    };
    xhr.onerror = () => {
      dom.libDropZone.classList.remove("uploading");
      dom.libUploadProgress.classList.add("hidden");
      showAlert(dom.importError1, "上传失败：网络连接中断，请确认服务仍在运行后重试。");
    };
    xhr.send(form);
  }

  function handleUploadSuccess(data) {
    state.token = data.token;
    state.uploadMeta = data;
    dom.libDropZone.classList.remove("uploading");
    dom.libUploadProgress.classList.add("hidden");
    clearAlert(dom.importError1);
    clearAlert(dom.importError2);

    const existing = data.existing_match;
    const pickable = (data.demos || []).filter((item) => item.supported && !item.already_imported);
    state.selectedIndex = pickable.length ? pickable[0].demo_index : null;

    dom.archiveSummary.innerHTML = `
      <div class="archive-name">${esc(data.original_filename)}</div>
      <div class="muted small">${esc(String(data.archive_type || "").toUpperCase())} · ${fmtBytes(data.archive_size)} · SHA-256 ${esc(data.archive_sha256_short)}... · 默认不保留压缩包</div>`;

    if (existing) {
      const teams = [existing.team_a, existing.team_b].filter(Boolean).join(" vs ") || "队伍未填写";
      const already = (existing.maps || []).filter((slot) => slot.status === "ready").map((slot) => slot.map_display).join("、") || "无";
      dom.existingMatchNote.innerHTML = `已识别为同一场比赛（SHA-256 相同）：<strong>${esc(existing.event || "未命名赛事")}</strong> · ${esc(teams)}。已导入：${esc(already)}；本次可补充导入缺失地图，比赛信息沿用已有记录。`;
      dom.existingMatchNote.classList.remove("hidden");
    } else {
      dom.existingMatchNote.classList.add("hidden");
      dom.existingMatchNote.textContent = "";
    }

    dom.demoPickList.innerHTML = (data.demos || []).map((item) => {
      const disabled = !item.supported || item.already_imported;
      let status = "";
      if (item.already_imported) status = "已导入";
      else if (!item.supported) status = `未配置地图（当前仅支持 ${cfg.supportedMaps}）`;
      else status = `可导入${item.declared_size ? " · " + fmtBytes(item.declared_size) : ""}`;
      const checked = Number(item.demo_index) === Number(state.selectedIndex) ? "checked" : "";
      return `
        <label class="demo-pick ${disabled ? "is-disabled" : ""}">
          <input type="radio" name="demoPick" value="${Number(item.demo_index)}" ${disabled ? "disabled" : ""} ${checked}>
          <span class="demo-pick-main">
            <strong>${esc(item.map_display)} <small>${esc(item.map_name || "未知地图")}</small></strong>
            <span class="mono">${esc(item.demo_filename)}</span>
          </span>
          <span class="demo-pick-status">${esc(status)}</span>
        </label>`;
    }).join("");

    if (!pickable.length) {
      const note = document.createElement("div");
      note.className = "notice notice-warn";
      note.style.marginTop = "8px";
      note.textContent = supportedNoteText(existing);
      dom.demoPickList.appendChild(note);
    }

    const metaSource = existing || data.meta_guess || {};
    dom.metaEvent.value = metaSource.event || "";
    dom.metaTeamA.value = metaSource.team_a || "";
    dom.metaTeamB.value = metaSource.team_b || "";
    dom.metaDate.value = metaSource.match_date || "";
    dom.metaBestOf.value = metaSource.best_of || "";
    dom.metaSourceUrl.value = metaSource.source_url || "";
    const lockMeta = Boolean(existing);
    [dom.metaEvent, dom.metaTeamA, dom.metaTeamB, dom.metaDate, dom.metaBestOf, dom.metaSourceUrl].forEach((input) => {
      input.disabled = lockMeta;
    });

    dom.startImportBtn.disabled = state.selectedIndex === null;
    dom.startImportBtn.textContent = state.selectedIndex === null ? "没有可导入的地图" : "开始导入";
    setImportStep(2);
    dom.importModal.scrollTop = 0;
  }

  function supportedNoteText(existing) {
    if (existing) {
      return `当前没有可导入的地图：已导入 Dust II，其余地图尚未配置。当前仅支持 ${cfg.supportedMaps}；以后配置更多地图后，再次上传同一个压缩包即可补充。`;
    }
    return `当前没有可选择的地图：当前仅支持 ${cfg.supportedMaps}，压缩包里的其他地图需要先配置雷达图与坐标。`;
  }

  async function startImport() {
    if (state.importing || !state.token || state.selectedIndex === null) return;
    clearAlert(dom.importError2);
    state.importing = true;
    dom.startImportBtn.disabled = true;
    dom.startImportBtn.textContent = "正在提取并导入...";
    const meta = {
      event: dom.metaEvent.value.trim(),
      team_a: dom.metaTeamA.value.trim(),
      team_b: dom.metaTeamB.value.trim(),
      match_date: dom.metaDate.value,
      best_of: dom.metaBestOf.value.trim(),
      source_url: dom.metaSourceUrl.value.trim(),
    };
    try {
      const data = await api("/api/library/import", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token: state.token, demo_index: state.selectedIndex, meta }),
      });
      state.token = null;
      state.importing = false;
      state.pollDemoId = data.demo_id;
      state.pollStarted = Date.now();
      clearAlert(dom.importError3);
      dom.importProgressTitle.textContent = "已开始后台解析...";
      dom.importProgressMeta.textContent = `${data.map_display || data.map_name} · 正在排队`;
      dom.importDoneActions.classList.add("hidden");
      dom.importDoneBtn.textContent = "完成";
      setImportStep(3);
      pollImport();
    } catch (err) {
      state.importing = false;
      dom.startImportBtn.disabled = state.selectedIndex === null;
      dom.startImportBtn.textContent = "开始导入";
      let message = errorMessage(err);
      if (err.code === "rar_extract_failed") {
        message += "\n已暂停导入：系统 tar.exe 提取失败，程序没有安装 7-Zip，也不会自动安装。请先确认是否需要安装 7-Zip，再继续处理。";
      }
      showAlert(dom.importError2, message);
    }
  }

  async function pollImport() {
    const demoId = state.pollDemoId;
    if (!demoId) return;
    try {
      const data = await api(`/api/library/demos/${encodeURIComponent(demoId)}`);
      if (state.pollDemoId !== demoId) return;
      if (data.status === "ready") {
        dom.importProgressTitle.textContent = "导入完成";
        dom.importProgressMeta.textContent = `${data.map_config?.display_name || data.library?.map_display || "地图"} · ${data.round_count || 0} 回合 · ${(data.players || []).length} 位玩家`;
        dom.importDoneActions.classList.remove("hidden");
        state.completedImport = { map_display: data.library?.map_display || data.map_config?.display_name || "地图" };
        await loadLibrary({ quiet: true });
        return;
      }
      if (data.status === "error") {
        dom.importProgressTitle.textContent = "解析失败";
        dom.importProgressMeta.textContent = data.map_display || data.map_name || "";
        showAlert(dom.importError3, data.parse_error || "未知错误");
        dom.importDoneActions.classList.remove("hidden");
        dom.importDoneBtn.textContent = "关闭";
        await loadLibrary({ quiet: true }).catch(() => {});
        return;
      }
      const elapsed = Math.floor((Date.now() - state.pollStarted) / 1000);
      dom.importProgressTitle.textContent = data.status === "queued" ? "排队等待解析..." : "正在后台解析...";
      dom.importProgressMeta.textContent = `${data.map_display || data.map_name || ""} · 已等待 ${elapsed} 秒（大 demo 约需 1-2 分钟；可关闭窗口，稍后在素材库查看）`;
      state.pollTimer = setTimeout(pollImport, 1500);
    } catch (err) {
      dom.importProgressTitle.textContent = "状态查询失败";
      dom.importProgressMeta.textContent = `${errorMessage(err)}，稍后重试...`;
      state.pollTimer = setTimeout(pollImport, 2500);
    }
  }

  async function onMatchViewClick(event) {
    const target = event.target.closest("[data-action]");
    if (!target) return;
    const action = target.dataset.action;
    if (action === "open-import") {
      openImportModal();
      return;
    }
    if (action === "reload-library") {
      loadLibrary().catch(() => {});
      return;
    }
    const matchId = target.dataset.matchId;
    const match = ((state.library && state.library.matches) || []).find((item) => item.id === matchId);
    if (action === "delete-demo") {
      const demoId = target.dataset.demoId;
      const slot = match ? (match.maps || []).find((item) => item.demo_id === demoId) : null;
      const demoSlots = match ? (match.maps || []).filter((item) => item.demo_id) : [];
      const isLast = demoSlots.length <= 1;
      const sizeText = fmtBytes((slot && slot.size_bytes) || (slot && slot.declared_size) || 0);
      const firstMessage = isLast
        ? `删除这张地图将同时删除比赛记录，并释放约 ${sizeText}。确定继续？`
        : `删除这张地图会释放约 ${sizeText}。确定继续？`;
      if (!window.confirm(firstMessage)) return;
      if (isLast && !window.confirm("再次确认：将同时删除比赛记录，操作无法恢复。")) return;
      try {
        const data = await api(`/api/library/demos/${encodeURIComponent(demoId)}?delete_match_if_empty=${isLast ? 1 : 0}`, { method: "DELETE" });
        showFlash(`已删除，释放 ${fmtBytes(data.released_bytes || 0)}。`);
        await loadLibrary();
      } catch (err) {
        showFlash(errorMessage(err), "error");
      }
      return;
    }
    if (action === "delete-match") {
      if (!window.confirm("删除整场比赛将删除其所有已导入地图，操作无法恢复。确定继续？")) return;
      if (!window.confirm("再次确认：删除整场比赛？")) return;
      try {
        const data = await api(`/api/library/matches/${encodeURIComponent(matchId)}`, { method: "DELETE" });
        showFlash(`已删除比赛，释放 ${fmtBytes(data.released_bytes || 0)}。`);
        await loadLibrary();
      } catch (err) {
        showFlash(errorMessage(err), "error");
      }
    }
  }

  function onPlayerViewClick(event) {
    const target = event.target.closest('[data-action="open-player"]');
    if (!target) return;
    openPlayer(target.dataset.steamid);
  }

  function bindEvents() {
    dom.importBtn.addEventListener("click", openImportModal);
    dom.matchView.addEventListener("click", onMatchViewClick);
    dom.playerView.addEventListener("click", onPlayerViewClick);

    document.querySelectorAll(".lib-tab").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.tab = btn.dataset.tab === "players" ? "players" : "matches";
        renderCurrentView();
      });
    });
    dom.libSearch.addEventListener("input", () => {
      state.search = dom.libSearch.value.trim().toLowerCase();
      renderCurrentView();
    });

    dom.importCloseBtn.addEventListener("click", closeImportModal);
    dom.importModal.querySelectorAll("[data-close-import]").forEach((el) => el.addEventListener("click", closeImportModal));
    dom.importDoneBtn.addEventListener("click", closeImportModal);

    dom.libDropZone.addEventListener("click", () => dom.libFileInput.click());
    dom.libDropZone.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        dom.libFileInput.click();
      }
    });
    dom.libFileInput.addEventListener("change", () => {
      if (dom.libFileInput.files && dom.libFileInput.files[0]) uploadArchive(dom.libFileInput.files[0]);
    });
    ["dragenter", "dragover"].forEach((name) => {
      dom.libDropZone.addEventListener(name, (event) => {
        event.preventDefault();
        event.stopPropagation();
        dom.libDropZone.classList.add("dragover");
      });
    });
    ["dragleave", "drop"].forEach((name) => {
      dom.libDropZone.addEventListener(name, (event) => {
        event.preventDefault();
        event.stopPropagation();
        dom.libDropZone.classList.remove("dragover");
      });
    });
    dom.libDropZone.addEventListener("drop", (event) => {
      const files = event.dataTransfer && event.dataTransfer.files;
      if (files && files[0]) uploadArchive(files[0]);
    });

    dom.demoPickList.addEventListener("change", (event) => {
      const input = event.target.closest('input[name="demoPick"]');
      if (!input || input.disabled) return;
      state.selectedIndex = Number(input.value);
      dom.startImportBtn.disabled = false;
      dom.startImportBtn.textContent = "开始导入";
    });

    dom.importBackBtn.addEventListener("click", () => {
      discardUploadToken();
      resetImportState();
    });
    dom.startImportBtn.addEventListener("click", startImport);

    dom.playerCloseBtn.addEventListener("click", closePlayerModal);
    dom.playerModal.querySelectorAll("[data-close-player]").forEach((el) => el.addEventListener("click", closePlayerModal));
    document.addEventListener("keydown", (event) => {
      if (event.key !== "Escape") return;
      if (!dom.playerModal.classList.contains("hidden")) closePlayerModal();
      else if (!dom.importModal.classList.contains("hidden")) closeImportModal();
    });
  }

  bindEvents();
  loadLibrary().catch(() => {});
})();