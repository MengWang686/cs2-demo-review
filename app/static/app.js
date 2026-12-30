(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);

  const TEAM_RGB = {
    3: [90, 169, 255],   // CT
    2: [242, 177, 92],   // T
  };
  const DEFAULT_RGB = [160, 170, 185];
  const UTILITY_RGB = {
    smoke: [188, 204, 220],
    flash: [255, 236, 150],
    he: [255, 160, 96],
    fire: [255, 112, 67],
    decoy: [130, 212, 236],
  };

  const REASON_LABELS = {
    ct_killed: "CT 全员阵亡",
    t_killed: "T 全员阵亡",
    bomb_defused: "炸弹被拆除",
    bomb_exploded: "炸弹爆炸",
    time_expired: "时间耗尽",
    target_saved: "目标已保存",
    target_bombed: "目标已被炸毁",
    bomb_planted: "炸弹已安放",
  };

  const state = {
    jobId: null,
    uploadMeta: null,
    manifest: null,
    playerNames: {},
    roundData: null,
    currentRound: null,
    time: 0,
    duration: 0,
    playing: false,
    speed: 1,
    lastTs: 0,
    rafId: null,
    mapImage: null,
    mapReady: false,
    showTrails: true,
    showNames: true,
    showEvents: true,
    showAim: true,
    showFires: true,
    showUtility: true,
    selectedSids: new Set(),
    filterEls: {},
    hudRefs: {},
    hudKey: "",
    c4State: null,
    eventEls: [],
    activeEventIndex: -1,
    uploading: false,
    analyzing: false,
    roundRequestId: 0,
    lossKey: "",
    fromLibrary: false,
    focusSteamid: null,
  };

  const dom = {
    uploadPanel: $("uploadPanel"),
    viewerPanel: $("viewerPanel"),
    uploadError: $("uploadError"),
    viewerError: $("viewerError"),
    dropZone: $("dropZone"),
    fileInput: $("fileInput"),
    fileCard: $("fileCard"),
    fileName: $("fileName"),
    fileMeta: $("fileMeta"),
    changeFileBtn: $("changeFileBtn"),
    probeNote: $("probeNote"),
    analyzeBtn: $("analyzeBtn"),
    analyzeSpinner: $("analyzeSpinner"),
    analyzeBtnText: $("analyzeBtnText"),
    uploadStatus: $("uploadStatus"),
    viewerFile: $("viewerFile"),
    viewerMeta: $("viewerMeta"),
    resetBtn: $("resetBtn"),
    mapRoundLabel: $("mapRoundLabel"),
    mapWinnerLabel: $("mapWinnerLabel"),
    canvasWrap: $("canvasWrap"),
    mapCanvas: $("mapCanvas"),
    canvasLoading: $("canvasLoading"),
    canvasEmpty: $("canvasEmpty"),
    toggleTrails: $("toggleTrails"),
    toggleNames: $("toggleNames"),
    toggleEvents: $("toggleEvents"),
    toggleAim: $("toggleAim"),
    toggleFires: $("toggleFires"),
    toggleUtility: $("toggleUtility"),
    hudCtRow: $("hudCtRow"),
    hudTRow: $("hudTRow"),
    hudC4: $("hudC4"),
    hudCtAlive: $("hudCtAlive"),
    hudTAlive: $("hudTAlive"),
    lossBonusCard: $("lossBonusCard"),
    lossCtRow: $("lossCtRow"),
    lossCtPips: $("lossCtPips"),
    lossCtText: $("lossCtText"),
    lossTRow: $("lossTRow"),
    lossTPips: $("lossTPips"),
    lossTText: $("lossTText"),
    playerFilter: $("playerFilter"),
    filterCount: $("filterCount"),
    filterAllBtn: $("filterAllBtn"),
    roundDurationLabel: $("roundDurationLabel"),
    roundSelect: $("roundSelect"),
    timeCurrent: $("timeCurrent"),
    timeTotal: $("timeTotal"),
    timeline: $("timeline"),
    timelineMarkers: $("timelineMarkers"),
    playBtn: $("playBtn"),
    playIcon: $("playIcon"),
    playText: $("playText"),
    restartBtn: $("restartBtn"),
    speedSelect: $("speedSelect"),
    statDuration: $("statDuration"),
    statEvents: $("statEvents"),
    statPlayers: $("statPlayers"),
    eventList: $("eventList"),
  };

  function clamp(value, min, max) {
    return Math.min(max, Math.max(min, value));
  }

  function fmtTime(seconds) {
    const total = Math.max(0, Math.floor(Number(seconds) || 0));
    const minutes = Math.floor(total / 60);
    const secs = total % 60;
    return `${String(minutes).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
  }

  function fmtBytes(bytes) {
    const value = Number(bytes) || 0;
    if (value >= 1024 * 1024) return `${(value / 1024 / 1024).toFixed(1)} MB`;
    if (value >= 1024) return `${(value / 1024).toFixed(1)} KB`;
    return `${value} B`;
  }

  function normalizeText(value) {
    const text = String(value ?? "");
    try {
      return text.normalize("NFKC").replace(/\s+/g, " ").trim();
    } catch (_err) {
      return text.trim();
    }
  }

  function teamRgba(team, alpha = 1) {
    const rgb = TEAM_RGB[Number(team)] || DEFAULT_RGB;
    return `rgba(${rgb[0]}, ${rgb[1]}, ${rgb[2]}, ${alpha})`;
  }

  function winnerShort(winner) {
    if (winner === "T") return "T 胜";
    if (winner === "CT") return "CT 胜";
    return "回合结束";
  }

  function winnerLabel(winner) {
    if (winner === "T") return "T 获胜";
    if (winner === "CT") return "CT 获胜";
    return "回合结束";
  }

  function reasonLabel(reason) {
    if (!reason) return "";
    return REASON_LABELS[reason] || reason;
  }

  function eventGlyph(type) {
    switch (type) {
      case "kill": return "✕";
      case "bomb_planted": return "包";
      case "bomb_defused": return "拆";
      case "bomb_exploded": return "爆";
      case "round_end": return "终";
      default: return "•";
    }
  }

  function showUploadError(message) {
    dom.uploadError.textContent = message;
    dom.uploadError.classList.remove("hidden");
  }

  function clearUploadError() {
    dom.uploadError.textContent = "";
    dom.uploadError.classList.add("hidden");
  }

  function showViewerError(message) {
    dom.viewerError.textContent = message;
    dom.viewerError.classList.remove("hidden");
  }

  function clearViewerError() {
    dom.viewerError.textContent = "";
    dom.viewerError.classList.add("hidden");
  }

  function setUploadStatus(message) {
    dom.uploadStatus.textContent = message || "";
  }

  function updateAnalyzeButton() {
    const supported = Boolean(state.uploadMeta && state.uploadMeta.supported);
    dom.analyzeBtn.disabled = state.analyzing || !state.jobId || !supported;
    dom.analyzeBtnText.textContent = state.analyzing ? "解析中，请稍候..." : "开始解析";
    dom.analyzeSpinner.classList.toggle("hidden", !state.analyzing);
  }

  function resetFileState() {
    state.jobId = null;
    state.uploadMeta = null;
    state.analyzing = false;
    dom.probeNote.classList.add("hidden");
    dom.probeNote.textContent = "";
    dom.probeNote.classList.remove("warn");
    dom.fileCard.classList.add("hidden");
    dom.dropZone.classList.remove("hidden");
    setUploadStatus("");
    updateAnalyzeButton();
  }

  async function readJson(response) {
    let data = null;
    try {
      data = await response.json();
    } catch (_err) {
      data = null;
    }
    if (!response.ok) {
      const message = data && data.error ? data.error : `请求失败（HTTP ${response.status}）`;
      throw new Error(message);
    }
    return data;
  }

  async function handleFile(file) {
    clearUploadError();
    resetFileState();

    if (!file) return;
    const lowerName = file.name.toLowerCase();
    const isZip = lowerName.endsWith(".zip");
    if (!isZip && !lowerName.endsWith(".dem")) {
      showUploadError("请选择 .dem 或 .zip 文件（CS2 demo）。");
      return;
    }

    dom.fileCard.classList.remove("hidden");
    dom.fileName.textContent = file.name;
    dom.fileMeta.textContent = `${fmtBytes(file.size)} · ${isZip ? "正在上传并解压 ZIP..." : "正在上传并读取 demo 信息..."}`;
    dom.dropZone.classList.add("hidden");
    state.uploading = true;
    setUploadStatus(isZip ? "正在上传并解压压缩包..." : "正在上传文件...");

    try {
      const form = new FormData();
      form.append("file", file);
      const response = await fetch("/api/upload", { method: "POST", body: form });
      const meta = await readJson(response);

      state.jobId = meta.job_id;
      state.uploadMeta = meta;
      dom.fileName.textContent = meta.original_filename || file.name;
      const mapText = meta.map_display_name ? `${meta.map_display_name} (${meta.map})` : (meta.map || "未知地图");
      dom.fileMeta.textContent = meta.archive
        ? `${fmtBytes(meta.upload_size || file.size)} ZIP · 解压后 ${fmtBytes(meta.size)} · ${mapText}`
        : `${fmtBytes(meta.size || file.size)} · ${mapText}`;

      dom.probeNote.classList.remove("hidden", "warn");
      const archiveText = meta.archive
        ? `已从 ZIP 解压出 ${normalizeText(meta.demo_filename || "demo")}${Number(meta.archive_demo_count) > 1 ? `（压缩包内有 ${meta.archive_demo_count} 个 .dem，已选择最大的）` : ""}。`
        : "";
      if (meta.supported) {
        dom.probeNote.textContent = `已读到 demo：${mapText}${meta.server_name ? " · " + meta.server_name : ""}。${archiveText}点击「开始解析」生成 2D 回合数据。`;
        setUploadStatus(meta.archive ? "ZIP 解压完成，可以开始解析。" : "上传完成，可以开始解析。");
      } else {
        dom.probeNote.classList.add("warn");
        dom.probeNote.textContent = `检测到地图 ${meta.map || "未知"}。第一版仅配置了 de_dust2，暂时无法解析这个 demo。${archiveText}`;
        setUploadStatus("地图暂不支持。");
      }
    } catch (error) {
      showUploadError(error.message || "上传失败，请重试。");
      dom.fileMeta.textContent = `${fmtBytes(file.size)} · 上传失败`;
      setUploadStatus("");
    } finally {
      state.uploading = false;
      updateAnalyzeButton();
    }
  }

  async function handleAnalyze() {
    if (state.analyzing || !state.jobId) return;
    clearUploadError();
    state.analyzing = true;
    updateAnalyzeButton();
    setUploadStatus("正在读取回合、玩家位置和事件，首次解析通常需要 5-20 秒...");

    try {
      const response = await fetch("/api/analyze", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          job_id: state.jobId,
          features: {
            map2d: { enabled: true },
            voice: { enabled: false },
            pov3d: { enabled: false },
          },
        }),
      });
      const manifest = await readJson(response);
      state.analyzing = false;
      setUploadStatus("");
      enterViewer(manifest);
    } catch (error) {
      state.analyzing = false;
      updateAnalyzeButton();
      setUploadStatus("");
      showUploadError(error.message || "解析失败，请查看服务端窗口日志。");
    }
  }

  function enterViewer(manifest, options = {}) {
    state.manifest = manifest;
    state.jobId = manifest.job_id || manifest.demo_id || state.jobId;
    state.fromLibrary = Boolean(options.fromLibrary || manifest.source === "library");
    state.focusSteamid = options.focusSteamid ? String(options.focusSteamid) : null;
    state.playerNames = {};
    state.selectedSids = new Set();
    state.filterEls = {};
    state.hudRefs = {};
    state.hudKey = "";
    state.c4State = null;
    (manifest.players || []).forEach((player) => {
      const sid = String(player.steamid);
      state.playerNames[sid] = normalizeText(player.name) || sid.slice(-4);
      state.selectedSids.add(sid);
    });
    if (state.focusSteamid && state.playerNames[state.focusSteamid]) {
      state.selectedSids = new Set([state.focusSteamid]);
    }

    dom.uploadPanel.classList.add("hidden");
    dom.viewerPanel.classList.remove("hidden");
    dom.resetBtn.textContent = state.fromLibrary ? "返回素材库" : "换一个 demo";
    clearViewerError();

    dom.viewerFile.textContent = normalizeText(manifest.filename || manifest.demo_filename || "demo");
    const mapName = manifest.map_config?.display_name || manifest.map || "未知地图";
    const parts = [
      mapName,
      `${manifest.round_count} 回合`,
      `${manifest.tickrate} tick`,
      `${(manifest.players || []).length} 位玩家`,
    ];
    const lib = manifest.library || {};
    if (lib.event || lib.team_a || lib.team_b) {
      const teams = lib.team_a && lib.team_b ? `${lib.team_a} vs ${lib.team_b}` : "";
      parts.push([lib.event, teams].filter(Boolean).join(" · "));
      if (lib.match_date) parts.push(lib.match_date);
    } else if (manifest.server_name) {
      parts.push(manifest.server_name);
    }
    dom.viewerMeta.textContent = parts.join(" · ");

    const canvasSize = Number(manifest.map_config?.radar_size) || 1024;
    dom.mapCanvas.width = canvasSize;
    dom.mapCanvas.height = canvasSize;

    dom.roundSelect.innerHTML = "";
    (manifest.rounds || []).forEach((round) => {
      const option = document.createElement("option");
      option.value = String(round.round);
      option.textContent = `第 ${round.round} 回合 · ${winnerShort(round.winner)} · ${fmtTime(round.duration)}`;
      dom.roundSelect.appendChild(option);
    });

    dom.statPlayers.textContent = String((manifest.players || []).length);

    state.mapImage = new Image();
    state.mapReady = false;
    state.mapImage.onload = () => {
      state.mapReady = true;
      draw();
    };
    state.mapImage.onerror = () => {
      showViewerError("地图底图加载失败，请检查 app/assets/maps/ 下的雷达图片。");
    };
    state.mapImage.src = manifest.map_config?.radar_url || `/assets/maps/${manifest.map_config?.radar_file || ""}`;

    const firstRound = (manifest.rounds && manifest.rounds[0] && manifest.rounds[0].round) || 1;
    dom.roundSelect.value = String(firstRound);
    loadRound(firstRound);
  }

  async function loadRound(roundNo) {
    if (!state.manifest || !state.jobId) return;
    clearViewerError();
    setPlaying(false);
    clearActiveEvent();
    state.currentRound = roundNo;
    state.roundData = null;
    state.time = 0;
    state.duration = 0;
    dom.canvasLoading.classList.remove("hidden");
    dom.canvasEmpty.classList.add("hidden");
    dom.eventList.innerHTML = "";
    dom.timelineMarkers.innerHTML = "";
    if (dom.lossBonusCard) dom.lossBonusCard.classList.add("hidden");
    state.lossKey = "";

    state.roundRequestId += 1;
    const requestId = state.roundRequestId;

    try {
      const response = await fetch(`/api/round/${state.jobId}/${roundNo}`);
      const data = await readJson(response);
      if (requestId !== state.roundRequestId) return;
      state.roundData = data;
      state.duration = Number(data.duration) || 0;
      state.time = 0;
      state.hudKey = "";
      state.c4State = null;
      buildHud(data);
      buildPlayerFilter(data);

      dom.roundSelect.value = String(roundNo);
      dom.mapRoundLabel.textContent = `第 ${roundNo} 回合`;
      dom.mapWinnerLabel.textContent = `${winnerLabel(data.winner)}${data.reason ? " · " + reasonLabel(data.reason) : ""}`;

      dom.timeTotal.textContent = fmtTime(state.duration);
      dom.timeline.max = String(state.duration || 1);
      dom.timeline.step = "0.001";
      dom.timeline.value = "0";
      dom.timeCurrent.textContent = fmtTime(0);

      dom.statDuration.textContent = fmtTime(state.duration);
      const eventCount = (data.events || []).length;
      dom.statEvents.textContent = String(eventCount);
      dom.roundDurationLabel.textContent = `共 ${fmtTime(state.duration)} · ${(data.frames || []).length} 帧`;

      buildEventList(data.events || []);
      buildTimelineMarkers(data.events || []);

      dom.canvasLoading.classList.add("hidden");
      if (!data.frames || !data.frames.length) {
        dom.canvasEmpty.classList.remove("hidden");
      } else {
        dom.canvasEmpty.classList.add("hidden");
      }
      draw();
    } catch (error) {
      if (requestId !== state.roundRequestId) return;
      dom.canvasLoading.classList.add("hidden");
      showViewerError(error.message || "回合数据加载失败。");
    }
  }

  function buildEventList(events) {
    dom.eventList.innerHTML = "";
    state.eventEls = [];
    state.activeEventIndex = -1;

    if (!events.length) {
      const empty = document.createElement("div");
      empty.className = "event-empty";
      empty.textContent = "这个回合没有记录到事件";
      dom.eventList.appendChild(empty);
      return;
    }

    events.forEach((event, index) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "event-item";
      button.dataset.index = String(index);

      const typeEl = document.createElement("span");
      typeEl.className = `event-type ${event.type || ""}`;
      typeEl.textContent = eventGlyph(event.type);

      const body = document.createElement("span");
      body.className = "event-body";

      const label = document.createElement("span");
      label.className = "event-label";
      label.textContent = normalizeText(event.label || event.type || "事件");
      body.appendChild(label);

      const rawDetail = event.type === "round_end"
        ? reasonLabel(event.detail) || event.detail
        : (event.detail || "");
      const detailText = normalizeText(rawDetail);
      if (detailText) {
        const detail = document.createElement("span");
        detail.className = "event-detail";
        detail.textContent = detailText;
        body.appendChild(detail);
      }

      const timeEl = document.createElement("span");
      timeEl.className = "event-time";
      timeEl.textContent = fmtTime(event.t);

      button.appendChild(typeEl);
      button.appendChild(body);
      button.appendChild(timeEl);
      button.addEventListener("click", () => seekToEvent(index));

      dom.eventList.appendChild(button);
      state.eventEls.push(button);
    });
  }

  function buildTimelineMarkers(events) {
    dom.timelineMarkers.innerHTML = "";
    if (!state.duration || state.duration <= 0) return;
    events.forEach((event) => {
      if (event.type === "round_end") return;
      if (typeof event.t !== "number" || event.x === null || event.x === undefined) return;
      const ratio = clamp(event.t / state.duration, 0, 1);
      const marker = document.createElement("span");
      marker.className = `timeline-marker ${event.type || ""}`;
      marker.style.left = `${ratio * 100}%`;
      marker.title = `${fmtTime(event.t)} ${normalizeText(event.label || "")}`;
      dom.timelineMarkers.appendChild(marker);
    });
  }

  function clearActiveEvent() {
    state.activeEventIndex = -1;
    state.eventEls.forEach((el) => el.classList.remove("is-active"));
  }

  function seekToEvent(index) {
    const events = state.roundData ? state.roundData.events || [] : [];
    const event = events[index];
    if (!event) return;
    setPlaying(false);
    state.time = clamp(Number(event.t) || 0, 0, state.duration || 0);
    resetMoneyDeltas();
    syncTimeline();
    draw();
    state.eventEls.forEach((el) => el.classList.remove("is-active"));
    state.activeEventIndex = index;
    if (state.eventEls[index]) {
      state.eventEls[index].classList.add("is-active");
    }
  }

  function syncTimeline() {
    dom.timeline.value = String(state.time);
    dom.timeCurrent.textContent = fmtTime(state.time);
  }

  function setPlaying(playing) {
    if (playing && !state.roundData) return;
    state.playing = Boolean(playing);
    dom.playIcon.textContent = state.playing ? "⏸" : "▶";
    dom.playText.textContent = state.playing ? "暂停" : "播放";

    if (state.playing) {
      if (state.time >= state.duration) {
        state.time = 0;
        resetMoneyDeltas();
        syncTimeline();
      }
      state.lastTs = performance.now();
      if (!state.rafId) {
        state.rafId = requestAnimationFrame(tick);
      }
    } else if (state.rafId) {
      cancelAnimationFrame(state.rafId);
      state.rafId = null;
    }
  }

  function tick(now) {
    state.rafId = null;
    if (!state.playing || !state.roundData) return;
    const dt = Math.min(0.25, Math.max(0, (now - state.lastTs) / 1000));
    state.lastTs = now;
    state.time = Math.min(state.duration, state.time + dt * state.speed);
    if (state.time >= state.duration) {
      state.time = state.duration;
      syncTimeline();
      draw();
      setPlaying(false);
      return;
    }
    syncTimeline();
    draw();
    state.rafId = requestAnimationFrame(tick);
  }

  function playerName(sid) {
    return state.playerNames[String(sid)] || String(sid).slice(-4);
  }

  function findFrameIndex(frames, time) {
    let lo = 0;
    let hi = frames.length - 1;
    let result = 0;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      if (frames[mid].t <= time) {
        result = mid;
        lo = mid + 1;
      } else {
        hi = mid - 1;
      }
    }
    return result;
  }

  function firstFrame(data) {
    return data && data.frames && data.frames.length ? data.frames[0] : null;
  }

  function stateOf(frame, sid) {
    return frame && frame.p ? frame.p[String(sid)] : null;
  }

  function teamOf(frame, sid) {
    const st = stateOf(frame, sid);
    return st ? Number(st[5]) || 0 : 0;
  }

  function teamClass(team) {
    return Number(team) === 3 ? "team-ct" : "team-t";
  }

  function buildHud(data) {
    const frame = firstFrame(data);
    const players = state.manifest && state.manifest.players ? state.manifest.players : [];
    state.hudRefs = {};
    dom.hudCtRow.innerHTML = "";
    dom.hudTRow.innerHTML = "";

    const ct = [];
    const t = [];
    players.forEach((player) => {
      const sid = String(player.steamid);
      const team = teamOf(frame, sid) || 3;
      (team === 3 ? ct : t).push(sid);
    });

    [ct, t].forEach((group, groupIndex) => {
      const row = groupIndex === 0 ? dom.hudCtRow : dom.hudTRow;
      const team = groupIndex === 0 ? 3 : 2;
      group.forEach((sid) => {
        const root = document.createElement("div");
        root.className = `hud-player ${teamClass(team)}`;
        root.dataset.sid = sid;
        root.title = "点击切换该玩家的轨迹显示";
        root.addEventListener("click", () => togglePlayer(sid));

        const top = document.createElement("div");
        top.className = "hud-player-top";
        const avatar = document.createElement("span");
        avatar.className = "hud-avatar";
        const name = playerName(sid);
        avatar.textContent = name.slice(0, 1).toUpperCase() || "?";
        const nameEl = document.createElement("span");
        nameEl.className = "hud-name";
        nameEl.textContent = name;
        nameEl.title = name;
        const hpEl = document.createElement("span");
        hpEl.className = "hud-hp";
        top.append(avatar, nameEl, hpEl);

        const mid = document.createElement("div");
        mid.className = "hud-player-mid";
        const moneyEl = document.createElement("span");
        moneyEl.className = "hud-money";
        const weaponEl = document.createElement("span");
        weaponEl.className = "hud-weapon";
        mid.append(moneyEl, weaponEl);

        const bot = document.createElement("div");
        bot.className = "hud-player-bot";
        const badgesEl = document.createElement("span");
        badgesEl.className = "hud-badges";
        const deltaEl = document.createElement("span");
        deltaEl.className = "hud-delta";
        bot.append(badgesEl, deltaEl);

        root.append(top, mid, bot);
        row.appendChild(root);

        const initial = stateOf(frame, sid);
        state.hudRefs[sid] = {
          root,
          hpEl,
          moneyEl,
          weaponEl,
          badgesEl,
          deltaEl,
          lastMoney: initial ? Number(initial[6]) || 0 : null,
          deltaTimer: null,
        };
      });
    });

    dom.hudCtAlive.textContent = `0/${ct.length || 5}`;
    dom.hudTAlive.textContent = `0/${t.length || 5}`;
    dom.hudC4.textContent = "C4 --";
    dom.hudC4.className = "hud-c4";
    if (frame) updateHud(frame, getC4State(state.time, frame));
  }

  function buildPlayerFilter(data) {
    const frame = firstFrame(data);
    const players = state.manifest && state.manifest.players ? state.manifest.players : [];
    const ordered = players
      .map((player) => {
        const sid = String(player.steamid);
        return { sid, team: teamOf(frame, sid) || 3 };
      })
      .sort((a, b) => {
        if (a.team === b.team) return 0;
        return a.team === 3 ? -1 : 1;
      });

    dom.playerFilter.innerHTML = "";
    state.filterEls = {};
    ordered.forEach(({ sid, team }) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `player-chip ${teamClass(team)}`;
      btn.dataset.sid = sid;
      btn.title = "点击单独查看此玩家轨迹；继续点击其他玩家可多选";
      const dot = document.createElement("span");
      dot.className = "chip-dot";
      const nameEl = document.createElement("span");
      nameEl.className = "chip-name";
      nameEl.textContent = playerName(sid);
      btn.append(dot, nameEl);
      btn.addEventListener("click", () => togglePlayer(sid));
      dom.playerFilter.appendChild(btn);
      state.filterEls[sid] = btn;
    });
    updateFilterUi();
  }

  function updateFilterUi() {
    const sids = Object.keys(state.playerNames);
    sids.forEach((sid) => {
      const el = state.filterEls[sid];
      if (!el) return;
      const on = state.selectedSids.has(sid);
      el.classList.toggle("is-selected", on);
      el.classList.toggle("is-unselected", !on);
      el.setAttribute("aria-pressed", on ? "true" : "false");
    });
    dom.filterCount.textContent = `${state.selectedSids.size}/${sids.length}`;
    dom.filterAllBtn.disabled = state.selectedSids.size >= sids.length;
  }

  function togglePlayer(sid) {
    sid = String(sid);
    if (!state.playerNames[sid]) return;

    const allSids = Object.keys(state.playerNames);
    const allSelected = allSids.length > 1 && state.selectedSids.size === allSids.length;

    // 默认全选时，第一次点击某个玩家 = 只查看该玩家；
    // 之后继续点击 = 多选/取消选择，未选中玩家的轨迹隐藏。
    if (allSelected && state.selectedSids.has(sid)) {
      state.selectedSids = new Set([sid]);
    } else if (state.selectedSids.has(sid)) {
      if (state.selectedSids.size <= 1) return;
      state.selectedSids.delete(sid);
    } else {
      state.selectedSids.add(sid);
    }
    updateFilterUi();
    draw();
  }

  function selectAllPlayers() {
    state.selectedSids = new Set(Object.keys(state.playerNames));
    updateFilterUi();
    draw();
  }

  function getC4State(time, current) {
    const c4 = state.roundData ? state.roundData.c4 : null;
    const out = { status: "none", sid: null, x: null, y: null, site: "", t: 0 };
    if (!c4) return out;

    out.status = c4.initial_carrier ? "carried" : "none";
    out.sid = c4.initial_carrier || null;
    (c4.events || []).forEach((ev) => {
      if (Number(ev.t) <= time + 0.001) {
        out.status = ev.state || out.status;
        out.sid = ev.sid || out.sid;
        out.x = ev.x;
        out.y = ev.y;
        out.site = ev.site || "";
        out.t = Number(ev.t) || 0;
      }
    });

    if (out.status === "carried" && out.sid) {
      const st = stateOf(current, out.sid);
      if (st && st[2]) {
        out.x = st[0];
        out.y = st[1];
      }
    }
    return out;
  }

  function c4Text(c4) {
    if (!c4 || c4.status === "none") return "C4 --";
    if (c4.status === "carried") return `C4 · ${c4.sid ? playerName(c4.sid) : "携带中"}`;
    if (c4.status === "dropped") return "C4 · 掉落";
    if (c4.status === "planted") return `C4 · ${c4.site ? c4.site + " 点" : "已安放"}`;
    if (c4.status === "defused") return "C4 · 已拆除";
    if (c4.status === "exploded") return "C4 · 已爆炸";
    return "C4 · --";
  }

  function updateHud(current, c4) {
    if (!current || !current.p) return;
    let ctAlive = 0;
    let tAlive = 0;
    let ctTotal = 0;
    let tTotal = 0;

    Object.keys(state.hudRefs).forEach((sid) => {
      const ref = state.hudRefs[sid];
      const st = current.p[sid];
      if (!st) {
        ref.root.classList.add("is-dead");
        return;
      }
      const alive = Boolean(st[2]);
      const hp = Number(st[3]) || 0;
      const team = Number(st[5]) || 3;
      ref.root.classList.toggle("is-dead", !alive);
      ref.root.classList.toggle("team-ct", team === 3);
      ref.root.classList.toggle("team-t", team !== 3);

      if (team === 3) {
        ctTotal += 1;
        if (alive) ctAlive += 1;
      } else {
        tTotal += 1;
        if (alive) tAlive += 1;
      }

      ref.hpEl.textContent = alive ? String(hp) : "阵亡";
      ref.hpEl.classList.toggle("low", alive && hp <= 25);

      const money = Number(st[6]) || 0;
      ref.moneyEl.textContent = `$${money}`;
      if (ref.lastMoney !== null && money !== ref.lastMoney) {
        const diff = money - ref.lastMoney;
        if (diff !== 0 && Math.abs(diff) >= 50) {
          ref.deltaEl.textContent = diff > 0 ? `+${diff}` : String(diff);
          ref.deltaEl.classList.toggle("down", diff < 0);
          clearTimeout(ref.deltaTimer);
          ref.deltaTimer = setTimeout(() => {
            ref.deltaEl.textContent = "";
          }, 1600);
        }
      }
      ref.lastMoney = money;

      const weapon = st[10] || st[11] || "—";
      ref.weaponEl.textContent = weapon;
      ref.weaponEl.title = weapon;

      const badges = [];
      if (Number(st[7]) > 0) badges.push('<span class="hud-badge armor">甲</span>');
      if (Number(st[8]) > 0) badges.push('<span class="hud-badge armor">盔</span>');
      if (Number(st[9]) > 0) badges.push('<span class="hud-badge kit">钳</span>');
      if (Number(st[17]) > 0) badges.push('<span class="hud-badge c4">C4</span>');
      if (Number(st[12]) > 0) badges.push(`<span class="hud-badge util-smoke">烟${Number(st[12])}</span>`);
      if (Number(st[13]) > 0) badges.push(`<span class="hud-badge util-flash">闪${Number(st[13])}</span>`);
      if (Number(st[14]) > 0) badges.push(`<span class="hud-badge util-he">雷${Number(st[14])}</span>`);
      if (Number(st[15]) > 0) badges.push(`<span class="hud-badge util-fire">火${Number(st[15])}</span>`);
      if (Number(st[16]) > 0) badges.push(`<span class="hud-badge util-decoy">诱${Number(st[16])}</span>`);
      ref.badgesEl.innerHTML = badges.join("");
    });

    dom.hudCtAlive.textContent = `${ctAlive}/${ctTotal || 5}`;
    dom.hudTAlive.textContent = `${tAlive}/${tTotal || 5}`;
    dom.hudC4.textContent = c4Text(c4);
    dom.hudC4.className = `hud-c4 is-${c4 ? c4.status : "none"}`;
  }

  function setLossPips(container, pips) {
    if (!container) return;
    if (container.children.length !== 5) {
      container.innerHTML = "";
      for (let i = 0; i < 5; i += 1) {
        const dot = document.createElement("span");
        dot.className = "loss-pip";
        container.appendChild(dot);
      }
    }
    const count = clamp((Number(pips) || 0) + 1, 1, 5);
    Array.from(container.children).forEach((dot, index) => {
      dot.classList.toggle("is-on", index < count);
    });
    container.title = `当前战败补偿档位：${count}/5`;
  }

  function renderLossTeam(side, info, ended, planted) {
    const row = side === "ct" ? dom.lossCtRow : dom.lossTRow;
    const pipsEl = side === "ct" ? dom.lossCtPips : dom.lossTPips;
    const textEl = side === "ct" ? dom.lossCtText : dom.lossTText;
    if (!row || !textEl || !info) return;

    const pips = ended ? info.after : info.before;
    setLossPips(pipsEl, pips);
    row.classList.remove("is-won");

    if (!ended) {
      const hasPlant = side === "t" && planted;
      const amount = hasPlant ? info.preview_with_plant : info.preview;
      textEl.textContent = `若本回合失败 +$${Number(amount).toLocaleString("en-US")}/人${hasPlant ? "（含下包 +$600）" : ""}`;
      return;
    }

    if (info.won) {
      row.classList.add("is-won");
      textEl.textContent = "本回合获胜 · 无战败补偿";
      return;
    }
    if (info.actual === null || info.actual === undefined) {
      textEl.textContent = "本回合已结束";
      return;
    }
    const plantNote = side === "t" && planted ? "（含下包 +$600）" : "";
    textEl.textContent = `本回合战败 +$${Number(info.actual).toLocaleString("en-US")}/人${plantNote}`;
  }

  function updateLossBonus(time) {
    const data = state.roundData;
    const lb = data && data.loss_bonus;
    if (!lb || !dom.lossBonusCard) {
      if (dom.lossBonusCard) dom.lossBonusCard.classList.add("hidden");
      return;
    }
    if (dom.lossBonusCard.classList.contains("hidden")) {
      dom.lossBonusCard.classList.remove("hidden");
    }

    const roundEnd = (data.events || []).find((event) => event.type === "round_end");
    const endT = roundEnd ? Number(roundEnd.t) || 0 : Number(data.duration) || state.duration || 0;
    const ended = time >= endT - 0.05;
    const planted = ended
      ? Boolean(lb.planted)
      : Boolean(state.c4State && state.c4State.status === "planted");
    const key = `${state.currentRound}:${ended ? 1 : 0}:${planted ? 1 : 0}:${lb.ct.before}:${lb.t.before}`;
    if (key === state.lossKey) return;
    state.lossKey = key;

    renderLossTeam("ct", lb.ct, ended, false);
    renderLossTeam("t", lb.t, ended, planted);
  }

  function resetMoneyDeltas() {
    Object.keys(state.hudRefs).forEach((sid) => {
      const ref = state.hudRefs[sid];
      if (!ref) return;
      ref.lastMoney = null;
      clearTimeout(ref.deltaTimer);
      ref.deltaEl.textContent = "";
    });
  }

  function draw() {
    const canvas = dom.mapCanvas;
    const ctx = canvas.getContext("2d");
    const width = canvas.width;
    const height = canvas.height;

    ctx.clearRect(0, 0, width, height);
    ctx.fillStyle = "#0a1017";
    ctx.fillRect(0, 0, width, height);

    if (state.mapReady && state.mapImage) {
      ctx.drawImage(state.mapImage, 0, 0, width, height);
    }

    if (!state.roundData || !state.roundData.frames || !state.roundData.frames.length) {
      return;
    }

    const frames = state.roundData.frames;
    const time = clamp(state.time, 0, state.duration || 0);
    const index = findFrameIndex(frames, time);
    const current = frames[index];
    const next = frames[Math.min(index + 1, frames.length - 1)];
    const span = next && next.t > current.t ? next.t - current.t : 0;
    const fraction = span > 0 ? clamp((time - current.t) / span, 0, 1) : 0;

    state.c4State = getC4State(time, current);
    updateLossBonus(time);

    if (state.showUtility) {
      drawUtility(ctx, time);
    }
    if (state.showEvents) {
      drawEvents(ctx, time);
    }
    if (state.showTrails) {
      drawTrails(ctx, frames, index, current);
    }
    if (state.showFires) {
      drawFires(ctx, time, current);
    }
    if (state.showAim) {
      drawAim(ctx, current, next, fraction);
    }

    drawPlayers(ctx, current, next, fraction);
    drawC4(ctx, time, current);
    if (state.showUtility) {
      drawVictims(ctx, time);
    }

    const c4Key = state.c4State
      ? `${state.c4State.status}:${state.c4State.sid || ""}:${state.c4State.site || ""}:${state.c4State.x ?? ""}:${state.c4State.y ?? ""}`
      : "";
    const hudKey = `${index}:${c4Key}`;
    if (hudKey !== state.hudKey) {
      state.hudKey = hudKey;
      updateHud(current, state.c4State);
    }
  }

  function drawTrails(ctx, frames, index, current) {
    ctx.save();
    ctx.lineWidth = 2.6;
    ctx.lineJoin = "round";
    ctx.lineCap = "round";

    const sids = Object.keys(current.p || {});
    sids.forEach((sid) => {
      if (!state.selectedSids.has(String(sid))) return;
      const points = [];
      for (let i = 0; i <= index; i += 1) {
        const stateAtFrame = frames[i].p ? frames[i].p[sid] : null;
        if (!stateAtFrame) continue;
        if (stateAtFrame[2]) {
          points.push([stateAtFrame[0], stateAtFrame[1]]);
        } else {
          break;
        }
      }
      const nowState = current.p ? current.p[sid] : null;
      if (nowState && nowState[2]) {
        const last = points[points.length - 1];
        if (!last || last[0] !== nowState[0] || last[1] !== nowState[1]) {
          points.push([nowState[0], nowState[1]]);
        }
      }
      if (points.length < 2) return;

      const team = nowState ? nowState[5] : 0;
      ctx.strokeStyle = teamRgba(team, 0.42);
      ctx.beginPath();
      ctx.moveTo(points[0][0], points[0][1]);
      for (let i = 1; i < points.length; i += 1) {
        ctx.lineTo(points[i][0], points[i][1]);
      }
      ctx.stroke();
    });
    ctx.restore();
  }

  function drawPlayers(ctx, current, next, fraction) {
    const sids = Object.keys(current.p || {});
    const alive = [];

    sids.forEach((sid) => {
      const cur = current.p[sid];
      if (!cur || !cur[2]) return;

      const nxt = next && next.p ? next.p[sid] : null;
      let x = cur[0];
      let y = cur[1];
      if (nxt && nxt[2]) {
        x = cur[0] + (nxt[0] - cur[0]) * fraction;
        y = cur[1] + (nxt[1] - cur[1]) * fraction;
      }

      const team = cur[5];
      const hp = Number(cur[3]) || 0;
      const selected = state.selectedSids.has(String(sid));
      const radius = 9;
      alive.push({ sid, x, y, team, hp, selected });

      ctx.save();
      ctx.globalAlpha = selected ? 1 : 0.32;

      // Soft outer aura
      ctx.beginPath();
      ctx.arc(x, y, radius + 5, 0, Math.PI * 2);
      ctx.fillStyle = teamRgba(team, 0.16);
      ctx.fill();

      // Player dot
      ctx.beginPath();
      ctx.arc(x, y, radius, 0, Math.PI * 2);
      ctx.fillStyle = teamRgba(team, 1);
      ctx.fill();
      ctx.lineWidth = 2.4;
      ctx.strokeStyle = "rgba(6, 10, 15, 0.92)";
      ctx.stroke();

      // Health bar
      const barWidth = 26;
      const barX = x - barWidth / 2;
      const barY = y - 25;
      ctx.fillStyle = "rgba(5, 9, 14, 0.88)";
      ctx.fillRect(barX, barY, barWidth, 4);
      const ratio = clamp(hp / 100, 0, 1);
      ctx.fillStyle = hp > 50 ? "#45d39a" : hp > 25 ? "#ffb454" : "#ff6b6b";
      ctx.fillRect(barX, barY, barWidth * ratio, 4);
      ctx.restore();
    });

    if (!state.showNames) return;

    const selectedAlive = alive.filter((player) => player.selected);
    if (!selectedAlive.length) return;

    const canvasWidth = ctx.canvas.width;
    const canvasHeight = ctx.canvas.height;
    const placed = [];
    const yOffsets = [-30, -49, -68, 12, 31, 50, -87];
    const xOffsets = [0, -38, 38, -76, 76];

    ctx.save();
    ctx.font = "600 15px 'Segoe UI', 'Microsoft YaHei', sans-serif";
    ctx.textAlign = "center";
    ctx.textBaseline = "bottom";

    selectedAlive.forEach((player) => {
      const name = playerName(player.sid);
      const label = name.length > 10 ? `${name.slice(0, 9)}...` : name;
      const textWidth = ctx.measureText(label).width;
      const boxW = textWidth + 8;
      const boxH = 19;

      let chosen = null;
      let fallback = null;
      for (const dy of yOffsets) {
        for (const dx of xOffsets) {
          const tx = player.x + dx;
          const ty = player.y + dy;
          const rect = {
            x: tx - boxW / 2,
            y: ty - boxH + 2,
            w: boxW,
            h: boxH,
          };
          if (rect.x < 4 || rect.y < 4 || rect.x + rect.w > canvasWidth - 4 || rect.y + rect.h > canvasHeight - 4) {
            continue;
          }
          if (!fallback) fallback = { dx, dy, rect };
          const overlaps = placed.some((other) => !(
            rect.x + rect.w < other.x ||
            rect.x > other.x + other.w ||
            rect.y + rect.h < other.y ||
            rect.y > other.y + other.h
          ));
          if (!overlaps) {
            chosen = { dx, dy, rect };
            break;
          }
        }
        if (chosen) break;
      }

      if (!chosen && fallback) chosen = fallback;
      if (!chosen) chosen = { dx: 0, dy: -30, rect: null };
      if (chosen.rect) placed.push(chosen.rect);

      const tx = player.x + chosen.dx;
      const ty = player.y + chosen.dy;

      if (chosen.dx !== 0 || chosen.dy !== -30) {
        ctx.strokeStyle = "rgba(230, 240, 250, 0.24)";
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(player.x, player.y - 8);
        ctx.lineTo(tx, ty + 1);
        ctx.stroke();
      }

      ctx.lineWidth = 4;
      ctx.strokeStyle = "rgba(4, 8, 12, 0.92)";
      ctx.strokeText(label, tx, ty);
      ctx.fillStyle = "#f1f6fc";
      ctx.fillText(label, tx, ty);
    });
    ctx.restore();
  }

  function drawAim(ctx, current, next, fraction) {
    const sids = Object.keys(current.p || {});
    ctx.save();
    ctx.lineWidth = 2.2;
    ctx.lineCap = "round";

    sids.forEach((sid) => {
      if (!state.selectedSids.has(String(sid))) return;
      const cur = current.p[sid];
      if (!cur || !cur[2]) return;
      const nxt = next && next.p ? next.p[sid] : null;
      let x = cur[0];
      let y = cur[1];
      if (nxt && nxt[2]) {
        x = cur[0] + (nxt[0] - cur[0]) * fraction;
        y = cur[1] + (nxt[1] - cur[1]) * fraction;
      }
      const rad = (Number(cur[4]) || 0) * Math.PI / 180;
      const dx = Math.cos(rad);
      const dy = -Math.sin(rad);
      const length = 34;
      const ex = x + dx * length;
      const ey = y + dy * length;

      ctx.strokeStyle = teamRgba(cur[5], 0.85);
      ctx.beginPath();
      ctx.moveTo(x + dx * 11, y + dy * 11);
      ctx.lineTo(ex, ey);
      ctx.stroke();

      const base = Math.atan2(dy, dx);
      const head = 7;
      ctx.beginPath();
      ctx.moveTo(ex, ey);
      ctx.lineTo(ex + Math.cos(base + Math.PI * 0.78) * head, ey + Math.sin(base + Math.PI * 0.78) * head);
      ctx.moveTo(ex, ey);
      ctx.lineTo(ex + Math.cos(base - Math.PI * 0.78) * head, ey + Math.sin(base - Math.PI * 0.78) * head);
      ctx.stroke();
    });
    ctx.restore();
  }

  function drawFires(ctx, time, current) {
    const fires = state.roundData ? state.roundData.fires || [] : [];
    if (!fires.length) return;

    ctx.save();
    ctx.lineCap = "round";
    fires.forEach((burst) => {
      const sid = String(burst.sid || "");
      if (!state.selectedSids.has(sid)) return;
      const t0 = Number(burst.t) || 0;
      const t1 = Number(burst.e) || t0;
      if (time < t0 - 0.02) return;
      const after = time - t1;
      if (after > 0.22) return;
      const alpha = time <= t1 ? 0.88 : Math.max(0, 1 - after / 0.22) * 0.88;

      let ox = Number(burst.x) || 0;
      let oy = Number(burst.y) || 0;
      const st = current && current.p ? current.p[sid] : null;
      if (st && st[2]) {
        ox = st[0];
        oy = st[1];
      }

      const rad = (Number(burst.angle) || 0) * Math.PI / 180;
      const dx = Math.cos(rad);
      const dy = -Math.sin(rad);
      const length = 240;

      ctx.strokeStyle = `rgba(255, 226, 140, ${alpha.toFixed(3)})`;
      ctx.lineWidth = 2.1;
      ctx.setLineDash([10, 8]);
      ctx.beginPath();
      ctx.moveTo(ox + dx * 12, oy + dy * 12);
      ctx.lineTo(ox + dx * length, oy + dy * length);
      ctx.stroke();
      ctx.setLineDash([]);

      ctx.fillStyle = `rgba(255, 240, 180, ${(alpha * 0.9).toFixed(3)})`;
      ctx.beginPath();
      ctx.arc(ox + dx * 15, oy + dy * 15, 2.2, 0, Math.PI * 2);
      ctx.fill();
    });
    ctx.restore();
  }

  function drawUtility(ctx, time) {
    const effects = state.roundData ? state.roundData.effects || [] : [];
    const grenades = state.roundData ? state.roundData.grenades || [] : [];

    // Grenade flight paths
    ctx.save();
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    grenades.forEach((g) => {
      const pts = g.points || [];
      if (!pts.length) return;
      const firstT = Number(pts[0][0]) || 0;
      const lastT = Number(pts[pts.length - 1][0]) || 0;
      if (time < firstT - 0.2) return;
      if (time > lastT + 2.2) return;

      const rgb = UTILITY_RGB[g.type] || [180, 190, 200];
      const active = time <= lastT + 0.5;
      const alpha = active ? 0.62 : Math.max(0, 0.62 * (1 - (time - (lastT + 0.5)) / 1.7));
      const trail = [];
      for (const point of pts) {
        if (Number(point[0]) <= time + 0.001) trail.push([Number(point[1]), Number(point[2])]);
        else break;
      }
      if (!trail.length) return;

      ctx.strokeStyle = `rgba(${rgb[0]}, ${rgb[1]}, ${rgb[2]}, ${alpha.toFixed(3)})`;
      ctx.lineWidth = 1.8;
      ctx.setLineDash([5, 6]);
      ctx.beginPath();
      ctx.moveTo(trail[0][0], trail[0][1]);
      for (let i = 1; i < trail.length; i += 1) {
        ctx.lineTo(trail[i][0], trail[i][1]);
      }
      ctx.stroke();
      ctx.setLineDash([]);

      const head = trail[trail.length - 1];
      ctx.fillStyle = `rgba(${rgb[0]}, ${rgb[1]}, ${rgb[2]}, ${alpha.toFixed(3)})`;
      ctx.beginPath();
      ctx.arc(head[0], head[1], 3, 0, Math.PI * 2);
      ctx.fill();
    });
    ctx.restore();

    // Active utility effects
    effects.forEach((eff) => {
      const t = Number(eff.t) || 0;
      const end = Number(eff.end) || t;
      if (time < t - 0.02) return;
      const x = Number(eff.x);
      const y = Number(eff.y);
      if (!Number.isFinite(x) || !Number.isFinite(y)) return;
      const duration = Math.max(0.05, end - t);
      const rgb = UTILITY_RGB[eff.type] || [180, 190, 200];

      if (eff.type === "smoke") {
        if (time > end + 0.6) return;
        const fadeIn = clamp((time - t) / 0.5, 0, 1);
        const fadeOut = time > end ? Math.max(0, 1 - (time - end) / 0.6) : 1;
        const alpha = 0.46 * fadeIn * fadeOut;
        if (alpha <= 0) return;
        const radius = 46;
        const grad = ctx.createRadialGradient(x, y, radius * 0.15, x, y, radius);
        grad.addColorStop(0, `rgba(${rgb[0]}, ${rgb[1]}, ${rgb[2]}, ${(alpha * 1.15).toFixed(3)})`);
        grad.addColorStop(0.72, `rgba(${rgb[0] - 18}, ${rgb[1] - 18}, ${rgb[2] - 18}, ${(alpha * 0.9).toFixed(3)})`);
        grad.addColorStop(1, `rgba(${rgb[0] - 24}, ${rgb[1] - 24}, ${rgb[2] - 24}, 0)`);
        ctx.fillStyle = grad;
        ctx.beginPath();
        ctx.arc(x, y, radius, 0, Math.PI * 2);
        ctx.fill();
      } else if (eff.type === "fire") {
        if (time > end + 0.2) return;
        const fade = time > end ? Math.max(0, 1 - (time - end) / 0.2) : 1;
        const pulse = 1 + 0.05 * Math.sin(time * 11 + x * 0.1);
        const radius = 44 * pulse;
        const alpha = 0.52 * fade;
        const grad = ctx.createRadialGradient(x, y, 4, x, y, radius);
        grad.addColorStop(0, `rgba(255, 174, 90, ${(alpha * 1.2).toFixed(3)})`);
        grad.addColorStop(0.55, `rgba(255, 112, 67, ${(alpha * 0.9).toFixed(3)})`);
        grad.addColorStop(1, "rgba(255, 80, 40, 0)");
        ctx.fillStyle = grad;
        ctx.beginPath();
        ctx.arc(x, y, radius, 0, Math.PI * 2);
        ctx.fill();
      } else if (eff.type === "he") {
        const progress = (time - t) / duration;
        if (progress < 0 || progress > 1) return;
        const radius = 12 + 58 * progress;
        const alpha = 0.8 * (1 - progress);
        ctx.strokeStyle = `rgba(${rgb[0]}, ${rgb[1]}, ${rgb[2]}, ${alpha.toFixed(3)})`;
        ctx.lineWidth = 3;
        ctx.beginPath();
        ctx.arc(x, y, radius, 0, Math.PI * 2);
        ctx.stroke();
        ctx.fillStyle = `rgba(${rgb[0]}, ${rgb[1]}, ${rgb[2]}, ${(alpha * 0.18).toFixed(3)})`;
        ctx.fill();
      } else if (eff.type === "flash") {
        const progress = (time - t) / duration;
        if (progress < 0 || progress > 1) return;
        const alpha = 0.9 * (1 - progress);
        const radius = 14 + 74 * progress;
        ctx.strokeStyle = `rgba(${rgb[0]}, ${rgb[1]}, ${rgb[2]}, ${alpha.toFixed(3)})`;
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.arc(x, y, radius, 0, Math.PI * 2);
        ctx.stroke();
        ctx.fillStyle = `rgba(${rgb[0]}, ${rgb[1]}, ${rgb[2]}, ${(alpha * 0.16).toFixed(3)})`;
        ctx.beginPath();
        ctx.arc(x, y, radius * 0.55, 0, Math.PI * 2);
        ctx.fill();
        ctx.strokeStyle = `rgba(255, 248, 200, ${(alpha * 0.8).toFixed(3)})`;
        ctx.lineWidth = 1.5;
        for (let k = 0; k < 8; k += 1) {
          const angle = k * Math.PI / 4 + (time - t) * 0.4;
          const r1 = 8 + progress * 22;
          const r2 = r1 + 10 + progress * 18;
          ctx.beginPath();
          ctx.moveTo(x + Math.cos(angle) * r1, y + Math.sin(angle) * r1);
          ctx.lineTo(x + Math.cos(angle) * r2, y + Math.sin(angle) * r2);
          ctx.stroke();
        }
      } else if (eff.type === "decoy") {
        if (time > end + 0.2) return;
        const pulse = 1 + 0.12 * Math.sin(time * 9);
        ctx.strokeStyle = `rgba(${rgb[0]}, ${rgb[1]}, ${rgb[2]}, 0.55)`;
        ctx.lineWidth = 2;
        ctx.setLineDash([4, 5]);
        ctx.beginPath();
        ctx.arc(x, y, 28 * pulse, 0, Math.PI * 2);
        ctx.stroke();
        ctx.setLineDash([]);
        ctx.fillStyle = `rgba(${rgb[0]}, ${rgb[1]}, ${rgb[2]}, 0.12)`;
        ctx.fill();
      }
    });
  }

  function drawVictims(ctx, time) {
    const blind = state.roundData ? state.roundData.blind || [] : [];
    const hurts = state.roundData ? state.roundData.hurts || [] : [];

    ctx.save();
    blind.forEach((ev) => {
      const t = Number(ev.t) || 0;
      const duration = Number(ev.duration) || 0;
      if (time < t || time > t + duration) return;
      const x = Number(ev.x);
      const y = Number(ev.y);
      if (!Number.isFinite(x) || !Number.isFinite(y)) return;
      const remain = duration - (time - t);
      const alpha = clamp(remain / Math.max(0.3, duration), 0, 1);
      ctx.strokeStyle = `rgba(255, 244, 190, ${(0.85 * alpha).toFixed(3)})`;
      ctx.lineWidth = 2.4;
      ctx.beginPath();
      ctx.arc(x, y, 18 + 4 * Math.sin(time * 8), 0, Math.PI * 2);
      ctx.stroke();
      ctx.fillStyle = `rgba(255, 244, 190, ${(0.14 * alpha).toFixed(3)})`;
      ctx.fill();
      ctx.fillStyle = `rgba(255, 248, 215, ${(0.9 * alpha).toFixed(3)})`;
      ctx.font = "700 11px 'Segoe UI', 'Microsoft YaHei', sans-serif";
      ctx.textAlign = "center";
      ctx.textBaseline = "bottom";
      ctx.fillText("闪", x, y - 24);
    });

    hurts.forEach((ev) => {
      const t = Number(ev.t) || 0;
      if (time < t || time > t + 0.9) return;
      const x = Number(ev.x);
      const y = Number(ev.y);
      if (!Number.isFinite(x) || !Number.isFinite(y)) return;
      const remain = 1 - (time - t) / 0.9;
      const alpha = clamp(remain, 0, 1);
      const dmg = Number(ev.dmg) || 0;
      ctx.strokeStyle = `rgba(255, 107, 107, ${(0.85 * alpha).toFixed(3)})`;
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.arc(x, y, 15 + (1 - remain) * 8, 0, Math.PI * 2);
      ctx.stroke();
      if (dmg > 0) {
        ctx.fillStyle = `rgba(255, 176, 176, ${(0.95 * alpha).toFixed(3)})`;
        ctx.font = "700 11px 'Segoe UI', 'Microsoft YaHei', sans-serif";
        ctx.textAlign = "left";
        ctx.textBaseline = "middle";
        ctx.fillText(`-${dmg}`, x + 16, y - 8);
      }
    });
    ctx.restore();
  }

  function drawC4(ctx, time, current) {
    const c4 = state.c4State;
    if (!c4 || c4.status === "none") return;
    const x = Number(c4.x);
    const y = Number(c4.y);
    if (!Number.isFinite(x) || !Number.isFinite(y)) return;

    ctx.save();
    if (c4.status === "carried") {
      const size = 6;
      ctx.translate(x + 15, y - 16);
      ctx.rotate(Math.PI / 4);
      ctx.fillStyle = "#ffb454";
      ctx.strokeStyle = "rgba(7, 11, 16, 0.9)";
      ctx.lineWidth = 1.8;
      ctx.fillRect(-size, -size, size * 2, size * 2);
      ctx.strokeRect(-size, -size, size * 2, size * 2);
      ctx.restore();
      return;
    }

    if (c4.status === "planted" || c4.status === "dropped") {
      const pulse = 0.5 + 0.5 * Math.sin(time * 6);
      ctx.strokeStyle = `rgba(255, 138, 61, ${(0.25 + pulse * 0.35).toFixed(3)})`;
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.arc(x, y, 18 + pulse * 7, 0, Math.PI * 2);
      ctx.stroke();
    }

    const isDefused = c4.status === "defused";
    const isExploded = c4.status === "exploded";
    let color = "#ff8a3d";
    let glyph = c4.site || "C4";
    if (isDefused) {
      color = "#45d39a";
      glyph = "拆";
    } else if (isExploded) {
      color = "#ff7043";
      glyph = "爆";
    }

    const size = 12;
    ctx.translate(x, y);
    ctx.rotate(Math.PI / 4);
    ctx.fillStyle = color;
    ctx.strokeStyle = "rgba(7, 11, 16, 0.9)";
    ctx.lineWidth = 2.2;
    ctx.fillRect(-size, -size, size * 2, size * 2);
    ctx.strokeRect(-size, -size, size * 2, size * 2);
    ctx.rotate(-Math.PI / 4);
    ctx.fillStyle = "#091016";
    ctx.font = "800 12px 'Segoe UI', sans-serif";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(glyph, 0, 1);

    if (isExploded) {
      const age = time - (Number(c4.t) || 0);
      if (age >= 0 && age <= 1.6) {
        const p = age / 1.6;
        ctx.strokeStyle = `rgba(255, 112, 67, ${(0.8 * (1 - p)).toFixed(3)})`;
        ctx.lineWidth = 3;
        ctx.beginPath();
        ctx.arc(0, 0, 24 + 70 * p, 0, Math.PI * 2);
        ctx.stroke();
      }
    }
    ctx.restore();
  }

  function drawEvents(ctx, time) {
    const events = state.roundData ? state.roundData.events || [] : [];
    events.forEach((event) => {
      if (event.type !== "kill") return;
      if (event.x === null || event.x === undefined || event.y === null || event.y === undefined) return;
      const age = time - Number(event.t || 0);
      if (age < 0 || age > 9) return;

      const alpha = age <= 1.8 ? 1 : Math.max(0.18, 1 - (age - 1.8) / 7.2);
      const x = Number(event.x);
      const y = Number(event.y);
      const size = 7;
      ctx.save();
      ctx.globalAlpha = alpha;
      ctx.strokeStyle = "#ff6b6b";
      ctx.lineWidth = 3;
      ctx.beginPath();
      ctx.moveTo(x - size, y - size);
      ctx.lineTo(x + size, y + size);
      ctx.moveTo(x + size, y - size);
      ctx.lineTo(x - size, y + size);
      ctx.stroke();
      ctx.restore();
    });
  }

  function initControls() {
    dom.dropZone.addEventListener("click", () => dom.fileInput.click());
    dom.dropZone.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        dom.fileInput.click();
      }
    });
    dom.fileInput.addEventListener("change", () => {
      if (dom.fileInput.files && dom.fileInput.files[0]) {
        handleFile(dom.fileInput.files[0]);
      }
    });

    ["dragenter", "dragover"].forEach((name) => {
      dom.dropZone.addEventListener(name, (event) => {
        event.preventDefault();
        event.stopPropagation();
        dom.dropZone.classList.add("dragover");
      });
    });
    ["dragleave", "drop"].forEach((name) => {
      dom.dropZone.addEventListener(name, (event) => {
        event.preventDefault();
        event.stopPropagation();
        dom.dropZone.classList.remove("dragover");
      });
    });
    dom.dropZone.addEventListener("drop", (event) => {
      const files = event.dataTransfer && event.dataTransfer.files;
      if (files && files[0]) handleFile(files[0]);
    });

    dom.changeFileBtn.addEventListener("click", () => {
      dom.fileInput.value = "";
      dom.fileInput.click();
    });
    dom.analyzeBtn.addEventListener("click", handleAnalyze);
    dom.resetBtn.addEventListener("click", () => {
      if (state.fromLibrary) {
        window.location.href = "/library";
      } else {
        window.location.reload();
      }
    });

    dom.roundSelect.addEventListener("change", () => {
      const roundNo = Number(dom.roundSelect.value);
      if (roundNo) loadRound(roundNo);
    });

    dom.playBtn.addEventListener("click", () => {
      clearActiveEvent();
      setPlaying(!state.playing);
    });
    dom.restartBtn.addEventListener("click", () => {
      state.time = 0;
      resetMoneyDeltas();
      syncTimeline();
      draw();
    });
    dom.speedSelect.addEventListener("change", () => {
      state.speed = Number(dom.speedSelect.value) || 1;
      if (state.playing) state.lastTs = performance.now();
    });
    dom.timeline.addEventListener("input", () => {
      clearActiveEvent();
      state.time = clamp(Number(dom.timeline.value) || 0, 0, state.duration || 0);
      resetMoneyDeltas();
      if (state.playing) state.lastTs = performance.now();
      syncTimeline();
      draw();
    });

    dom.toggleTrails.addEventListener("change", () => {
      state.showTrails = dom.toggleTrails.checked;
      draw();
    });
    dom.toggleNames.addEventListener("change", () => {
      state.showNames = dom.toggleNames.checked;
      draw();
    });
    dom.toggleEvents.addEventListener("change", () => {
      state.showEvents = dom.toggleEvents.checked;
      draw();
    });
    dom.toggleAim.addEventListener("change", () => {
      state.showAim = dom.toggleAim.checked;
      draw();
    });
    dom.toggleFires.addEventListener("change", () => {
      state.showFires = dom.toggleFires.checked;
      draw();
    });
    dom.toggleUtility.addEventListener("change", () => {
      state.showUtility = dom.toggleUtility.checked;
      draw();
    });
    dom.filterAllBtn.addEventListener("click", selectAllPlayers);
  }

  async function openLibraryDemo(demoId, focusSteamid) {
    clearUploadError();
    try {
      const response = await fetch(`/api/library/demos/${encodeURIComponent(demoId)}`, { cache: "no-store" });
      const data = await readJson(response);
      if (data.status !== "ready") {
        const message = data.status === "error"
          ? `素材解析失败：${data.parse_error || "未知错误"}`
          : "这个素材还在解析中，请稍后再从素材库打开。";
        throw new Error(message);
      }
      enterViewer(data, { fromLibrary: true, focusSteamid });
    } catch (error) {
      dom.viewerPanel.classList.add("hidden");
      dom.uploadPanel.classList.remove("hidden");
      showUploadError(error.message || "素材加载失败。");
    }
  }

  initControls();

  const params = new URLSearchParams(window.location.search);
  const libraryDemo = params.get("demo");
  if (libraryDemo) {
    openLibraryDemo(libraryDemo, params.get("focus"));
  }
})();