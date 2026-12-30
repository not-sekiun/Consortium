(() => {
  "use strict";

  const API_BASE = "/repository/api";
  const CORE_API = "/api";
  const ARCHIVE_RE = /\.(zip|tar|tar\.gz|tgz|tar\.bz2|tbz2|tar\.xz|txz)$/i;
  // Image, PDF, audio and video previews fetch the whole file into a Blob (the API
  // token travels in a header, which a plain media src cannot send). Above this size
  // the preview asks before fetching and thumbnails are not loaded at all.
  const LARGE_PREVIEW_BYTES = 50 * 1024 * 1024;
  const BLOB_PREVIEW_MODES = new Set(["image", "pdf", "video", "audio"]);

  const REPO_META = {
    assets: {
      label: "Assets",
      singular: "Asset",
      desc: "Operator-uploaded files and tool directories",
      events: ["ASSET_CREATED", "ASSET_UPDATED", "ASSET_DELETED"],
    },
    artifacts: {
      label: "Artifacts",
      singular: "Artifact",
      desc: "Files and outputs collected from agents",
      events: ["ARTIFACT_CREATED", "ARTIFACT_UPDATED", "ARTIFACT_DELETED"],
    },
    payloads: {
      label: "Payloads",
      singular: "Payload",
      desc: "Generated agent payloads and build metadata",
      events: ["PAYLOAD_CREATED", "PAYLOAD_UPDATED", "PAYLOAD_DELETED"],
    },
  };

  const CATEGORIES = [
    { id: "all", label: "All Items" },
    { id: "directory", label: "Folders" },
    { id: "image", label: "Images" },
    { id: "code", label: "Code & Config" },
    { id: "document", label: "Documents & Data" },
    { id: "media", label: "Audio & Video" },
    { id: "archive", label: "Archives" },
    { id: "binary", label: "Binaries" },
    { id: "missing", label: "Missing on Disk" },
  ];

  const SIDEBAR_DEFAULTS = {
    sidebar: {
      defaultWidth: 216,
      minWidth: 160,
      maxWidth: 400,
      snapThreshold: 10,
      hideThreshold: 90,
      widthKey: "consortium_repo_sidebar_w",
      openKey: "consortium_repo_sidebar_open",
    },
    inspector: {
      defaultWidth: 312,
      minWidth: 240,
      maxWidth: 540,
      snapThreshold: 10,
      hideThreshold: 130,
      widthKey: "consortium_repo_inspector_w",
      openKey: "consortium_repo_inspector_open",
    },
  };

  function loadStoredWidth(cfg) {
    const raw = Number(localStorage.getItem(cfg.widthKey));
    if (!Number.isFinite(raw) || raw < cfg.minWidth || raw > cfg.maxWidth) {
      return cfg.defaultWidth;
    }
    return Math.round(raw);
  }

  function loadStoredOpen(cfg) {
    const raw = localStorage.getItem(cfg.openKey);
    return raw === null ? true : raw === "true";
  }

  const state = {
    token: null,
    remember: false,
    session: null,
    activeRepo: "assets",
    repos: { assets: [], artifacts: [], payloads: [] },
    repoLoaded: { assets: false, artifacts: false, payloads: false },
    // When inside a directory resource: { repo, resource, subpath, entries }
    dirContext: null,
    category: "all",
    search: "",
    sortField: "name",
    sortAsc: true,
    viewMode: localStorage.getItem("consortium_repo_view") || "list",
    sidebarOpen: loadStoredOpen(SIDEBAR_DEFAULTS.sidebar),
    sidebarWidth: loadStoredWidth(SIDEBAR_DEFAULTS.sidebar),
    inspectorOpen: loadStoredOpen(SIDEBAR_DEFAULTS.inspector),
    inspectorWidth: loadStoredWidth(SIDEBAR_DEFAULTS.inspector),
    selectedKeys: new Set(),
    lastSelectedKey: null,
    editingResourceId: null,
    md5Cache: new Map(), // key -> checksum string
    thumbCache: new Map(), // key -> objectURL
    activeDragItems: null,
    externalDragDepth: 0,
    uploadQueue: [],
    instantDrop: localStorage.getItem("consortium_repo_instant_drop") !== "false",
    preview: null, // { item, mode, blobUrl, textData, hexOffset, archiveEntries, ... }
    ws: null,
    wsReconnectTimer: null,
    wsRefreshTimer: null,
    wsRefreshRepos: new Set(), // repositories with changes that are not loaded yet
    confirmCallback: null,
  };

  const $ = (id) => document.getElementById(id);

  // ---------------------------------------------------------------------------
  // Formatting & Safety Helpers
  // ---------------------------------------------------------------------------

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatBytes(bytes) {
    if (bytes === null || bytes === undefined) return "—";
    if (bytes === 0) return "0 B";
    const units = ["B", "KB", "MB", "GB", "TB"];
    let val = Number(bytes);
    let idx = 0;
    while (val >= 1024 && idx < units.length - 1) {
      val /= 1024;
      idx++;
    }
    return `${val >= 100 || idx === 0 ? val.toFixed(0) : val.toFixed(1)} ${units[idx]}`;
  }

  function formatRelativeTime(iso) {
    if (!iso) return "—";
    const date = typeof iso === "number" ? new Date(iso * 1000) : new Date(iso);
    if (Number.isNaN(date.getTime())) return "—";
    const diffSec = Math.round((Date.now() - date.getTime()) / 1000);
    if (Math.abs(diffSec) < 45) return "just now";
    const mins = Math.round(diffSec / 60);
    if (Math.abs(mins) < 60) return `${mins}m ago`;
    const hours = Math.round(mins / 60);
    if (Math.abs(hours) < 24) return `${hours}h ago`;
    const days = Math.round(hours / 24);
    if (Math.abs(days) < 30) return `${days}d ago`;
    return date.toLocaleDateString();
  }

  function formatExactTime(iso) {
    if (!iso) return "—";
    const date = typeof iso === "number" ? new Date(iso * 1000) : new Date(iso);
    if (Number.isNaN(date.getTime())) return "—";
    return date.toLocaleString();
  }

  function getFileExt(name) {
    const base = String(name || "").split(/[\\/]/).pop() || "";
    const idx = base.lastIndexOf(".");
    if (idx <= 0 || idx === base.length - 1) return "";
    return base.slice(idx + 1).toLowerCase();
  }

  function itemKey(item) {
    if (item._isSubEntry) {
      return `${item._repo}:${item._parentResourceId}:${item.rel_path}`;
    }
    return `${item._repo}:${item.resource_id}`;
  }

  function canRepo(repo, action) {
    return Boolean(state.session?.permissions?.repositories?.[repo]?.[action]);
  }

  function toast(message, type = "info") {
    const stack = $("toast-stack");
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = message;
    stack.appendChild(el);
    setTimeout(() => {
      el.style.opacity = "0";
      el.style.transition = "opacity 0.2s ease";
      setTimeout(() => el.remove(), 220);
    }, 3600);
  }

  async function copyText(text, label = "Copied to clipboard") {
    try {
      await navigator.clipboard.writeText(text);
      toast(label, "success");
    } catch {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      ta.remove();
      toast(label, "success");
    }
  }

  // ---------------------------------------------------------------------------
  // SVG Icon Library
  // ---------------------------------------------------------------------------

  const UI_ICONS = {
    preview: `<svg viewBox="0 0 16 16" fill="none"><path d="M1.8 8s2.4-4.2 6.2-4.2S14.2 8 14.2 8s-2.4 4.2-6.2 4.2S1.8 8 1.8 8z" stroke="currentColor" stroke-width="1.4"/><circle cx="8" cy="8" r="1.8" stroke="currentColor" stroke-width="1.4"/></svg>`,
    download: `<svg viewBox="0 0 16 16" fill="none"><path d="M8 2.5v7.5m0 0L5.2 7.2M8 10l2.8-2.8M2.5 11.5v1a1.2 1.2 0 001.2 1.2h8.6a1.2 1.2 0 001.2-1.2v-1" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg>`,
    trash: `<svg viewBox="0 0 16 16" fill="none"><path d="M3 4.5h10M6 4.5V3.2A1 1 0 017 2.2h2a1 1 0 011 1v1.3M4.5 4.5l.6 8.2a1.2 1.2 0 001.2 1.1h3.4a1.2 1.2 0 001.2-1.1l.6-8.2" stroke="currentColor" stroke-width="1.35" stroke-linecap="round" stroke-linejoin="round"/></svg>`,
    copy: `<svg viewBox="0 0 16 16" fill="none"><rect x="5.5" y="5.5" width="7.5" height="7.5" rx="1.2" stroke="currentColor" stroke-width="1.35"/><path d="M10.5 5.5V4a1.2 1.2 0 00-1.2-1.2H4A1.2 1.2 0 002.8 4v5.3A1.2 1.2 0 004 10.5h1.5" stroke="currentColor" stroke-width="1.35"/></svg>`,
    close: `<svg viewBox="0 0 14 14" fill="none"><path d="M3.5 3.5l7 7M10.5 3.5l-7 7" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/></svg>`,
    folder: `<svg viewBox="0 0 16 16" fill="none"><path d="M2.2 4.8A1.3 1.3 0 013.5 3.5h3l1.2 1.3h4.8a1.3 1.3 0 011.3 1.3v5.4a1.3 1.3 0 01-1.3 1.3h-9a1.3 1.3 0 01-1.3-1.3V4.8z" stroke="currentColor" stroke-width="1.3"/></svg>`,
    file: `<svg viewBox="0 0 16 16" fill="none"><path d="M4.2 2.2h5l3.1 3.1v7.5a1 1 0 01-1 1H4.2a1 1 0 01-1-1V3.2a1 1 0 011-1z" stroke="currentColor" stroke-width="1.3"/><path d="M9.2 2.2v3.1h3.1" stroke="currentColor" stroke-width="1.3"/></svg>`,
    sortAsc: `<svg viewBox="0 0 16 16" fill="none"><path d="M8 12.5v-9m0 0L4.8 6.7M8 3.5l3.2 3.2" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg>`,
    sortDesc: `<svg viewBox="0 0 16 16" fill="none"><path d="M8 3.5v9m0 0l-3.2-3.2M8 12.5l3.2-3.2" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg>`,
  };

  function categoryIconSvg(category, previewKind) {
    if (category === "directory" || previewKind === "directory") {
      return `<svg viewBox="0 0 24 24" fill="none"><path d="M3.5 7.5A2.5 2.5 0 016 5h4.2l2 2.2H18A2.5 2.5 0 0120.5 9.7v7.8A2.5 2.5 0 0118 20H6a2.5 2.5 0 01-2.5-2.5v-10z" fill="currentColor" opacity="0.18" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/></svg>`;
    }
    if (category === "image" || previewKind === "image") {
      return `<svg viewBox="0 0 24 24" fill="none"><rect x="3.5" y="4.5" width="17" height="15" rx="2.5" stroke="currentColor" stroke-width="1.6"/><circle cx="9" cy="10" r="1.6" fill="currentColor"/><path d="M4.5 17l4.8-4.8 3.2 3.2 2.5-2.5 4.5 4.5" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
    }
    if (category === "code" || previewKind === "code" || previewKind === "json" || previewKind === "html") {
      return `<svg viewBox="0 0 24 24" fill="none"><path d="M8.5 8L4.5 12l4 4M15.5 8l4 4-4 4M13.5 5.5l-3 13" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
    }
    if (previewKind === "pdf") {
      return `<svg viewBox="0 0 24 24" fill="none"><path d="M6.5 3.5h7.2l4.8 4.8V19a1.5 1.5 0 01-1.5 1.5h-10.5A1.5 1.5 0 015 19V5a1.5 1.5 0 011.5-1.5z" stroke="currentColor" stroke-width="1.6"/><path d="M13.5 3.5V8.5H18.5" stroke="currentColor" stroke-width="1.6"/><path d="M8.5 14h7M8.5 17h4.5" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg>`;
    }
    if (category === "media" || previewKind === "video" || previewKind === "audio") {
      return `<svg viewBox="0 0 24 24" fill="none"><circle cx="12" cy="12" r="8.5" stroke="currentColor" stroke-width="1.6"/><path d="M10 8.8l5.5 3.2-5.5 3.2V8.8z" fill="currentColor"/></svg>`;
    }
    if (category === "archive" || previewKind === "archive") {
      return `<svg viewBox="0 0 24 24" fill="none"><rect x="4" y="4" width="16" height="16" rx="2.5" stroke="currentColor" stroke-width="1.6"/><path d="M12 4v16M10 7.5h2M12 10.5h2M10 13.5h2" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg>`;
    }
    if (category === "document" || previewKind === "markdown" || previewKind === "csv" || previewKind === "text") {
      return `<svg viewBox="0 0 24 24" fill="none"><path d="M6.5 3.5h7.2l4.8 4.8V19a1.5 1.5 0 01-1.5 1.5h-10.5A1.5 1.5 0 015 19V5a1.5 1.5 0 011.5-1.5z" stroke="currentColor" stroke-width="1.6"/><path d="M8.5 11.5h7M8.5 14.8h7M8.5 18h4" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg>`;
    }
    if (category === "missing") {
      return `<svg viewBox="0 0 24 24" fill="none"><path d="M12 4L2.8 19.5h18.4L12 4z" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/><path d="M12 10v4.2M12 17.2h.01" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>`;
    }
    return `<svg viewBox="0 0 24 24" fill="none"><rect x="4.5" y="4.5" width="15" height="15" rx="2.5" stroke="currentColor" stroke-width="1.6"/><path d="M8.5 9.5h2v5h-2zM13.5 9.5h2v5h-2z" fill="currentColor" opacity="0.65"/></svg>`;
  }

  function repoIconSvg(repo) {
    if (repo === "assets") {
      return `<svg viewBox="0 0 18 18" fill="none"><path d="M3 5.5A1.5 1.5 0 014.5 4h3.1l1.4 1.5h4.5A1.5 1.5 0 0115 7v6a1.5 1.5 0 01-1.5 1.5h-9A1.5 1.5 0 013 13V5.5z" stroke="currentColor" stroke-width="1.4"/></svg>`;
    }
    if (repo === "artifacts") {
      return `<svg viewBox="0 0 18 18" fill="none"><path d="M9 2.3l6 3.3v6.8L9 15.7l-6-3.3V5.6L9 2.3z" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"/><path d="M9 9v6.7M9 9l6-3.4M9 9L3 5.6" stroke="currentColor" stroke-width="1.3"/></svg>`;
    }
    return `<svg viewBox="0 0 18 18" fill="none"><path d="M10.2 2.2L4.2 10h4.4l-1 5.8 6.2-8h-4.4l.8-5.6z" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"/></svg>`;
  }

  // ---------------------------------------------------------------------------
  // HTTP & Auth Helpers
  // ---------------------------------------------------------------------------

  function getStoredToken() {
    return (
      sessionStorage.getItem("consortium_repo_jwt") ||
      localStorage.getItem("consortium_repo_jwt")
    );
  }

  function saveToken(token, remember) {
    state.token = token;
    state.remember = remember;
    sessionStorage.removeItem("consortium_repo_jwt");
    localStorage.removeItem("consortium_repo_jwt");
    if (token) {
      (remember ? localStorage : sessionStorage).setItem("consortium_repo_jwt", token);
    }
  }

  function clearAllThumbnails() {
    for (const url of state.thumbCache.values()) {
      URL.revokeObjectURL(url);
    }
    state.thumbCache.clear();
  }

  async function apiFetch(url, options = {}) {
    const headers = new Headers(options.headers || {});
    if (state.token) {
      headers.set("Authorization", `Bearer ${state.token}`);
    }
    const resp = await fetch(url, { ...options, headers });
    if (resp.status === 401) {
      handleUnauthorized();
      throw new Error("Session expired. Please sign in again.");
    }
    return resp;
  }

  async function apiJson(url, options = {}) {
    const resp = await apiFetch(url, options);
    if (!resp.ok) {
      let msg = `Request failed (${resp.status})`;
      try {
        const err = await resp.json();
        msg = err.error?.message || err.detail || msg;
      } catch {
        // ignore non-json error body
      }
      throw new Error(msg);
    }
    if (resp.status === 204) return null;
    return resp.json();
  }

  function handleUnauthorized() {
    disconnectWebSocket();
    closePreview();
    clearAllThumbnails();
    saveToken(null, false);
    state.session = null;
    $("app-shell").classList.add("hidden");
    $("login-view").classList.remove("hidden");
  }

  // ---------------------------------------------------------------------------
  // Theme
  // ---------------------------------------------------------------------------

  function applyTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    localStorage.setItem("consortium_repo_theme", theme);
    const btn = $("theme-toggle-btn");
    btn.innerHTML =
      theme === "dark"
        ? `<svg viewBox="0 0 18 18" fill="none"><circle cx="9" cy="9" r="3.4" stroke="currentColor" stroke-width="1.5"/><path d="M9 2v1.6M9 14.4V16M2 9h1.6M14.4 9H16M4.1 4.1l1.1 1.1M12.8 12.8l1.1 1.1M13.9 4.1l-1.1 1.1M5.2 12.8l-1.1 1.1" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg>`
        : `<svg viewBox="0 0 18 18" fill="none"><path d="M14.8 10.7A6 6 0 017.3 3.2 6.2 6.2 0 1014.8 10.7z" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/></svg>`;
  }

  // ---------------------------------------------------------------------------
  // Live WebSocket Sync
  // ---------------------------------------------------------------------------

  function setWsBadge(live, label) {
    const btn = $("ws-status-btn");
    btn.classList.toggle("live", live);
    $("ws-status-label").textContent = label;
  }

  function disconnectWebSocket() {
    if (state.wsReconnectTimer) {
      clearTimeout(state.wsReconnectTimer);
      state.wsReconnectTimer = null;
    }
    if (state.ws) {
      try {
        state.ws.onclose = null;
        state.ws.close();
      } catch {
        // ignore
      }
      state.ws = null;
    }
    setWsBadge(false, "Sync: Offline");
  }

  function scheduleReconnect() {
    setWsBadge(false, "Sync: Reconnecting");
    state.wsReconnectTimer = setTimeout(() => connectWebSocket({ reconnecting: true }), 5000);
  }

  async function connectWebSocket({ reconnecting = false } = {}) {
    // The server rejects a subscription as a whole if one of its events may not be read.
    const repos = Object.keys(REPO_META).filter(
      (repo) => canRepo(repo, "read_all") && canRepo(repo, "read_one")
    );
    if (!state.token || !state.session?.permissions?.use_events_websocket || !repos.length) {
      setWsBadge(false, "Sync: Manual");
      return;
    }
    disconnectWebSocket();
    if (reconnecting) setWsBadge(false, "Sync: Reconnecting");
    try {
      const ticketData = await apiJson(`${CORE_API}/ws/tickets`, { method: "POST" });
      const proto = location.protocol === "https:" ? "wss:" : "ws:";
      const wsUrl = `${proto}//${location.host}${CORE_API}/ws/events?ticket=${encodeURIComponent(ticketData.ticket)}`;
      const ws = new WebSocket(wsUrl);
      state.ws = ws;

      ws.onopen = () => {
        const events = repos.flatMap((repo) => REPO_META[repo].events);
        ws.send(JSON.stringify({ action: "subscribe", events }));
      };
      ws.onmessage = (event) => {
        try {
          const msg = JSON.parse(event.data);
          if (msg.type === "response") {
            setWsBadge(msg.success, msg.success ? "Sync: Live" : "Sync: Manual");
            // Nothing told the page what changed while it was not connected.
            if (msg.success && reconnecting) repos.forEach(scheduleLiveRefresh);
          } else {
            scheduleLiveRefresh(
              repos.find((repo) => REPO_META[repo].events.includes(msg.event_type))
            );
          }
        } catch {
          // ignore non-json frames
        }
      };
      ws.onclose = () => {
        if (state.ws === ws) {
          state.ws = null;
          scheduleReconnect();
        }
      };
      ws.onerror = () => {
        // onclose handles reconnect
      };
    } catch {
      // Without a token, the session has ended and the page shows the sign-in form.
      if (state.token) scheduleReconnect();
    }
  }

  function scheduleLiveRefresh(repo) {
    state.wsRefreshRepos.add(repo);
    if (state.wsRefreshTimer) clearTimeout(state.wsRefreshTimer);
    state.wsRefreshTimer = setTimeout(refreshChangedRepositories, 350);
  }

  async function refreshChangedRepositories() {
    if ($("insp-edit-form")) {
      // Drawing the page again would discard what is typed in the edit form.
      state.wsRefreshTimer = setTimeout(refreshChangedRepositories, 350);
      return;
    }
    const repos = [...state.wsRefreshRepos];
    state.wsRefreshRepos.clear();
    for (const repo of repos) {
      await loadRepository(repo, { silent: true });
      if (state.dirContext && state.dirContext.repo === repo) {
        await openDirectoryResource(
          state.dirContext.repo,
          state.dirContext.resource,
          state.dirContext.subpath,
          { silent: true }
        );
      }
    }
  }

  // ---------------------------------------------------------------------------
  // Data Loading
  // ---------------------------------------------------------------------------

  async function bootstrapSession() {
    try {
      const session = await apiJson(`${API_BASE}/session`);
      state.session = session;
      $("login-view").classList.add("hidden");
      $("app-shell").classList.remove("hidden");

      const displayName = session.user.display_name || session.user.username;
      $("user-name").textContent = displayName;
      $("user-role").textContent = session.user.role;

      if (session.server?.version) {
        const pill = $("server-version-pill");
        pill.textContent = `v${session.server.version}`;
        pill.classList.remove("hidden");
      }

      $("instant-drop-checkbox").checked = state.instantDrop;

      // Pick first readable repo
      const firstReadable = ["assets", "artifacts", "payloads"].find((r) =>
        canRepo(r, "read_all")
      );
      if (firstReadable) {
        state.activeRepo = firstReadable;
      }

      renderSidebar();
      await loadAllRepositories();
      connectWebSocket();
    } catch (err) {
      if (state.token) {
        toast(err.message || "Failed to initialize session", "error");
      }
    }
  }

  async function loadAllRepositories() {
    showLoading(true);
    await Promise.all(
      ["assets", "artifacts", "payloads"].map(async (repo) => {
        if (canRepo(repo, "read_all")) {
          await loadRepository(repo, { silent: true });
        } else {
          state.repos[repo] = [];
          state.repoLoaded[repo] = true;
        }
      })
    );
    showLoading(false);
    renderAll();
  }

  async function loadRepository(repo, { silent = false } = {}) {
    if (!canRepo(repo, "read_all")) return;
    if (!silent) showLoading(true);
    try {
      const items = await apiJson(`${CORE_API}/${repo}`);
      const fileInfo = await apiJson(`${API_BASE}/resources/${repo}/file-info`);
      state.repos[repo] = items
        // One without file info was deleted between the two requests.
        .filter((item) => fileInfo[item.resource_id])
        .map((item) => ({
          ...item,
          file_info: fileInfo[item.resource_id],
          _repo: repo,
          _isSubEntry: false,
        }));
      state.repoLoaded[repo] = true;
    } catch (err) {
      toast(`Failed to load ${REPO_META[repo].label}: ${err.message}`, "error");
    } finally {
      if (!silent) showLoading(false);
      renderAll();
    }
  }

  async function openDirectoryResource(repo, resource, subpath = "", { silent = false } = {}) {
    if (!silent) showLoading(true);
    try {
      const params = new URLSearchParams();
      if (subpath) params.set("subpath", subpath);
      const data = await apiJson(
        `${API_BASE}/resources/${repo}/${resource.resource_id}/tree?${params.toString()}`
      );
      const entries = data.entries.map((entry) => ({
        ...entry,
        _repo: repo,
        _isSubEntry: true,
        _parentResourceId: resource.resource_id,
        _parentResource: resource,
        resource_id: resource.resource_id,
        exists_on_disk: true,
        description: "",
        datetime_created: null,
        file_info: {
          mime_type: entry.mime_type,
          preview_kind: entry.preview_kind,
          category: entry.category,
          language: entry.language,
          signature: entry.signature,
          archive_format: entry.archive_format || null,
          item_count: entry.item_count,
        },
      }));
      state.dirContext = {
        repo,
        resource,
        subpath: data.subpath,
        entries,
      };
      if (!silent) {
        state.selectedKeys.clear();
        state.lastSelectedKey = null;
        state.editingResourceId = null;
      }
    } catch (err) {
      toast(`Could not open directory: ${err.message}`, "error");
      if (state.dirContext) state.dirContext = null;
    } finally {
      if (!silent) showLoading(false);
      renderAll();
    }
  }

  function showLoading(loading) {
    $("loading-state").classList.toggle("hidden", !loading);
    if (loading) {
      $("empty-state").classList.add("hidden");
      $("file-list-container").classList.add("hidden");
      $("file-grid-container").classList.add("hidden");
    }
  }

  // ---------------------------------------------------------------------------
  // Filtering & Sorting
  // ---------------------------------------------------------------------------

  function getCurrentItemsRaw() {
    if (state.dirContext) return state.dirContext.entries;
    return state.repos[state.activeRepo] || [];
  }

  function getOriginLabel(item) {
    if (item._isSubEntry) return item._parentResource?.name || "—";
    if (item._repo === "assets") {
      return item.data?.user_account?.username || "System";
    }
    if (item._repo === "artifacts") {
      return item.data?.agent?.name || "Unattributed";
    }
    if (item._repo === "payloads") {
      return item.data?.agent_template?.name || "Unknown template";
    }
    return "—";
  }

  function getVisibleItems() {
    const raw = getCurrentItemsRaw();
    const query = state.search.trim().toLowerCase();

    const filtered = raw.filter((item) => {
      const cat = item.file_info?.category || (item.is_directory ? "directory" : "binary");
      if (state.category !== "all" && cat !== state.category) {
        return false;
      }
      if (!query) return true;
      const haystack = [
        item.name,
        item.description,
        item.resource_id,
        item.file_info?.mime_type,
        item.file_info?.signature,
        getOriginLabel(item),
      ]
        .filter(Boolean)
        .join(" ")
        .toLowerCase();
      return haystack.includes(query);
    });

    const dirMul = state.sortAsc ? 1 : -1;
    filtered.sort((a, b) => {
      // Keep directories grouped first when sorting by name
      if (state.sortField === "name" && a.is_directory !== b.is_directory) {
        return a.is_directory ? -1 : 1;
      }
      let cmp = 0;
      if (state.sortField === "name") {
        cmp = a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: "base" });
      } else if (state.sortField === "size") {
        cmp = (a.size ?? -1) - (b.size ?? -1);
      } else if (state.sortField === "modified") {
        cmp = new Date(a.datetime_modified || 0) - new Date(b.datetime_modified || 0);
      } else if (state.sortField === "created") {
        cmp = new Date(a.datetime_created || 0) - new Date(b.datetime_created || 0);
      } else if (state.sortField === "type") {
        cmp = String(a.file_info?.signature || "").localeCompare(
          String(b.file_info?.signature || "")
        );
      }
      return cmp * dirMul;
    });

    return filtered;
  }

  function getSelectedItems() {
    const visible = getVisibleItems();
    return visible.filter((item) => state.selectedKeys.has(itemKey(item)));
  }

  // ---------------------------------------------------------------------------
  // Rendering
  // ---------------------------------------------------------------------------

  function renderAll() {
    renderSidebar();
    renderBreadcrumbs();
    renderToolbar();
    renderFiles();
    renderInspector();
  }

  function renderSidebar() {
    const repoNav = $("repo-nav");
    repoNav.innerHTML = "";
    for (const repo of ["assets", "artifacts", "payloads"]) {
      const meta = REPO_META[repo];
      const items = state.repos[repo] || [];
      const totalBytes = items.reduce((acc, item) => acc + (item.size || 0), 0);
      const allowed = canRepo(repo, "read_all");
      const btn = document.createElement("button");
      btn.className = `nav-item${!state.dirContext && state.activeRepo === repo ? " active" : ""}`;
      if (state.dirContext && state.dirContext.repo === repo) {
        btn.classList.add("active");
      }
      btn.disabled = !allowed;
      btn.title = allowed ? meta.desc : `No permission to read ${meta.label}`;
      btn.innerHTML = `
        <span class="nav-item-left">
          ${repoIconSvg(repo)}
          <span>${escapeHtml(meta.label)}</span>
        </span>
        <span class="nav-item-meta">
          <span>${allowed ? items.length : "—"}</span>
          <span class="nav-size">${allowed ? formatBytes(totalBytes) : "Locked"}</span>
        </span>
      `;
      btn.addEventListener("click", () => {
        state.activeRepo = repo;
        state.dirContext = null;
        state.category = "all";
        state.selectedKeys.clear();
        state.lastSelectedKey = null;
        state.editingResourceId = null;
        renderAll();
      });
      repoNav.appendChild(btn);
    }

    const raw = getCurrentItemsRaw();
    const counts = { all: raw.length };
    for (const item of raw) {
      const cat = item.file_info?.category || (item.is_directory ? "directory" : "binary");
      counts[cat] = (counts[cat] || 0) + 1;
    }

    const catNav = $("category-nav");
    catNav.innerHTML = "";
    for (const cat of CATEGORIES) {
      if (cat.id === "missing" && !counts.missing) continue;
      const btn = document.createElement("button");
      btn.className = `nav-item${state.category === cat.id ? " active" : ""}`;
      btn.innerHTML = `
        <span class="nav-item-left">
          <span>${escapeHtml(cat.label)}</span>
        </span>
        <span class="nav-item-meta">${counts[cat.id] || 0}</span>
      `;
      btn.addEventListener("click", () => {
        state.category = cat.id;
        state.selectedKeys.clear();
        renderAll();
      });
      catNav.appendChild(btn);
    }
  }

  function renderBreadcrumbs() {
    const bc = $("breadcrumbs");
    bc.innerHTML = "";

    const upBtn = $("dir-up-btn");
    upBtn.classList.toggle("hidden", !state.dirContext);

    const repo = state.dirContext ? state.dirContext.repo : state.activeRepo;
    const rootCrumb = document.createElement("button");
    rootCrumb.className = `crumb-btn${state.dirContext ? "" : " current"}`;
    rootCrumb.textContent = REPO_META[repo].label;
    rootCrumb.addEventListener("click", () => {
      state.dirContext = null;
      state.selectedKeys.clear();
      renderAll();
    });
    bc.appendChild(rootCrumb);

    if (state.dirContext) {
      const addSep = () => {
        const sep = document.createElement("span");
        sep.className = "crumb-sep";
        sep.textContent = "/";
        bc.appendChild(sep);
      };

      addSep();
      const resCrumb = document.createElement("button");
      resCrumb.className = `crumb-btn${state.dirContext.subpath ? "" : " current"}`;
      resCrumb.textContent = state.dirContext.resource.name;
      resCrumb.addEventListener("click", () => {
        openDirectoryResource(state.dirContext.repo, state.dirContext.resource, "");
      });
      bc.appendChild(resCrumb);

      if (state.dirContext.subpath) {
        const segments = state.dirContext.subpath.split("/");
        let acc = "";
        segments.forEach((seg, idx) => {
          acc = acc ? `${acc}/${seg}` : seg;
          const targetPath = acc;
          addSep();
          const btn = document.createElement("button");
          btn.className = `crumb-btn${idx === segments.length - 1 ? " current" : ""}`;
          btn.textContent = seg;
          btn.addEventListener("click", () => {
            openDirectoryResource(state.dirContext.repo, state.dirContext.resource, targetPath);
          });
          bc.appendChild(btn);
        });
      }
    }
  }

  function applyPaneLayout() {
    const sidebar = $("sidebar");
    const inspector = $("inspector");

    sidebar.classList.toggle("collapsed", !state.sidebarOpen);
    if (state.sidebarOpen) {
      sidebar.style.width = `${state.sidebarWidth}px`;
    }
    $("sidebar-toggle-btn").classList.toggle("active", state.sidebarOpen);

    inspector.classList.toggle("collapsed", !state.inspectorOpen);
    if (state.inspectorOpen) {
      inspector.style.width = `${state.inspectorWidth}px`;
    }
    $("inspector-toggle-btn").classList.toggle("active", state.inspectorOpen);
  }

  function initPaneResizer(side) {
    const isLeft = side === "sidebar";
    const cfg = SIDEBAR_DEFAULTS[side];
    const handle = $(isLeft ? "sidebar-resizer" : "inspector-resizer");

    const persist = () => {
      localStorage.setItem(cfg.widthKey, String(isLeft ? state.sidebarWidth : state.inspectorWidth));
      localStorage.setItem(cfg.openKey, String(isLeft ? state.sidebarOpen : state.inspectorOpen));
    };

    handle.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      e.preventDefault();
      handle.setPointerCapture(e.pointerId);
      handle.classList.add("dragging");
      document.body.classList.add("is-resizing");

      const workspaceRect = $("workspace").getBoundingClientRect();

      const onMove = (ev) => {
        const raw = isLeft
          ? ev.clientX - workspaceRect.left
          : workspaceRect.right - ev.clientX;

        handle.classList.remove("snapped", "will-hide");

        if (raw < cfg.hideThreshold) {
          if (isLeft) state.sidebarOpen = false;
          else state.inspectorOpen = false;
          handle.classList.add("will-hide");
          applyPaneLayout();
          return;
        }

        if (isLeft) state.sidebarOpen = true;
        else state.inspectorOpen = true;

        // Leave at least 360px for the center explorer pane.
        const otherWidth = isLeft
          ? state.inspectorOpen
            ? state.inspectorWidth
            : 0
          : state.sidebarOpen
            ? state.sidebarWidth
            : 0;
        const dynamicMax = Math.max(
          cfg.minWidth,
          Math.min(cfg.maxWidth, workspaceRect.width - otherWidth - 360)
        );

        let nextWidth = Math.round(Math.max(cfg.minWidth, Math.min(dynamicMax, raw)));
        if (Math.abs(nextWidth - cfg.defaultWidth) <= cfg.snapThreshold && cfg.defaultWidth <= dynamicMax) {
          nextWidth = cfg.defaultWidth;
          handle.classList.add("snapped");
        } else if (raw < cfg.minWidth) {
          handle.classList.add("will-hide");
        }

        if (isLeft) state.sidebarWidth = nextWidth;
        else state.inspectorWidth = nextWidth;
        applyPaneLayout();
      };

      const onUp = (ev) => {
        if (handle.hasPointerCapture(ev.pointerId)) {
          handle.releasePointerCapture(ev.pointerId);
        }
        handle.classList.remove("dragging", "snapped", "will-hide");
        document.body.classList.remove("is-resizing");
        handle.removeEventListener("pointermove", onMove);
        handle.removeEventListener("pointerup", onUp);
        handle.removeEventListener("pointercancel", onUp);
        persist();
      };

      handle.addEventListener("pointermove", onMove);
      handle.addEventListener("pointerup", onUp);
      handle.addEventListener("pointercancel", onUp);
    });

    handle.addEventListener("dblclick", () => {
      if (isLeft) {
        state.sidebarOpen = true;
        state.sidebarWidth = cfg.defaultWidth;
      } else {
        state.inspectorOpen = true;
        state.inspectorWidth = cfg.defaultWidth;
      }
      persist();
      applyPaneLayout();
    });
  }

  function renderToolbar() {
    $("view-list-btn").classList.toggle("active", state.viewMode === "list");
    $("view-grid-btn").classList.toggle("active", state.viewMode === "grid");
    $("sort-field").value = state.sortField;
    $("sort-dir-btn").innerHTML = state.sortAsc ? UI_ICONS.sortAsc : UI_ICONS.sortDesc;
    applyPaneLayout();

    const selected = getSelectedItems();
    const bulk = $("bulk-actions");
    const isSubDir = Boolean(state.dirContext);
    const repo = isSubDir ? state.dirContext.repo : state.activeRepo;
    const hasBulkSelection = selected.length > 0 && !isSubDir;

    const showUpload =
      !hasBulkSelection && !isSubDir && repo === "assets" && canRepo("assets", "upload");
    $("upload-open-btn").classList.toggle("hidden", !showUpload);

    if (hasBulkSelection) {
      bulk.classList.remove("hidden");
      $("bulk-count").textContent = `${selected.length} selected`;
      const dlBtn = $("bulk-download-btn");
      dlBtn.textContent = selected.length === 1 ? "Download" : "Download ZIP";
      dlBtn.classList.toggle("hidden", !canRepo(repo, "download"));
      $("bulk-delete-btn").classList.toggle("hidden", !canRepo(repo, "delete"));
    } else {
      bulk.classList.add("hidden");
    }
  }

  function renderFiles() {
    const items = getVisibleItems();
    const totalSize = items.reduce((acc, item) => acc + (item.size || 0), 0);
    $("item-summary").textContent = `${items.length} item${items.length === 1 ? "" : "s"} · ${formatBytes(totalSize)}`;

    const listEl = $("file-list-container");
    const gridEl = $("file-grid-container");
    const emptyEl = $("empty-state");

    if (items.length === 0) {
      listEl.classList.add("hidden");
      gridEl.classList.add("hidden");
      emptyEl.classList.remove("hidden");

      const repo = state.dirContext ? state.dirContext.repo : state.activeRepo;
      const hasSearchOrFilter = Boolean(state.search.trim() || state.category !== "all");
      $("empty-title").textContent = hasSearchOrFilter
        ? "No matching resources"
        : state.dirContext
          ? "This folder is empty"
          : `No ${REPO_META[repo].label.toLowerCase()} yet`;
      $("empty-subtitle").textContent = hasSearchOrFilter
        ? "Try clearing your search or selecting another file category."
        : repo === "assets" && !state.dirContext && canRepo("assets", "upload")
          ? "Drag and drop files or folders onto this window, or click Upload."
          : REPO_META[repo].desc;
      return;
    }

    emptyEl.classList.add("hidden");
    if (state.viewMode === "list") {
      gridEl.classList.add("hidden");
      listEl.classList.remove("hidden");
      renderListView(listEl, items);
    } else {
      listEl.classList.add("hidden");
      gridEl.classList.remove("hidden");
      renderGridView(gridEl, items);
    }
  }

  function renderListView(container, items) {
    const repo = state.dirContext ? state.dirContext.repo : state.activeRepo;
    const allSelected =
      items.length > 0 && items.every((item) => state.selectedKeys.has(itemKey(item)));
    const canDownload = canRepo(repo, "download");
    const canDelete = !state.dirContext && canRepo(repo, "delete");

    const originHeader = state.dirContext
      ? "Parent Resource"
      : repo === "assets"
        ? "Uploaded By"
        : repo === "artifacts"
          ? "Agent"
          : "Agent Template";

    const table = document.createElement("table");
    table.className = "file-table";
    table.innerHTML = `
      <thead>
        <tr>
          <th class="col-check"><input id="select-all-cb" type="checkbox" ${allSelected ? "checked" : ""} aria-label="Select all"></th>
          <th class="col-name">Name</th>
          <th class="col-type">Type</th>
          <th class="col-size">Size</th>
          <th class="col-origin">${escapeHtml(originHeader)}</th>
          <th class="col-modified">Modified</th>
          <th class="col-actions">Actions</th>
        </tr>
      </thead>
      <tbody></tbody>
    `;

    const tbody = table.querySelector("tbody");
    items.forEach((item, index) => {
      const key = itemKey(item);
      const selected = state.selectedKeys.has(key);
      const cat = item.file_info?.category || (item.is_directory ? "directory" : "binary");
      const previewKind = item.file_info?.preview_kind || "binary";

      const tr = document.createElement("tr");
      tr.className = `file-row${selected ? " selected" : ""}`;
      tr.draggable = true;
      tr.dataset.key = key;

      tr.innerHTML = `
        <td class="col-check"><input type="checkbox" class="row-cb" ${selected ? "checked" : ""} aria-label="Select ${escapeHtml(item.name)}"></td>
        <td class="col-name">
          <div class="name-cell">
            <span class="file-icon-box cat-${escapeHtml(cat)}">${categoryIconSvg(cat, previewKind)}</span>
            <div class="name-stack">
              <span class="name-primary" title="${escapeHtml(item.name)}">${escapeHtml(item.name)}</span>
              ${item.description ? `<span class="name-desc" title="${escapeHtml(item.description)}">${escapeHtml(item.description)}</span>` : ""}
            </div>
          </div>
        </td>
        <td class="col-type">
          <span class="type-text${!item.exists_on_disk ? " missing" : ""}" title="${escapeHtml(item.file_info?.signature || "")}">
            ${escapeHtml(item.file_info?.signature || (item.is_directory ? "Directory" : "File"))}
          </span>
        </td>
        <td class="col-size mono">${item.is_directory && item.size === null ? `${item.file_info?.item_count ?? 0} items` : formatBytes(item.size)}</td>
        <td class="col-origin" title="${escapeHtml(getOriginLabel(item))}">${escapeHtml(getOriginLabel(item))}</td>
        <td class="col-modified muted" title="${escapeHtml(formatExactTime(item.datetime_modified))}">${formatRelativeTime(item.datetime_modified)}</td>
        <td class="col-actions">
          <div class="row-actions">
            ${!item.is_directory && item.exists_on_disk && canDownload ? `<button class="icon-btn-tiny act-preview" title="Preview" aria-label="Preview">${UI_ICONS.preview}</button>` : ""}
            ${item.exists_on_disk && canDownload && !(item._isSubEntry && item.is_directory) ? `<button class="icon-btn-tiny act-download" title="Download" aria-label="Download">${UI_ICONS.download}</button>` : ""}
            ${canDelete ? `<button class="icon-btn-tiny act-delete" title="Delete" aria-label="Delete">${UI_ICONS.trash}</button>` : ""}
          </div>
        </td>
      `;

      bindItemInteractions(tr, item, index, items);
      tbody.appendChild(tr);
    });

    container.innerHTML = "";
    container.appendChild(table);

    const selectAll = table.querySelector("#select-all-cb");
    selectAll.addEventListener("change", () => {
      if (selectAll.checked) {
        items.forEach((it) => state.selectedKeys.add(itemKey(it)));
      } else {
        state.selectedKeys.clear();
      }
      renderToolbar();
      renderFiles();
      renderInspector();
    });
  }

  function renderGridView(container, items) {
    const repo = state.dirContext ? state.dirContext.repo : state.activeRepo;
    const canDownload = canRepo(repo, "download");
    const canDelete = !state.dirContext && canRepo(repo, "delete");

    container.innerHTML = "";
    items.forEach((item, index) => {
      const key = itemKey(item);
      const selected = state.selectedKeys.has(key);
      const cat = item.file_info?.category || (item.is_directory ? "directory" : "binary");
      const previewKind = item.file_info?.preview_kind || "binary";
      const ext = item.is_directory ? "DIR" : getFileExt(item.name).toUpperCase();

      const card = document.createElement("div");
      card.className = `file-card${selected ? " selected" : ""}`;
      card.draggable = true;
      card.dataset.key = key;

      card.innerHTML = `
        <input type="checkbox" class="row-cb card-check" ${selected ? "checked" : ""} aria-label="Select ${escapeHtml(item.name)}">
        <div class="card-quick-actions">
          ${!item.is_directory && item.exists_on_disk && canDownload ? `<button class="icon-btn-tiny act-preview" title="Preview" aria-label="Preview">${UI_ICONS.preview}</button>` : ""}
          ${item.exists_on_disk && canDownload && !(item._isSubEntry && item.is_directory) ? `<button class="icon-btn-tiny act-download" title="Download" aria-label="Download">${UI_ICONS.download}</button>` : ""}
          ${canDelete ? `<button class="icon-btn-tiny act-delete" title="Delete" aria-label="Delete">${UI_ICONS.trash}</button>` : ""}
        </div>
        <div class="card-thumb cat-${escapeHtml(cat)}">
          ${categoryIconSvg(cat, previewKind)}
          ${ext ? `<span class="card-ext-badge">${escapeHtml(ext.slice(0, 6))}</span>` : ""}
        </div>
        <div class="card-body">
          <div class="card-title" title="${escapeHtml(item.name)}">${escapeHtml(item.name)}</div>
          <div class="card-meta">
            <span>${item.is_directory && item.size === null ? `${item.file_info?.item_count ?? 0} items` : formatBytes(item.size)}</span>
            <span>${formatRelativeTime(item.datetime_modified)}</span>
          </div>
        </div>
      `;

      if (previewKind === "image" && item.exists_on_disk && canDownload) {
        const thumbEl = card.querySelector(".card-thumb");
        loadThumbnailInto(item, thumbEl, ext);
      }

      bindItemInteractions(card, item, index, items);
      container.appendChild(card);
    });
  }

  async function loadThumbnailInto(item, container, extBadge = "") {
    if (item.size > LARGE_PREVIEW_BYTES) return;
    const key = itemKey(item);
    let url = state.thumbCache.get(key);
    if (!url) {
      try {
        const resp = await apiFetch(contentUrlForItem(item, false));
        if (!resp.ok) return;
        const blob = await resp.blob();
        url = URL.createObjectURL(blob);
        if (state.thumbCache.size > 120) {
          const oldestKey = state.thumbCache.keys().next().value;
          URL.revokeObjectURL(state.thumbCache.get(oldestKey));
          state.thumbCache.delete(oldestKey);
        }
        state.thumbCache.set(key, url);
      } catch {
        return;
      }
    }
    if (!container.isConnected) return;
    container.innerHTML = "";
    container.classList.add("has-image");
    const img = document.createElement("img");
    img.src = url;
    img.alt = item.name;
    img.loading = "lazy";
    container.appendChild(img);
    if (extBadge) {
      const badge = document.createElement("span");
      badge.className = "card-ext-badge";
      badge.textContent = extBadge.slice(0, 6);
      container.appendChild(badge);
    }
  }

  function bindItemInteractions(el, item, index, visibleItems) {
    const key = itemKey(item);

    const cb = el.querySelector(".row-cb");
    if (cb) {
      cb.addEventListener("click", (e) => e.stopPropagation());
      cb.addEventListener("change", () => {
        if (cb.checked) state.selectedKeys.add(key);
        else state.selectedKeys.delete(key);
        state.lastSelectedKey = key;
        state.editingResourceId = null;
        renderToolbar();
        renderFiles();
        renderInspector();
      });
    }

    el.addEventListener("click", (e) => {
      if (e.target.closest("button")) return;
      if (e.shiftKey && state.lastSelectedKey) {
        const lastIdx = visibleItems.findIndex((it) => itemKey(it) === state.lastSelectedKey);
        if (lastIdx >= 0) {
          const [start, end] = [Math.min(lastIdx, index), Math.max(lastIdx, index)];
          if (!e.ctrlKey && !e.metaKey) state.selectedKeys.clear();
          for (let i = start; i <= end; i++) {
            state.selectedKeys.add(itemKey(visibleItems[i]));
          }
        }
      } else if (e.ctrlKey || e.metaKey) {
        if (state.selectedKeys.has(key)) state.selectedKeys.delete(key);
        else state.selectedKeys.add(key);
      } else {
        state.selectedKeys.clear();
        state.selectedKeys.add(key);
      }
      state.lastSelectedKey = key;
      state.editingResourceId = null;
      renderToolbar();
      renderFiles();
      renderInspector();
    });

    el.addEventListener("dblclick", (e) => {
      if (e.target.closest("button, input")) return;
      activateItem(item);
    });

    el.querySelector(".act-preview")?.addEventListener("click", (e) => {
      e.stopPropagation();
      openPreview(item);
    });

    el.querySelector(".act-download")?.addEventListener("click", (e) => {
      e.stopPropagation();
      downloadSingleItem(item);
    });

    el.querySelector(".act-delete")?.addEventListener("click", (e) => {
      e.stopPropagation();
      confirmDeleteItems([item]);
    });

    // Internal drag-and-drop to Action Dock (Download / Preview)
    el.addEventListener("dragstart", (e) => {
      const dragged = state.selectedKeys.has(key) ? getSelectedItems() : [item];
      state.activeDragItems = dragged;
      e.dataTransfer.effectAllowed = "copy";
      e.dataTransfer.setData(
        "application/x-consortium-items",
        JSON.stringify(dragged.map((it) => itemKey(it)))
      );
      e.dataTransfer.setData("text/plain", dragged.map((it) => it.name).join("\n"));
      showDragDock(true);
    });

    el.addEventListener("dragend", () => {
      state.activeDragItems = null;
      showDragDock(false);
    });
  }

  function activateItem(item) {
    if (item.is_directory) {
      if (!item.exists_on_disk) {
        toast("Directory is missing on disk and cannot be browsed.", "error");
        return;
      }
      if (item._isSubEntry) {
        openDirectoryResource(item._repo, item._parentResource, item.rel_path);
      } else {
        openDirectoryResource(item._repo, item, "");
      }
    } else {
      if (!item.exists_on_disk) {
        toast("File is missing on disk and cannot be previewed.", "error");
        return;
      }
      if (!canRepo(item._repo, "download")) {
        toast("You do not have download permission to preview file contents.", "error");
        return;
      }
      openPreview(item);
    }
  }

  // ---------------------------------------------------------------------------
  // Inspector Panel
  // ---------------------------------------------------------------------------

  function renderInspector() {
    const panel = $("inspector-content");
    const selected = getSelectedItems();

    if (selected.length === 0) {
      renderRepositorySummaryInspector(panel);
      return;
    }

    if (selected.length > 1) {
      const repo = state.dirContext ? state.dirContext.repo : state.activeRepo;
      const totalSize = selected.reduce((acc, it) => acc + (it.size || 0), 0);
      panel.innerHTML = `
        <div class="inspector-header-block">
          <h3 class="inspector-name">${selected.length} items selected</h3>
          <p class="inspector-desc">Combined size: ${formatBytes(totalSize)}</p>
        </div>
        ${!state.dirContext ? `
          <div class="inspector-actions">
            ${canRepo(repo, "download") ? `<button id="insp-bulk-dl" class="btn btn-primary btn-sm">Download ZIP</button>` : ""}
            ${canRepo(repo, "delete") ? `<button id="insp-bulk-del" class="btn btn-danger btn-sm">Delete All</button>` : ""}
          </div>
        ` : ""}
        <div class="inspector-section">
          <div class="inspector-section-header"><span>Selection</span></div>
          <div class="strings-list" style="padding:0">
            ${selected.slice(0, 20).map((it) => `<div class="strings-item">${escapeHtml(it.name)}</div>`).join("")}
            ${selected.length > 20 ? `<div class="muted">+ ${selected.length - 20} more…</div>` : ""}
          </div>
        </div>
      `;
      panel.querySelector("#insp-bulk-dl")?.addEventListener("click", () => batchDownloadSelected());
      panel.querySelector("#insp-bulk-del")?.addEventListener("click", () => confirmDeleteItems(selected));
      return;
    }

    const item = selected[0];
    const key = itemKey(item);
    const repo = item._repo;
    const cat = item.file_info?.category || (item.is_directory ? "directory" : "binary");
    const previewKind = item.file_info?.preview_kind || "binary";
    const canDownload = canRepo(repo, "download");
    const canUpdate = !item._isSubEntry && canRepo(repo, "update");
    const canDelete = !item._isSubEntry && canRepo(repo, "delete");
    const isEditing = state.editingResourceId === item.resource_id && !item._isSubEntry;
    const md5 = state.md5Cache.get(key) || item.md5_checksum || null;

    panel.innerHTML = `
      <div class="inspector-header-block">
        <div id="insp-thumb" class="inspector-thumb cat-${escapeHtml(cat)}">
          ${categoryIconSvg(cat, previewKind)}
        </div>
        <h3 class="inspector-name">${escapeHtml(item.name)}</h3>
        ${item.description ? `<p class="inspector-desc">${escapeHtml(item.description)}</p>` : `<p class="inspector-desc muted">No description</p>`}
      </div>

      ${isEditing ? `
        <form id="insp-edit-form" class="edit-form">
          <label class="field">
            <span>Display Name</span>
            <input id="edit-name-input" type="text" required value="${escapeHtml(item.name)}">
          </label>
          <label class="field">
            <span>Description</span>
            <textarea id="edit-desc-input" rows="3">${escapeHtml(item.description || "")}</textarea>
          </label>
          <div class="edit-form-actions">
            <button id="edit-cancel-btn" type="button" class="btn btn-sm btn-secondary">Cancel</button>
            <button type="submit" class="btn btn-sm btn-primary">Save</button>
          </div>
        </form>
      ` : `
        <div class="inspector-actions">
          ${item.is_directory
            ? `<button id="insp-open-btn" class="btn btn-primary btn-sm" ${!item.exists_on_disk ? "disabled" : ""}>Browse Folder</button>`
            : `<button id="insp-open-btn" class="btn btn-primary btn-sm" ${!item.exists_on_disk || !canDownload ? "disabled" : ""}>Preview</button>`
          }
          <button id="insp-dl-btn" class="btn btn-secondary btn-sm" ${!item.exists_on_disk || !canDownload || (item._isSubEntry && item.is_directory) ? "disabled" : ""}>Download</button>
          ${canUpdate ? `<button id="insp-edit-btn" class="btn btn-secondary btn-sm">Edit Info</button>` : ""}
          ${canDelete ? `<button id="insp-del-btn" class="btn btn-danger btn-sm">Delete</button>` : ""}
        </div>
      `}

      <div class="inspector-section">
        <div class="inspector-section-header"><span>Properties</span></div>
        <dl class="meta-list">
          <dt>Repository</dt>
          <dd>${escapeHtml(REPO_META[repo].label)}</dd>
          <dt>Kind</dt>
          <dd>${item.is_directory ? "Directory" : "File"}${item._isSubEntry ? " (nested)" : ""}</dd>
          <dt>Signature</dt>
          <dd>${escapeHtml(item.file_info?.signature || "—")}</dd>
          <dt>MIME Type</dt>
          <dd class="mono">${escapeHtml(item.file_info?.mime_type || "—")}</dd>
          <dt>Size</dt>
          <dd>${item.size !== null && item.size !== undefined ? `${formatBytes(item.size)} <span class="muted">(${item.size.toLocaleString()} B)</span>` : "—"}</dd>
          <dt>Disk Status</dt>
          <dd>${item.exists_on_disk ? `<span style="color:var(--success)">Synced on disk</span>` : `<span style="color:var(--danger)">Missing on disk</span>`}</dd>
          ${!item._isSubEntry ? `
            <dt>Resource ID</dt>
            <dd>
              <span class="copy-inline">
                <code>${escapeHtml(item.resource_id)}</code>
                <button id="copy-id-btn" class="icon-btn-tiny" title="Copy Resource ID" aria-label="Copy Resource ID">${UI_ICONS.copy}</button>
              </span>
            </dd>
            <dt>Created</dt>
            <dd title="${escapeHtml(formatExactTime(item.datetime_created))}">${formatExactTime(item.datetime_created)}</dd>
          ` : `
            <dt>Relative Path</dt>
            <dd class="mono">${escapeHtml(item.rel_path)}</dd>
          `}
          <dt>Modified</dt>
          <dd title="${escapeHtml(formatExactTime(item.datetime_modified))}">${formatExactTime(item.datetime_modified)}</dd>
          ${!item._isSubEntry ? `
            <dt>MD5</dt>
            <dd id="insp-md5-cell">
              ${md5
                ? `<span class="copy-inline"><code>${escapeHtml(md5)}</code><button id="copy-md5-btn" class="icon-btn-tiny" title="Copy MD5" aria-label="Copy MD5">${UI_ICONS.copy}</button></span>`
                : `<button id="compute-md5-btn" class="btn btn-sm btn-secondary" ${!item.exists_on_disk ? "disabled" : ""}>Compute MD5</button>`
              }
            </dd>
          ` : ""}
        </dl>
      </div>

      ${!item._isSubEntry ? renderAttributionSection(item) : ""}
    `;

    if (previewKind === "image" && item.exists_on_disk && canDownload) {
      loadThumbnailInto(item, panel.querySelector("#insp-thumb"));
    }

    panel.querySelector("#insp-open-btn")?.addEventListener("click", () => activateItem(item));
    panel.querySelector("#insp-dl-btn")?.addEventListener("click", () => downloadSingleItem(item));
    panel.querySelector("#insp-edit-btn")?.addEventListener("click", () => {
      state.editingResourceId = item.resource_id;
      renderInspector();
    });
    panel.querySelector("#insp-del-btn")?.addEventListener("click", () => confirmDeleteItems([item]));
    panel.querySelector("#copy-id-btn")?.addEventListener("click", () =>
      copyText(item.resource_id, "Resource ID copied")
    );
    panel.querySelector("#copy-md5-btn")?.addEventListener("click", () =>
      copyText(md5, "MD5 checksum copied")
    );
    panel.querySelector("#compute-md5-btn")?.addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      btn.disabled = true;
      btn.textContent = "Computing…";
      try {
        const detailed = await apiJson(
          `${API_BASE}/resources/${repo}/${item.resource_id}/inspect?include_checksum=true`
        );
        if (detailed.md5_checksum) {
          state.md5Cache.set(key, detailed.md5_checksum);
          renderInspector();
        } else {
          toast("Checksum unavailable", "error");
        }
      } catch (err) {
        toast(`Failed to compute MD5: ${err.message}`, "error");
      }
    });

    panel.querySelector("#edit-cancel-btn")?.addEventListener("click", () => {
      state.editingResourceId = null;
      renderInspector();
    });

    panel.querySelector("#insp-edit-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const newName = panel.querySelector("#edit-name-input").value.trim();
      const newDesc = panel.querySelector("#edit-desc-input").value;
      if (!newName) return;
      try {
        await apiJson(`${CORE_API}/${repo}/${item.resource_id}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name: newName, description: newDesc }),
        });
        state.editingResourceId = null;
        toast("Metadata updated", "success");
        await loadRepository(repo, { silent: true });
      } catch (err) {
        toast(`Update failed: ${err.message}`, "error");
      }
    });
  }

  function renderAttributionSection(item) {
    const data = item.data || {};
    if (item._repo === "assets") {
      const recorded = data.user_account;
      const live = data.resolved_user_account;
      return `
        <div class="inspector-section">
          <div class="inspector-section-header"><span>Asset Attribution</span></div>
          <dl class="meta-list">
            <dt>Uploaded By</dt>
            <dd>${recorded ? escapeHtml(recorded.username) : `<span class="muted">System / Plugin</span>`}${
              live && live.username !== recorded.username
                ? ` <span class="muted">(now ${escapeHtml(live.username)})</span>`
                : ""
            }</dd>
            <dt>Role at Upload</dt>
            <dd>${recorded ? escapeHtml(recorded.role) : "—"}</dd>
            <dt>Account ID</dt>
            <dd class="mono">${recorded ? escapeHtml(recorded.user_account_id) : "—"}</dd>
            <dt>Account Status</dt>
            <dd>${
              !recorded
                ? `<span class="muted">N/A</span>`
                : live
                  ? `<span style="color:var(--success)">Active (${escapeHtml(live.role?.name || recorded.role)})</span>`
                  : `<span style="color:var(--warning)">Account removed</span>`
            }</dd>
          </dl>
        </div>
      `;
    }

    if (item._repo === "artifacts") {
      const recorded = data.agent;
      const live = data.resolved_agent;
      return `
        <div class="inspector-section">
          <div class="inspector-section-header"><span>Producing Agent</span></div>
          <dl class="meta-list">
            <dt>Agent Name</dt>
            <dd>${recorded ? escapeHtml(recorded.name) : `<span class="muted">Unattributed</span>`}</dd>
            <dt>Agent Type</dt>
            <dd>${recorded ? escapeHtml(recorded.agent_type) : "—"}</dd>
            <dt>Agent ID</dt>
            <dd class="mono">${recorded ? escapeHtml(recorded.agent_id) : "—"}</dd>
            <dt>Live Agent</dt>
            <dd>${
              !recorded
                ? `<span class="muted">N/A</span>`
                : live
                  ? `<span style="color:var(--success)">Registered</span>`
                  : `<span style="color:var(--warning)">Not currently registered</span>`
            }</dd>
          </dl>
        </div>
      `;
    }

    if (item._repo === "payloads") {
      const tpl = data.agent_template;
      const live = data.resolved_agent_template;
      const buildParams = data.build_parameters || {};
      const payloadData = data.payload_data || {};
      const paramRows = Object.entries(buildParams);
      const extraRows = Object.entries(payloadData);
      return `
        <div class="inspector-section">
          <div class="inspector-section-header"><span>Payload Build Metadata</span></div>
          <dl class="meta-list">
            <dt>Template</dt>
            <dd>${tpl ? escapeHtml(tpl.name) : "—"}</dd>
            <dt>Label</dt>
            <dd class="mono">${tpl ? escapeHtml(tpl.label) : "—"}</dd>
            <dt>Status</dt>
            <dd>${live ? `<span style="color:var(--success)">Loaded</span>` : `<span style="color:var(--warning)">Template unavailable</span>`}</dd>
          </dl>
          ${paramRows.length ? `
            <div class="inspector-section-header" style="margin-top:6px"><span>Build Parameters</span></div>
            <table class="kv-table">
              ${paramRows.map(([k, v]) => `<tr><td>${escapeHtml(k)}</td><td>${escapeHtml(typeof v === "object" ? JSON.stringify(v) : String(v))}</td></tr>`).join("")}
            </table>
          ` : ""}
          ${extraRows.length ? `
            <div class="inspector-section-header" style="margin-top:6px"><span>Payload Data</span></div>
            <table class="kv-table">
              ${extraRows.map(([k, v]) => `<tr><td>${escapeHtml(k)}</td><td>${escapeHtml(typeof v === "object" ? JSON.stringify(v) : String(v))}</td></tr>`).join("")}
            </table>
          ` : ""}
        </div>
      `;
    }
    return "";
  }

  function renderRepositorySummaryInspector(panel) {
    const repo = state.dirContext ? state.dirContext.repo : state.activeRepo;
    const items = getCurrentItemsRaw();
    const dirs = items.filter((it) => it.is_directory).length;
    const files = items.length - dirs;
    const totalBytes = items.reduce((acc, it) => acc + (it.size || 0), 0);

    const byCat = {};
    for (const it of items) {
      const c = it.file_info?.category || "binary";
      byCat[c] = (byCat[c] || 0) + 1;
    }

    panel.innerHTML = `
      <div class="inspector-header-block">
        <h3 class="inspector-name">${escapeHtml(state.dirContext ? state.dirContext.resource.name : REPO_META[repo].label)}</h3>
        <p class="inspector-desc">${escapeHtml(state.dirContext ? "Inside directory resource" : REPO_META[repo].desc)}</p>
      </div>
      <div class="inspector-section">
        <div class="inspector-section-header"><span>Summary</span></div>
        <dl class="meta-list">
          <dt>Total Items</dt>
          <dd>${items.length}</dd>
          <dt>Files</dt>
          <dd>${files}</dd>
          <dt>Folders</dt>
          <dd>${dirs}</dd>
          <dt>Total Size</dt>
          <dd>${formatBytes(totalBytes)}</dd>
        </dl>
      </div>
      ${Object.keys(byCat).length ? `
        <div class="inspector-section">
          <div class="inspector-section-header"><span>Breakdown</span></div>
          <table class="kv-table">
            ${Object.entries(byCat).map(([k, v]) => `<tr><td>${escapeHtml(k)}</td><td>${v}</td></tr>`).join("")}
          </table>
        </div>
      ` : ""}
      <div class="inspector-section">
        <div class="inspector-section-header"><span>Shortcuts</span></div>
        <dl class="meta-list">
          <dt><kbd>Space</kbd></dt><dd>Quick preview</dd>
          <dt><kbd>Enter</kbd></dt><dd>Open / preview</dd>
          <dt><kbd>Backspace</kbd></dt><dd>Parent folder</dd>
          <dt><kbd>/</kbd></dt><dd>Focus search</dd>
        </dl>
      </div>
    `;
  }

  // ---------------------------------------------------------------------------
  // URL Helpers & Downloads
  // ---------------------------------------------------------------------------

  function contentUrlForItem(item, download = false) {
    const params = new URLSearchParams();
    if (item._isSubEntry && item.rel_path) params.set("subpath", item.rel_path);
    if (download) params.set("download", "true");
    const qs = params.toString();
    return `${API_BASE}/resources/${item._repo}/${item.resource_id}/content${qs ? `?${qs}` : ""}`;
  }

  function triggerBlobDownload(blob, filename) {
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
  }

  async function downloadSingleItem(item) {
    if (!canRepo(item._repo, "download")) {
      toast("You do not have permission to download from this repository.", "error");
      return;
    }
    try {
      let url;
      let filename = item.name;
      if (item._isSubEntry) {
        if (item.is_directory) {
          toast("Download the parent directory resource to save nested folders.", "info");
          return;
        }
        url = contentUrlForItem(item, true);
      } else {
        url = `${CORE_API}/${item._repo}/${item.resource_id}/download`;
        if (item.is_directory && !filename.toLowerCase().endsWith(".zip")) {
          filename = `${filename}.zip`;
        }
      }
      toast(`Downloading ${filename}…`, "info");
      const resp = await apiFetch(url);
      if (!resp.ok) throw new Error(`Download failed (${resp.status})`);
      const blob = await resp.blob();
      triggerBlobDownload(blob, filename);
    } catch (err) {
      toast(err.message || "Download failed", "error");
    }
  }

  async function batchDownloadSelected(customItems = null) {
    const items = customItems || getSelectedItems();
    if (!items.length) return;
    if (items.length === 1) {
      await downloadSingleItem(items[0]);
      return;
    }
    if (items.some((it) => it._isSubEntry)) {
      for (const it of items) {
        if (!it.is_directory) await downloadSingleItem(it);
      }
      return;
    }
    const repo = items[0]._repo;
    if (!canRepo(repo, "download")) {
      toast("You do not have download permission.", "error");
      return;
    }
    try {
      toast(`Packaging ${items.length} items into ZIP…`, "info");
      const resp = await apiFetch(`${API_BASE}/resources/${repo}/batch-download`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ resource_ids: items.map((it) => it.resource_id) }),
      });
      if (!resp.ok) {
        let msg = `Batch download failed (${resp.status})`;
        try {
          msg = (await resp.json()).detail || msg;
        } catch {
          // ignore
        }
        throw new Error(msg);
      }
      const blob = await resp.blob();
      triggerBlobDownload(blob, `consortium-${repo}-${items.length}-items.zip`);
    } catch (err) {
      toast(err.message || "Batch download failed", "error");
    }
  }

  // ---------------------------------------------------------------------------
  // Delete Confirmation
  // ---------------------------------------------------------------------------

  function confirmDeleteItems(items) {
    if (!items.length) return;
    const repo = items[0]._repo;
    $("confirm-title").textContent =
      items.length === 1 ? `Delete ${REPO_META[repo].singular}` : `Delete ${items.length} Items`;
    $("confirm-message").textContent =
      items.length === 1
        ? `Permanently delete "${items[0].name}" from ${REPO_META[repo].label}? This removes the stored file or directory from disk and cannot be undone.`
        : `Permanently delete ${items.length} selected resources from ${REPO_META[repo].label}? This cannot be undone.`;

    state.confirmCallback = async () => {
      let deleted = 0;
      for (const it of items) {
        try {
          await apiJson(`${CORE_API}/${repo}/${it.resource_id}`, { method: "DELETE" });
          state.selectedKeys.delete(itemKey(it));
          deleted++;
        } catch (err) {
          toast(`Failed to delete ${it.name}: ${err.message}`, "error");
        }
      }
      if (deleted > 0) {
        toast(`Deleted ${deleted} item${deleted === 1 ? "" : "s"}`, "success");
        await loadRepository(repo, { silent: true });
      }
    };
    $("confirm-modal").classList.remove("hidden");
  }

  function closeConfirmModal() {
    state.confirmCallback = null;
    $("confirm-modal").classList.add("hidden");
  }

  // ---------------------------------------------------------------------------
  // Drag & Drop (External Upload + Internal Dock)
  // ---------------------------------------------------------------------------

  function showDragDock(show) {
    const dock = $("drag-action-dock");
    dock.classList.toggle("hidden", !show);
    dock.setAttribute("aria-hidden", String(!show));
  }

  async function readEntryRecursively(entry, prefix = "") {
    if (entry.isFile) {
      return new Promise((resolve, reject) => {
        entry.file(
          (file) => resolve([{ file, relPath: prefix ? `${prefix}/${file.name}` : file.name }]),
          reject
        );
      });
    }
    if (entry.isDirectory) {
      const reader = entry.createReader();
      const allEntries = [];
      const readBatch = () =>
        new Promise((resolve, reject) => reader.readEntries(resolve, reject));
      while (true) {
        const batch = await readBatch();
        if (!batch.length) break;
        allEntries.push(...batch);
      }
      const nextPrefix = prefix ? `${prefix}/${entry.name}` : entry.name;
      const nested = [];
      for (const child of allEntries) {
        nested.push(...(await readEntryRecursively(child, nextPrefix)));
      }
      return nested;
    }
    return [];
  }

  async function extractDroppedPayloads(dataTransfer) {
    const items = Array.from(dataTransfer.items || []);
    const entries = items
      .map((item) => (typeof item.webkitGetAsEntry === "function" ? item.webkitGetAsEntry() : null))
      .filter(Boolean);

    const queueAdditions = [];
    if (entries.length > 0) {
      for (const entry of entries) {
        if (entry.isDirectory) {
          const folderFiles = await readEntryRecursively(entry, "");
          if (folderFiles.length > 0) {
            queueAdditions.push({
              id: crypto.randomUUID ? crypto.randomUUID() : String(Math.random()),
              kind: "folder",
              name: entry.name,
              description: "",
              files: folderFiles,
              totalSize: folderFiles.reduce((acc, f) => acc + f.file.size, 0),
            });
          }
        } else if (entry.isFile) {
          const list = await readEntryRecursively(entry, "");
          for (const { file } of list) {
            queueAdditions.push({
              id: crypto.randomUUID ? crypto.randomUUID() : String(Math.random()),
              kind: "file",
              name: file.name,
              description: "",
              file,
              isArchive: ARCHIVE_RE.test(file.name),
              extractAsDirectory: false,
              totalSize: file.size,
            });
          }
        }
      }
      return queueAdditions;
    }

    for (const file of Array.from(dataTransfer.files || [])) {
      queueAdditions.push({
        id: crypto.randomUUID ? crypto.randomUUID() : String(Math.random()),
        kind: "file",
        name: file.name,
        description: "",
        file,
        isArchive: ARCHIVE_RE.test(file.name),
        extractAsDirectory: false,
        totalSize: file.size,
      });
    }
    return queueAdditions;
  }

  function addFilesToQueue(fileList, isFolderInput = false) {
    const files = Array.from(fileList || []);
    if (!files.length) return;
    if (isFolderInput) {
      const folderName = (files[0].webkitRelativePath || "folder").split("/")[0] || "folder";
      const entries = files.map((file) => ({
        file,
        relPath: file.webkitRelativePath || file.name,
      }));
      state.uploadQueue.push({
        id: crypto.randomUUID ? crypto.randomUUID() : String(Math.random()),
        kind: "folder",
        name: folderName,
        description: "",
        files: entries,
        totalSize: entries.reduce((acc, f) => acc + f.file.size, 0),
      });
    } else {
      for (const file of files) {
        state.uploadQueue.push({
          id: crypto.randomUUID ? crypto.randomUUID() : String(Math.random()),
          kind: "file",
          name: file.name,
          description: "",
          file,
          isArchive: ARCHIVE_RE.test(file.name),
          extractAsDirectory: false,
          totalSize: file.size,
        });
      }
    }
    renderUploadQueue();
  }

  function openUploadModal() {
    if (!canRepo("assets", "upload")) {
      toast("You do not have permission to upload assets.", "error");
      return;
    }
    renderUploadQueue();
    $("upload-modal").classList.remove("hidden");
  }

  function closeUploadModal() {
    $("upload-modal").classList.add("hidden");
  }

  function renderUploadQueue() {
    const container = $("upload-queue");
    $("upload-start-btn").disabled = state.uploadQueue.length === 0;
    $("upload-start-btn").textContent =
      state.uploadQueue.length > 0
        ? `Upload ${state.uploadQueue.length} Item${state.uploadQueue.length === 1 ? "" : "s"}`
        : "Upload";

    if (!state.uploadQueue.length) {
      container.innerHTML = `<div class="muted" style="text-align:center;padding:14px">No files queued yet.</div>`;
      return;
    }

    container.innerHTML = "";
    state.uploadQueue.forEach((entry) => {
      const row = document.createElement("div");
      row.className = "queue-item";
      row.innerHTML = `
        <div class="queue-item-head">
          <div class="queue-item-title">
            ${entry.kind === "folder" ? UI_ICONS.folder : UI_ICONS.file}
            <strong>${escapeHtml(entry.name)}</strong>
            <span class="muted"> · ${formatBytes(entry.totalSize)}${entry.kind === "folder" ? ` (${entry.files.length} files)` : ""}</span>
          </div>
          <button type="button" class="icon-btn-tiny remove-q" title="Remove" aria-label="Remove">${UI_ICONS.close}</button>
        </div>
        <div class="queue-item-inputs">
          <input type="text" class="q-name" value="${escapeHtml(entry.name)}" placeholder="Display name">
          <input type="text" class="q-desc" value="${escapeHtml(entry.description)}" placeholder="Optional description">
        </div>
        ${entry.kind === "file" && entry.isArchive ? `
          <label class="checkbox-field">
            <input type="checkbox" class="q-extract" ${entry.extractAsDirectory ? "checked" : ""}>
            <span>Extract archive into a directory asset</span>
          </label>
        ` : ""}
      `;
      row.querySelector(".remove-q").addEventListener("click", () => {
        state.uploadQueue = state.uploadQueue.filter((q) => q.id !== entry.id);
        renderUploadQueue();
      });
      row.querySelector(".q-name").addEventListener("input", (e) => {
        entry.name = e.target.value;
      });
      row.querySelector(".q-desc").addEventListener("input", (e) => {
        entry.description = e.target.value;
      });
      row.querySelector(".q-extract")?.addEventListener("change", (e) => {
        entry.extractAsDirectory = e.target.checked;
      });
      container.appendChild(row);
    });
  }

  function xhrUpload(url, formData, onProgress) {
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", url);
      if (state.token) {
        xhr.setRequestHeader("Authorization", `Bearer ${state.token}`);
      }
      xhr.upload.onprogress = (event) => {
        if (event.lengthComputable && onProgress) {
          onProgress(Math.round((event.loaded / event.total) * 100));
        }
      };
      xhr.onload = () => {
        if (xhr.status === 401) {
          handleUnauthorized();
          reject(new Error("Session expired."));
          return;
        }
        if (xhr.status >= 200 && xhr.status < 300) {
          try {
            resolve(JSON.parse(xhr.responseText));
          } catch {
            resolve(null);
          }
        } else {
          let msg = `Upload failed (${xhr.status})`;
          try {
            const err = JSON.parse(xhr.responseText);
            msg = err.error?.message || err.detail || msg;
          } catch {
            // ignore
          }
          reject(new Error(msg));
        }
      };
      xhr.onerror = () => reject(new Error("Network error during upload."));
      xhr.send(formData);
    });
  }

  async function runUploadItems(items) {
    if (!items.length) return;
    const tray = $("upload-progress-tray");
    tray.classList.remove("hidden");
    tray.innerHTML = "";

    const rows = items.map((item) => {
      const el = document.createElement("div");
      el.className = "progress-row";
      el.innerHTML = `
        <div class="progress-row-head">
          <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${escapeHtml(item.name)}</span>
          <span class="pct muted">0%</span>
        </div>
        <div class="progress-bar"><div class="progress-fill" style="width:0%"></div></div>
      `;
      tray.appendChild(el);
      return el;
    });

    let succeeded = 0;
    for (let i = 0; i < items.length; i++) {
      const item = items[i];
      const row = rows[i];
      const pctEl = row.querySelector(".pct");
      const fillEl = row.querySelector(".progress-fill");
      const onProgress = (pct) => {
        pctEl.textContent = `${pct}%`;
        fillEl.style.width = `${pct}%`;
      };

      try {
        if (item.kind === "folder") {
          const form = new FormData();
          form.append("name", item.name || "uploaded-folder");
          form.append("description", item.description || "");
          for (const entry of item.files) {
            form.append("files", entry.file, entry.file.name);
            form.append("relative_paths", entry.relPath);
          }
          await xhrUpload(`${API_BASE}/assets/upload-folder`, form, onProgress);
        } else {
          const form = new FormData();
          form.append("file", item.file, item.file.name);
          if (item.name) form.append("name", item.name);
          if (item.description) form.append("description", item.description);
          form.append("is_directory", item.extractAsDirectory ? "true" : "false");
          await xhrUpload(`${CORE_API}/assets`, form, onProgress);
        }
        onProgress(100);
        pctEl.textContent = "Done";
        pctEl.style.color = "var(--success)";
        succeeded++;
      } catch (err) {
        pctEl.textContent = "Failed";
        pctEl.style.color = "var(--danger)";
        toast(`Upload failed (${item.name}): ${err.message}`, "error");
      }
    }

    if (succeeded > 0) {
      toast(`Uploaded ${succeeded} asset${succeeded === 1 ? "" : "s"}`, "success");
      state.activeRepo = "assets";
      state.dirContext = null;
      await loadRepository("assets", { silent: true });
    }

    setTimeout(() => {
      tray.classList.add("hidden");
      tray.innerHTML = "";
    }, 1800);
  }

  // ---------------------------------------------------------------------------
  // In-Browser App Previews
  // ---------------------------------------------------------------------------

  function availablePreviewModes(item) {
    const kind = item.file_info?.preview_kind || "binary";
    const mime = item.file_info?.mime_type || "";
    switch (kind) {
      case "image":
        return mime === "image/svg+xml"
          ? [
              { id: "image", label: "Image" },
              { id: "source", label: "Source" },
              { id: "hex", label: "Hex" },
            ]
          : [
              { id: "image", label: "Image" },
              { id: "hex", label: "Hex" },
            ];
      case "pdf":
        return [
          { id: "pdf", label: "PDF Viewer" },
          { id: "hex", label: "Hex" },
        ];
      case "video":
      case "audio":
        return [
          { id: kind, label: "Player" },
          { id: "hex", label: "Hex" },
        ];
      case "markdown":
        return [
          { id: "markdown", label: "Rendered" },
          { id: "source", label: "Source" },
          { id: "hex", label: "Hex" },
        ];
      case "csv":
        return [
          { id: "csv", label: "Table" },
          { id: "source", label: "Source" },
          { id: "hex", label: "Hex" },
        ];
      case "json":
        return [
          { id: "json", label: "Tree" },
          { id: "source", label: "Source" },
          { id: "hex", label: "Hex" },
        ];
      case "html":
        return [
          { id: "html", label: "Sandboxed" },
          { id: "source", label: "Source" },
          { id: "hex", label: "Hex" },
        ];
      case "archive":
        return [
          { id: "archive", label: "Archive" },
          { id: "hex", label: "Hex" },
        ];
      case "code":
      case "text":
        return [
          { id: "source", label: "Code / Text" },
          { id: "hex", label: "Hex" },
        ];
      default:
        return [
          { id: "hex", label: "Hex & ASCII" },
          { id: "strings", label: "Strings" },
          { id: "source", label: "Raw Text" },
        ];
    }
  }

  async function openPreview(item) {
    if (item.is_directory) {
      activateItem(item);
      return;
    }
    cleanupPreviewResources();

    const modes = availablePreviewModes(item);
    state.preview = {
      item,
      modes,
      mode: modes[0].id,
      blobUrl: null,
      textCache: null,
      hexOffset: 0,
      wrap: false,
      findQuery: "",
      zoom: 100,
      checkerboard: true,
      csvSortCol: -1,
      csvSortAsc: true,
      csvFilter: "",
      largeFileConfirmed: false,
      abortController: new AbortController(),
      blobPromise: null,
      renderId: 0,
      memberViewId: 0,
      memberBlobUrl: null,
    };

    const cat = item.file_info?.category || "binary";
    const kind = item.file_info?.preview_kind || "binary";
    $("preview-icon").className = `file-icon-box cat-${cat}`;
    $("preview-icon").innerHTML = categoryIconSvg(cat, kind);
    $("preview-title").textContent = item.name;
    $("preview-subtitle").textContent = `${formatBytes(item.size)} · ${item.file_info?.signature || item.file_info?.mime_type || "File"}`;

    updatePreviewNavButtons();
    renderPreviewModeTabs();
    $("preview-modal").classList.remove("hidden");
    await renderPreviewMode();
  }

  function revokeMemberBlobUrl(p) {
    if (p.memberBlobUrl) {
      URL.revokeObjectURL(p.memberBlobUrl);
      p.memberBlobUrl = null;
    }
  }

  function cleanupPreviewResources() {
    state.preview?.abortController.abort();
    if (state.preview) revokeMemberBlobUrl(state.preview);
    if (state.preview?.blobUrl) {
      URL.revokeObjectURL(state.preview.blobUrl);
      state.preview.blobUrl = null;
    }
  }

  function closePreview() {
    cleanupPreviewResources();
    state.preview = null;
    $("preview-modal").classList.add("hidden");
    $("preview-body").innerHTML = "";
    $("preview-toolbar").innerHTML = "";
    $("preview-toolbar").classList.add("hidden");
  }

  function getPreviewableNeighbors() {
    return getVisibleItems().filter((it) => !it.is_directory && it.exists_on_disk);
  }

  function updatePreviewNavButtons() {
    if (!state.preview) return;
    const list = getPreviewableNeighbors();
    const idx = list.findIndex((it) => itemKey(it) === itemKey(state.preview.item));
    $("preview-prev-btn").disabled = idx <= 0;
    $("preview-next-btn").disabled = idx < 0 || idx >= list.length - 1;
  }

  function stepPreview(delta) {
    if (!state.preview) return;
    const list = getPreviewableNeighbors();
    const idx = list.findIndex((it) => itemKey(it) === itemKey(state.preview.item));
    const next = list[idx + delta];
    if (next) openPreview(next);
  }

  function renderPreviewModeTabs() {
    const tabs = $("preview-mode-tabs");
    tabs.innerHTML = "";
    if (!state.preview) return;
    for (const mode of state.preview.modes) {
      const btn = document.createElement("button");
      btn.className = `seg-btn${state.preview.mode === mode.id ? " active" : ""}`;
      btn.textContent = mode.label;
      btn.addEventListener("click", () => {
        state.preview.mode = mode.id;
        renderPreviewModeTabs();
        renderPreviewMode();
      });
      tabs.appendChild(btn);
    }
  }

  // Preview fetches use the preview's AbortController, which closing the preview or
  // opening another file aborts. Every renderPreviewMode() call bumps p.renderId, and
  // a fetch records the id when it starts, so a result (or failure) that arrives after
  // a newer render began throws StalePreviewError instead of drawing over it. Renderers
  // must start their first fetch before any other await so the id they record is theirs.
  class StalePreviewError extends Error {}

  function assertPreviewCurrent(p, renderId) {
    if (state.preview !== p || p.renderId !== renderId) throw new StalePreviewError();
  }

  function isCancelledPreview(err) {
    return err instanceof StalePreviewError || err.name === "AbortError";
  }

  async function fetchPreviewBlobUrl(p, mimeOverride) {
    const resp = await apiFetch(contentUrlForItem(p.item, false), { signal: p.abortController.signal });
    if (!resp.ok) throw new Error(`Failed to fetch content (${resp.status})`);
    let blob = await resp.blob();
    if (mimeOverride && blob.type !== mimeOverride) {
      blob = new Blob([blob], { type: mimeOverride });
    }
    p.blobUrl = URL.createObjectURL(blob);
    return p.blobUrl;
  }

  async function ensurePreviewBlobUrl(mimeOverride = null) {
    const p = state.preview;
    const renderId = p.renderId;
    // Switching modes while a download is in flight reuses it instead of starting
    // a second full download of the same file.
    if (!p.blobPromise) {
      p.blobPromise = fetchPreviewBlobUrl(p, mimeOverride).catch((err) => {
        p.blobPromise = null;
        throw err;
      });
    }
    const url = await p.blobPromise;
    assertPreviewCurrent(p, renderId);
    return url;
  }

  async function ensurePreviewText() {
    const p = state.preview;
    const renderId = p.renderId;
    if (p.textCache) return p.textCache;
    const item = p.item;
    const params = new URLSearchParams();
    if (item._isSubEntry && item.rel_path) params.set("subpath", item.rel_path);
    const qs = params.toString();
    const data = await apiJson(
      `${API_BASE}/resources/${item._repo}/${item.resource_id}/preview/text${qs ? `?${qs}` : ""}`,
      { signal: p.abortController.signal }
    );
    p.textCache = data;
    assertPreviewCurrent(p, renderId);
    return data;
  }

  async function renderPreviewMode() {
    const p = state.preview;
    if (!p) return;
    const renderId = ++p.renderId;
    const body = $("preview-body");
    const toolbar = $("preview-toolbar");
    toolbar.innerHTML = "";
    toolbar.classList.add("hidden");
    if (BLOB_PREVIEW_MODES.has(p.mode) && p.item.size > LARGE_PREVIEW_BYTES && !p.largeFileConfirmed) {
      body.innerHTML = `
        <div class="empty-state">
          <h3>Large file</h3>
          <p class="muted">This file is ${escapeHtml(formatBytes(p.item.size))}. Previewing it downloads the whole file into the browser first. The Hex tab reads it in small pages instead.</p>
          <button id="large-preview-load-btn" class="btn btn-sm btn-secondary">Load preview (${escapeHtml(formatBytes(p.item.size))})</button>
        </div>`;
      body.querySelector("#large-preview-load-btn").addEventListener("click", () => {
        p.largeFileConfirmed = true;
        renderPreviewMode();
      });
      return;
    }

    body.innerHTML = `<div class="empty-state"><div class="spinner"></div><p>Loading preview…</p></div>`;

    try {
      if (p.mode === "image") {
        await renderImagePreview(body, toolbar);
      } else if (p.mode === "pdf") {
        await renderPdfPreview(body);
      } else if (p.mode === "video" || p.mode === "audio") {
        await renderMediaPreview(body, p.mode);
      } else if (p.mode === "markdown") {
        await renderMarkdownPreview(body, toolbar);
      } else if (p.mode === "csv") {
        await renderCsvPreview(body, toolbar);
      } else if (p.mode === "json") {
        await renderJsonPreview(body, toolbar);
      } else if (p.mode === "html") {
        await renderHtmlPreview(body, toolbar);
      } else if (p.mode === "archive") {
        await renderArchivePreview(body, toolbar);
      } else if (p.mode === "source") {
        await renderSourcePreview(body, toolbar);
      } else if (p.mode === "hex") {
        await renderHexPreview(body, toolbar);
      } else if (p.mode === "strings") {
        await renderStringsPreview(body, toolbar);
      }
    } catch (err) {
      if (isCancelledPreview(err) || state.preview !== p || p.renderId !== renderId) return;
      body.innerHTML = `<div class="empty-state"><h3>Preview unavailable</h3><p class="muted">${escapeHtml(err.message)}</p></div>`;
    }
  }

  async function renderImagePreview(body, toolbar) {
    const p = state.preview;
    const url = await ensurePreviewBlobUrl();

    toolbar.classList.remove("hidden");
    toolbar.innerHTML = `
      <div class="preview-toolbar-group">
        <button id="img-zoom-out" class="btn btn-sm btn-secondary">−</button>
        <span id="img-zoom-label" class="mono">Fit</span>
        <button id="img-zoom-in" class="btn btn-sm btn-secondary">+</button>
        <button id="img-zoom-fit" class="btn btn-sm btn-secondary">Fit</button>
        <button id="img-zoom-100" class="btn btn-sm btn-secondary">100%</button>
      </div>
      <div class="preview-toolbar-group">
        <span id="img-dims" class="muted mono"></span>
        <button id="img-checker" class="btn btn-sm btn-secondary">Transparency Grid</button>
      </div>
    `;

    body.innerHTML = `<div id="image-stage" class="image-stage${p.checkerboard ? " checkerboard" : ""}"></div>`;
    const stage = body.querySelector("#image-stage");
    const img = document.createElement("img");
    img.src = url;
    img.alt = p.item.name;
    img.style.maxWidth = "100%";
    img.style.maxHeight = "100%";
    stage.appendChild(img);

    let modeFit = true;
    const applyZoom = () => {
      if (modeFit) {
        img.style.width = "";
        img.style.maxWidth = "100%";
        img.style.maxHeight = "100%";
        toolbar.querySelector("#img-zoom-label").textContent = "Fit";
      } else {
        img.style.maxWidth = "none";
        img.style.maxHeight = "none";
        img.style.width = `${Math.round((img.naturalWidth || 600) * (p.zoom / 100))}px`;
        toolbar.querySelector("#img-zoom-label").textContent = `${p.zoom}%`;
      }
    };

    img.onload = () => {
      toolbar.querySelector("#img-dims").textContent =
        `${img.naturalWidth} × ${img.naturalHeight} px`;
    };
    toolbar.querySelector("#img-zoom-in").addEventListener("click", () => {
      modeFit = false;
      p.zoom = Math.min(800, p.zoom + 25);
      applyZoom();
    });
    toolbar.querySelector("#img-zoom-out").addEventListener("click", () => {
      modeFit = false;
      p.zoom = Math.max(10, p.zoom - 25);
      applyZoom();
    });
    toolbar.querySelector("#img-zoom-fit").addEventListener("click", () => {
      modeFit = true;
      p.zoom = 100;
      applyZoom();
    });
    toolbar.querySelector("#img-zoom-100").addEventListener("click", () => {
      modeFit = false;
      p.zoom = 100;
      applyZoom();
    });
    toolbar.querySelector("#img-checker").addEventListener("click", () => {
      p.checkerboard = !p.checkerboard;
      stage.classList.toggle("checkerboard", p.checkerboard);
    });
  }

  async function renderPdfPreview(body) {
    const url = await ensurePreviewBlobUrl("application/pdf");
    body.innerHTML = "";
    const iframe = document.createElement("iframe");
    iframe.className = "iframe-viewer";
    iframe.src = url;
    iframe.title = state.preview.item.name;
    body.appendChild(iframe);
  }

  async function renderMediaPreview(body, kind) {
    const url = await ensurePreviewBlobUrl();
    body.innerHTML = `<div class="media-stage"></div>`;
    const stage = body.querySelector(".media-stage");
    const el = document.createElement(kind === "video" ? "video" : "audio");
    el.controls = true;
    el.src = url;
    el.preload = "metadata";
    stage.appendChild(el);
    const caption = document.createElement("div");
    caption.className = "muted";
    caption.textContent = `${state.preview.item.name} · ${formatBytes(state.preview.item.size)}`;
    stage.appendChild(caption);
  }

  // Line-based syntax highlighting. Each line is tokenized in one pass over the raw
  // text and every token is escaped on its own, so a pattern can never match inside
  // markup an earlier pattern produced. Constructs spanning lines (block comments,
  // multi-line strings) are only recognized when they open and close on one line.
  const C_KW = "if else for while do switch case default break continue return goto sizeof typedef struct union enum static const extern volatile void char short int long float double signed unsigned";
  const JS_KW = "async await break case catch class const continue debugger default delete do else export extends finally for from function if import in instanceof let new of return static super switch this throw try typeof var void while yield true false null undefined";
  const SYNTAX = {
    python: { comments: ["#"], kw: "and as assert async await break class continue def del elif else except finally for from global if import in is lambda match case nonlocal not or pass raise return try while with yield None True False self" },
    javascript: { comments: ["//"], block: true, backtick: true, kw: JS_KW },
    typescript: { comments: ["//"], block: true, backtick: true, kw: `${JS_KW} interface type enum implements readonly public private protected abstract as declare namespace keyof any unknown never string number boolean` },
    go: { comments: ["//"], block: true, backtick: true, kw: "break case chan const continue default defer else fallthrough for func go goto if import interface map package range return select struct switch type var nil true false" },
    rust: { comments: ["//"], block: true, kw: "as async await break const continue crate dyn else enum extern fn for if impl in let loop match mod move mut pub ref return self Self static struct super trait type unsafe use where while true false Some None Ok Err" },
    c: { comments: ["//"], block: true, kw: `${C_KW} NULL true false` },
    cpp: { comments: ["//"], block: true, kw: `${C_KW} class namespace template typename public private protected virtual override new delete this try catch throw using auto nullptr true false bool` },
    csharp: { comments: ["//"], block: true, kw: "abstract as async await base bool break case catch class const continue default delegate do else enum event explicit extern finally for foreach if implicit in interface internal is lock namespace new null object operator out override params private protected public readonly ref return sealed static string struct switch this throw try typeof using var virtual void while true false" },
    java: { comments: ["//"], block: true, kw: "abstract boolean break byte case catch char class const continue default do double else enum extends final finally float for if implements import instanceof int interface long new package private protected public return short static super switch synchronized this throw throws try void volatile while var record true false null" },
    php: { comments: ["//", "#"], block: true, kw: "abstract and array as break case catch class const continue declare default do echo else elseif extends final finally fn for foreach function global if implements include interface namespace new or private protected public require return static switch throw trait try use var while true false null" },
    ruby: { comments: ["#"], kw: "alias and begin break case class def defined do else elsif end ensure for if in module next nil not or redo rescue retry return self super then unless until when while yield true false" },
    bash: { comments: ["#"], kw: "if then else elif fi for in do done while until case esac function select return exit export local readonly declare unset source echo true false" },
    powershell: { comments: ["#"], ci: true, kw: "begin break catch class continue data do dynamicparam else elseif end exit filter finally for foreach function if in param process return switch throw trap try until while $true $false $null" },
    batch: { comments: ["REM ", "rem ", "::"], ci: true, kw: "if else for in do goto call set setlocal endlocal echo exit not exist defined errorlevel" },
    sql: { comments: ["--"], block: true, ci: true, kw: "select from where join left right inner outer full cross on group by order having limit offset insert into values update set delete create table view index drop alter add column primary key foreign references as and or not null is in between like distinct union all case when then else end exists default" },
    json: { comments: [], keys: ":", kw: "true false null" },
    yaml: { comments: ["#"], keys: ": ", kw: "true false null yes no on off" },
    toml: { comments: ["#"], keys: "=", kw: "true false" },
    ini: { comments: [";", "#"], keys: "=", kw: "true false" },
    css: { comments: [], block: true, kw: "important" },
    dockerfile: { comments: ["#"], ci: true, kw: "from as run cmd label expose env add copy entrypoint volume user workdir arg onbuild stopsignal healthcheck shell" },
    makefile: { comments: ["#"], kw: "ifeq ifneq ifdef ifndef else endif include define endef export" },
  };
  const LITERALS = new Set(["true", "false", "null", "undefined", "None", "True", "False", "nil", "NULL", "nullptr", "$true", "$false", "$null", "yes", "no", "on", "off"]);
  const syntaxCache = new Map();

  function syntaxFor(lang) {
    const spec = SYNTAX[lang];
    if (!spec) return null;
    if (!syntaxCache.has(lang)) {
      const escapeRe = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      const commentAlts = spec.comments.map((c) => `${escapeRe(c)}.*`);
      if (spec.block) commentAlts.push("/\\*.*?(?:\\*/|$)");
      const stringAlts = [`"(?:\\\\.|[^"\\\\])*"`, `'(?:\\\\.|[^'\\\\])*'`];
      if (spec.backtick) stringAlts.push("`(?:\\\\.|[^`\\\\])*`");
      const pattern = new RegExp(
        `(${commentAlts.length ? commentAlts.join("|") : "(?!)"})` +
          `|(${stringAlts.join("|")})` +
          `|(\\b(?:0[xX][\\da-fA-F]+|\\d[\\d_]*(?:\\.\\d+)?(?:[eE][+-]?\\d+)?)\\b)` +
          `|([A-Za-z_$][\\w$]*)`,
        "g"
      );
      const words = spec.kw.split(/\s+/).map((w) => (spec.ci ? w.toLowerCase() : w));
      syntaxCache.set(lang, { pattern, keywords: new Set(words), ci: Boolean(spec.ci), keys: spec.keys });
    }
    return syntaxCache.get(lang);
  }

  function tokenClass(syntax, rawLine, match) {
    const [text, comment, string, number, word] = match;
    const before = rawLine.slice(0, match.index);
    const after = rawLine.slice(match.index + text.length);
    // keys ":" is JSON (any following colon), ": " is YAML (colon then whitespace or
    // end of line, so `http://` is not a key), "=" is TOML/INI (first token on a line).
    const isKey =
      (syntax.keys === ":" && /^\s*:/.test(after)) ||
      (syntax.keys === ": " && /^\s*:(\s|$)/.test(after)) ||
      (syntax.keys === "=" && /^\s*$/.test(before) && /^\s*=/.test(after));
    if (comment) return "tok-com";
    if (string) return isKey ? "tok-key" : "tok-str";
    if (number) return "tok-num";
    const normalized = syntax.ci ? word.toLowerCase() : word;
    if (syntax.keywords.has(normalized)) return LITERALS.has(normalized) ? "tok-lit" : "tok-kw";
    if (isKey) return "tok-key";
    if (/^\(/.test(after)) return "tok-fn";
    return null;
  }

  function highlightLine(rawLine, lang) {
    const syntax = syntaxFor(lang);
    if (!syntax) return escapeHtml(rawLine);
    let html = "";
    let last = 0;
    for (const match of rawLine.matchAll(syntax.pattern)) {
      const cls = tokenClass(syntax, rawLine, match);
      html += escapeHtml(rawLine.slice(last, match.index));
      html += cls ? `<span class="${cls}">${escapeHtml(match[0])}</span>` : escapeHtml(match[0]);
      last = match.index + match[0].length;
    }
    return html + escapeHtml(rawLine.slice(last));
  }

  async function renderSourcePreview(body, toolbar) {
    const p = state.preview;
    const data = await ensurePreviewText();
    const lang = data.file_info?.language || "plaintext";
    const lines = data.text.split("\n");

    toolbar.classList.remove("hidden");
    toolbar.innerHTML = `
      <div class="preview-toolbar-group">
        <span class="muted">${lines.length.toLocaleString()} lines · ${escapeHtml(data.encoding)}${data.truncated ? ` · <strong style="color:var(--warning)">Truncated to ${formatBytes(data.preview_size)}</strong>` : ""}</span>
      </div>
      <div class="preview-toolbar-group">
        <input id="code-find" type="search" placeholder="Find in file…" value="${escapeHtml(p.findQuery)}">
        <span id="code-find-count" class="muted"></span>
        <button id="code-wrap-btn" class="btn btn-sm btn-secondary">${p.wrap ? "No Wrap" : "Wrap Lines"}</button>
        <button id="code-copy-btn" class="btn btn-sm btn-secondary">Copy</button>
      </div>
    `;

    const renderLines = () => {
      const q = p.findQuery.trim().toLowerCase();
      let matches = 0;
      const frag = document.createDocumentFragment();
      const pre = document.createElement("div");
      pre.className = `code-viewer${p.wrap ? " wrap" : ""}`;
      for (let i = 0; i < lines.length; i++) {
        const isMatch = q && lines[i].toLowerCase().includes(q);
        if (isMatch) matches++;
        const row = document.createElement("div");
        row.className = `code-line${isMatch ? " match-line" : ""}`;
        row.innerHTML = `<span class="code-ln">${i + 1}</span><span class="code-line-text">${highlightLine(lines[i], lang)}</span>`;
        pre.appendChild(row);
      }
      frag.appendChild(pre);
      body.innerHTML = "";
      body.appendChild(frag);
      toolbar.querySelector("#code-find-count").textContent = q ? `${matches} line${matches === 1 ? "" : "s"}` : "";
    };

    renderLines();

    toolbar.querySelector("#code-find").addEventListener("input", (e) => {
      p.findQuery = e.target.value;
      renderLines();
    });
    toolbar.querySelector("#code-wrap-btn").addEventListener("click", (e) => {
      p.wrap = !p.wrap;
      e.currentTarget.textContent = p.wrap ? "No Wrap" : "Wrap Lines";
      body.querySelector(".code-viewer")?.classList.toggle("wrap", p.wrap);
    });
    toolbar.querySelector("#code-copy-btn").addEventListener("click", () => {
      copyText(data.text, "File text copied");
    });
  }

  function renderMarkdownSafe(md) {
    const lines = md.replace(/\r\n/g, "\n").split("\n");
    const out = [];
    let inCode = false;
    let codeBuf = [];
    let inList = false;

    const inlineFmt = (raw) => {
      let s = escapeHtml(raw);
      s = s.replace(/`([^`]+)`/g, "<code>$1</code>");
      s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
      s = s.replace(/\*([^*]+)\*/g, "<em>$1</em>");
      s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
      return s;
    };

    const closeList = () => {
      if (inList) {
        out.push("</ul>");
        inList = false;
      }
    };

    const splitRow = (row) =>
      row.trim().replace(/^\|/, "").replace(/\|$/, "").split(/(?<!\\)\|/).map((cell) => cell.trim());
    // Split into cells and test each one: a single regex over the whole row backtracks
    // polynomially on long runs of whitespace.
    const isTableDivider = (row) => splitRow(row).every((cell) => /^:?-+:?$/.test(cell));

    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];
      if (
        !inCode &&
        line.includes("|") &&
        i + 1 < lines.length &&
        isTableDivider(lines[i + 1]) &&
        splitRow(lines[i + 1]).length === splitRow(line).length
      ) {
        closeList();
        const aligns = splitRow(lines[i + 1]).map((cell) =>
          cell.endsWith(":") ? (cell.startsWith(":") ? "center" : "right") : "left"
        );
        const cellHtml = (tag, cell, idx) => `<${tag} style="text-align:${aligns[idx] || "left"}">${inlineFmt(cell)}</${tag}>`;
        const head = splitRow(line).map((cell, idx) => cellHtml("th", cell, idx)).join("");
        const rows = [];
        i += 2;
        while (i < lines.length && lines[i].includes("|") && lines[i].trim()) {
          rows.push(`<tr>${splitRow(lines[i]).map((cell, idx) => cellHtml("td", cell, idx)).join("")}</tr>`);
          i++;
        }
        i--;
        out.push(`<table><thead><tr>${head}</tr></thead><tbody>${rows.join("")}</tbody></table>`);
        continue;
      }
      if (line.trim().startsWith("```")) {
        closeList();
        if (!inCode) {
          inCode = true;
          codeBuf = [];
        } else {
          out.push(`<pre><code>${escapeHtml(codeBuf.join("\n"))}</code></pre>`);
          inCode = false;
        }
        continue;
      }
      if (inCode) {
        codeBuf.push(line);
        continue;
      }
      if (!line.trim()) {
        closeList();
        continue;
      }
      const h = line.match(/^(#{1,6})\s+(.*)$/);
      if (h) {
        closeList();
        const lvl = h[1].length;
        out.push(`<h${lvl}>${inlineFmt(h[2])}</h${lvl}>`);
        continue;
      }
      if (line.startsWith("> ")) {
        closeList();
        out.push(`<blockquote>${inlineFmt(line.slice(2))}</blockquote>`);
        continue;
      }
      const li = line.match(/^\s*[-*+]\s+(.*)$/);
      if (li) {
        if (!inList) {
          out.push("<ul>");
          inList = true;
        }
        out.push(`<li>${inlineFmt(li[1])}</li>`);
        continue;
      }
      if (/^---+$/.test(line.trim())) {
        closeList();
        out.push("<hr>");
        continue;
      }
      closeList();
      out.push(`<p>${inlineFmt(line)}</p>`);
    }
    if (inCode) {
      out.push(`<pre><code>${escapeHtml(codeBuf.join("\n"))}</code></pre>`);
    }
    closeList();
    return out.join("\n");
  }

  async function renderMarkdownPreview(body, toolbar) {
    const data = await ensurePreviewText();
    if (data.truncated) {
      toolbar.classList.remove("hidden");
      toolbar.innerHTML = `<span class="muted">Showing rendered preview of the first ${formatBytes(data.preview_size)}.</span>`;
    }
    body.innerHTML = `<article class="markdown-doc">${renderMarkdownSafe(data.text)}</article>`;
  }

  function parseCsv(text, delimiter) {
    const rows = [];
    let row = [];
    let cell = "";
    let inQuotes = false;
    for (let i = 0; i < text.length; i++) {
      const ch = text[i];
      if (inQuotes) {
        if (ch === '"' && text[i + 1] === '"') {
          cell += '"';
          i++;
        } else if (ch === '"') {
          inQuotes = false;
        } else {
          cell += ch;
        }
      } else if (ch === '"') {
        inQuotes = true;
      } else if (ch === delimiter) {
        row.push(cell);
        cell = "";
      } else if (ch === "\n") {
        row.push(cell);
        rows.push(row);
        row = [];
        cell = "";
      } else if (ch !== "\r") {
        cell += ch;
      }
    }
    if (cell.length > 0 || row.length > 0) {
      row.push(cell);
      rows.push(row);
    }
    return rows;
  }

  async function renderCsvPreview(body, toolbar) {
    const p = state.preview;
    const data = await ensurePreviewText();
    const delimiter = p.item.name.toLowerCase().endsWith(".tsv") ? "\t" : ",";
    const parsed = parseCsv(data.text, delimiter);
    const headers = parsed[0] || [];
    const dataRows = parsed.slice(1);

    toolbar.classList.remove("hidden");
    toolbar.innerHTML = `
      <div class="preview-toolbar-group">
        <span class="muted">${dataRows.length.toLocaleString()} rows × ${headers.length} columns${data.truncated ? " (truncated)" : ""}</span>
      </div>
      <div class="preview-toolbar-group">
        <input id="csv-filter" type="search" placeholder="Filter rows…" value="${escapeHtml(p.csvFilter)}">
      </div>
    `;

    const drawTable = () => {
      const q = p.csvFilter.trim().toLowerCase();
      let rows = q
        ? dataRows.filter((r) => r.some((c) => c.toLowerCase().includes(q)))
        : [...dataRows];

      if (p.csvSortCol >= 0) {
        const col = p.csvSortCol;
        const mul = p.csvSortAsc ? 1 : -1;
        rows.sort((a, b) =>
          String(a[col] || "").localeCompare(String(b[col] || ""), undefined, { numeric: true }) * mul
        );
      }

      const maxRender = 1000;
      const sliced = rows.slice(0, maxRender);
      body.innerHTML = `
        <div class="data-table-wrap">
          <table class="data-table">
            <thead>
              <tr>
                ${headers.map((h, i) => `<th data-col="${i}">${escapeHtml(h || `Col ${i + 1}`)}${p.csvSortCol === i ? (p.csvSortAsc ? " ↑" : " ↓") : ""}</th>`).join("")}
              </tr>
            </thead>
            <tbody>
              ${sliced.map((r) => `<tr>${headers.map((_, i) => `<td title="${escapeHtml(r[i] ?? "")}">${escapeHtml(r[i] ?? "")}</td>`).join("")}</tr>`).join("")}
            </tbody>
          </table>
          ${rows.length > maxRender ? `<div class="muted" style="padding:12px">Showing first ${maxRender.toLocaleString()} of ${rows.length.toLocaleString()} matching rows.</div>` : ""}
        </div>
      `;
      body.querySelectorAll("th[data-col]").forEach((th) => {
        th.addEventListener("click", () => {
          const col = Number(th.dataset.col);
          if (p.csvSortCol === col) p.csvSortAsc = !p.csvSortAsc;
          else {
            p.csvSortCol = col;
            p.csvSortAsc = true;
          }
          drawTable();
        });
      });
    };

    drawTable();
    toolbar.querySelector("#csv-filter").addEventListener("input", (e) => {
      p.csvFilter = e.target.value;
      drawTable();
    });
  }

  function buildJsonNode(key, value, depth = 0) {
    const keyHtml = key !== null ? `<span class="tok-key">"${escapeHtml(key)}"</span>: ` : "";
    if (value === null || typeof value !== "object") {
      let valHtml;
      if (typeof value === "string") valHtml = `<span class="tok-str">"${escapeHtml(value)}"</span>`;
      else if (typeof value === "number") valHtml = `<span class="tok-num">${value}</span>`;
      else valHtml = `<span class="tok-lit">${String(value)}</span>`;
      return `<div class="json-leaf">${keyHtml}${valHtml}</div>`;
    }
    const isArray = Array.isArray(value);
    const entries = isArray ? value.map((v, i) => [String(i), v]) : Object.entries(value);
    const summaryLabel = isArray ? `Array(${entries.length})` : `Object(${entries.length})`;
    const open = depth < 2 ? " open" : "";
    return `
      <details${open}>
        <summary>${keyHtml}<span class="muted">${summaryLabel}</span></summary>
        ${entries.slice(0, 500).map(([k, v]) => buildJsonNode(isArray ? k : k, v, depth + 1)).join("")}
        ${entries.length > 500 ? `<div class="json-leaf muted">… ${entries.length - 500} more entries</div>` : ""}
      </details>
    `;
  }

  async function renderJsonPreview(body, toolbar) {
    const data = await ensurePreviewText();
    let parsed;
    try {
      if (state.preview.item.name.toLowerCase().endsWith(".jsonl")) {
        parsed = data.text
          .split("\n")
          .filter((l) => l.trim())
          .map((l) => JSON.parse(l));
      } else {
        parsed = JSON.parse(data.text);
      }
    } catch (err) {
      toolbar.classList.remove("hidden");
      toolbar.innerHTML = `<span style="color:var(--warning)">Invalid JSON (${escapeHtml(err.message)}) — showing raw source</span>`;
      state.preview.mode = "source";
      renderPreviewModeTabs();
      await renderSourcePreview(body, toolbar);
      return;
    }

    toolbar.classList.remove("hidden");
    toolbar.innerHTML = `
      <div class="preview-toolbar-group">
        <span class="muted">Valid JSON${data.truncated ? " (truncated)" : ""}</span>
      </div>
      <div class="preview-toolbar-group">
        <button id="json-expand-btn" class="btn btn-sm btn-secondary">Expand All</button>
        <button id="json-collapse-btn" class="btn btn-sm btn-secondary">Collapse</button>
        <button id="json-copy-btn" class="btn btn-sm btn-secondary">Copy Pretty</button>
      </div>
    `;

    body.innerHTML = `<div class="json-tree">${buildJsonNode(null, parsed, 0)}</div>`;
    toolbar.querySelector("#json-expand-btn").addEventListener("click", () => {
      body.querySelectorAll("details").forEach((d) => (d.open = true));
    });
    toolbar.querySelector("#json-collapse-btn").addEventListener("click", () => {
      body.querySelectorAll("details").forEach((d, i) => (d.open = i === 0));
    });
    toolbar.querySelector("#json-copy-btn").addEventListener("click", () => {
      copyText(JSON.stringify(parsed, null, 2), "Formatted JSON copied");
    });
  }

  async function renderHtmlPreview(body, toolbar) {
    const data = await ensurePreviewText();
    toolbar.classList.remove("hidden");
    toolbar.innerHTML = `
      <div class="preview-toolbar-group">
        <span class="muted">Rendered inside a strict sandboxed iframe (scripts and same-origin access disabled).</span>
      </div>
    `;
    body.innerHTML = "";
    const iframe = document.createElement("iframe");
    iframe.className = "iframe-viewer";
    iframe.setAttribute("sandbox", "");
    iframe.srcdoc = data.text;
    iframe.title = state.preview.item.name;
    body.appendChild(iframe);
  }

  async function renderArchivePreview(body, toolbar) {
    const p = state.preview;
    const renderId = p.renderId;
    const item = p.item;
    const params = new URLSearchParams();
    if (item._isSubEntry && item.rel_path) params.set("subpath", item.rel_path);
    const qs = params.toString();
    const data = await apiJson(
      `${API_BASE}/resources/${item._repo}/${item.resource_id}/preview/archive${qs ? `?${qs}` : ""}`,
      { signal: p.abortController.signal }
    );
    assertPreviewCurrent(p, renderId);

    toolbar.classList.remove("hidden");
    toolbar.innerHTML = `
      <div class="preview-toolbar-group">
        <span class="muted">${escapeHtml(data.archive_format.toUpperCase())} archive · ${data.total_entries} entr${data.total_entries === 1 ? "y" : "ies"}${data.truncated ? " (list truncated)" : ""}</span>
      </div>
    `;

    body.innerHTML = `
      <div class="archive-explorer">
        <div style="flex:1;overflow:auto">
          <table class="archive-table">
            <thead>
              <tr>
                <th>Entry Path</th>
                <th style="width:110px">Size</th>
                <th style="width:110px">Compressed</th>
                <th style="width:140px">Actions</th>
              </tr>
            </thead>
            <tbody>
              ${data.entries
                .map(
                  (e, i) => `
                <tr>
                  <td class="mono"><span class="name-cell"><span class="file-icon-box muted">${e.is_directory ? UI_ICONS.folder : UI_ICONS.file}</span><span>${escapeHtml(e.name)}</span></span></td>
                  <td class="mono">${e.is_directory ? "—" : formatBytes(e.size)}</td>
                  <td class="mono">${e.compressed_size != null ? formatBytes(e.compressed_size) : "—"}</td>
                  <td>
                    ${!e.is_directory ? `
                      <button class="btn btn-sm btn-secondary arch-view" data-idx="${i}">Inspect</button>
                      <button class="icon-btn-tiny arch-dl" data-idx="${i}" title="Download entry" aria-label="Download entry">${UI_ICONS.download}</button>
                    ` : ""}
                  </td>
                </tr>
              `
                )
                .join("")}
            </tbody>
          </table>
        </div>
        <div id="archive-member-pane" class="archive-member-preview hidden"></div>
      </div>
    `;

    const memberUrl = (memberName, dl = false) => {
      const p = new URLSearchParams({ member: memberName });
      if (item._isSubEntry && item.rel_path) p.set("subpath", item.rel_path);
      if (dl) p.set("download", "true");
      return `${API_BASE}/resources/${item._repo}/${item.resource_id}/preview/archive-member?${p.toString()}`;
    };

    body.querySelectorAll(".arch-dl").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const entry = data.entries[Number(btn.dataset.idx)];
        try {
          const resp = await apiFetch(memberUrl(entry.name, true));
          if (!resp.ok) throw new Error(`Download failed (${resp.status})`);
          const blob = await resp.blob();
          const fname = entry.name.split("/").pop() || "entry";
          triggerBlobDownload(blob, fname);
        } catch (err) {
          toast(err.message, "error");
        }
      });
    });

    body.querySelectorAll(".arch-view").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const entry = data.entries[Number(btn.dataset.idx)];
        const pane = body.querySelector("#archive-member-pane");
        // Only the most recently opened entry may render; an earlier one that loads
        // late is dropped so the pane never shows content under the wrong name.
        const viewId = ++p.memberViewId;
        revokeMemberBlobUrl(p);
        pane.classList.remove("hidden");
        pane.innerHTML = `<div class="archive-member-bar"><span class="mono">${escapeHtml(entry.name)}</span><button id="close-arch-pane" class="icon-btn-tiny" aria-label="Close entry preview">${UI_ICONS.close}</button></div><div class="archive-member-body muted">Loading entry…</div>`;
        pane.querySelector("#close-arch-pane").addEventListener("click", () => {
          p.memberViewId++;
          revokeMemberBlobUrl(p);
          pane.classList.add("hidden");
        });
        try {
          const resp = await apiFetch(memberUrl(entry.name, false), { signal: p.abortController.signal });
          if (!resp.ok) throw new Error(`Could not read entry (${resp.status})`);
          const mime = resp.headers.get("content-type") || "";
          const out = pane.querySelector(".archive-member-body");
          if (mime.startsWith("image/")) {
            const blob = await resp.blob();
            if (p.memberViewId !== viewId) return;
            const url = URL.createObjectURL(blob);
            p.memberBlobUrl = url;
            out.innerHTML = "";
            const img = document.createElement("img");
            img.src = url;
            img.style.maxHeight = "260px";
            img.style.maxWidth = "100%";
            out.appendChild(img);
          } else {
            const buf = await resp.arrayBuffer();
            if (p.memberViewId !== viewId) return;
            const slice = new Uint8Array(buf.slice(0, 65536));
            const hasNull = slice.includes(0);
            if (hasNull) {
              out.innerHTML = `<div class="muted">Binary entry (${formatBytes(buf.byteLength)}). Use the download button to save it.</div>`;
            } else {
              const txt = new TextDecoder("utf-8", { fatal: false }).decode(slice);
              out.innerHTML = `<pre style="margin:0;white-space:pre-wrap;font-family:var(--font-mono);font-size:12px">${escapeHtml(txt)}</pre>`;
            }
          }
        } catch (err) {
          if (err.name === "AbortError" || p.memberViewId !== viewId) return;
          pane.querySelector(".archive-member-body").textContent = err.message;
        }
      });
    });
  }

  async function renderHexPreview(body, toolbar) {
    const p = state.preview;
    const item = p.item;
    const pageSize = 4096;
    const params = new URLSearchParams({
      offset: String(p.hexOffset),
      length: String(pageSize),
    });
    if (item._isSubEntry && item.rel_path) params.set("subpath", item.rel_path);
    const renderId = p.renderId;
    const data = await apiJson(
      `${API_BASE}/resources/${item._repo}/${item.resource_id}/preview/hex?${params.toString()}`,
      { signal: p.abortController.signal }
    );
    assertPreviewCurrent(p, renderId);

    const binaryStr = atob(data.data_b64 || "");
    const bytes = new Uint8Array(binaryStr.length);
    for (let i = 0; i < binaryStr.length; i++) bytes[i] = binaryStr.charCodeAt(i);

    const startHex = data.offset.toString(16).padStart(8, "0").toUpperCase();
    const endHex = Math.max(data.offset, data.offset + bytes.length - 1)
      .toString(16)
      .padStart(8, "0")
      .toUpperCase();

    toolbar.classList.remove("hidden");
    toolbar.innerHTML = `
      <div class="preview-toolbar-group">
        <span class="mono muted">0x${startHex} – 0x${endHex} of ${formatBytes(data.total_size)}</span>
      </div>
      <div class="preview-toolbar-group">
        <button id="hex-prev" class="btn btn-sm btn-secondary" ${data.offset <= 0 ? "disabled" : ""}>Prev 4 KB</button>
        <button id="hex-next" class="btn btn-sm btn-secondary" ${data.offset + bytes.length >= data.total_size ? "disabled" : ""}>Next 4 KB</button>
      </div>
    `;

    toolbar.querySelector("#hex-prev").addEventListener("click", () => {
      p.hexOffset = Math.max(0, p.hexOffset - pageSize);
      renderPreviewMode();
    });
    toolbar.querySelector("#hex-next").addEventListener("click", () => {
      p.hexOffset = Math.min(Math.max(0, data.total_size - 1), p.hexOffset + pageSize);
      renderPreviewMode();
    });

    if (bytes.length === 0) {
      body.innerHTML = `<div class="empty-state"><p class="muted">Empty file (0 bytes)</p></div>`;
      return;
    }

    const rowsHtml = [];
    for (let i = 0; i < bytes.length; i += 16) {
      const off = (data.offset + i).toString(16).padStart(8, "0");
      let hexCols = "";
      let asciiCols = "";
      for (let j = 0; j < 16; j++) {
        if (i + j < bytes.length) {
          const b = bytes[i + j];
          hexCols += b.toString(16).padStart(2, "0") + (j === 7 ? "  " : " ");
          asciiCols += b >= 32 && b <= 126 ? escapeHtml(String.fromCharCode(b)) : ".";
        } else {
          hexCols += j === 7 ? "    " : "   ";
        }
      }
      rowsHtml.push(
        `<div class="hex-row"><span class="hex-off">${off}</span><span>${hexCols}</span><span class="hex-ascii">${asciiCols}</span></div>`
      );
    }
    body.innerHTML = `<div class="hex-viewer">${rowsHtml.join("")}</div>`;
  }

  async function renderStringsPreview(body, toolbar) {
    const p = state.preview;
    const renderId = p.renderId;
    const item = p.item;
    const params = new URLSearchParams({
      offset: "0",
      length: "1",
      include_strings: "true",
    });
    if (item._isSubEntry && item.rel_path) params.set("subpath", item.rel_path);
    const data = await apiJson(
      `${API_BASE}/resources/${item._repo}/${item.resource_id}/preview/hex?${params.toString()}`,
      { signal: p.abortController.signal }
    );
    assertPreviewCurrent(p, renderId);
    const strings = data.strings || [];

    toolbar.classList.remove("hidden");
    toolbar.innerHTML = `
      <div class="preview-toolbar-group">
        <span class="muted">Extracted ${strings.length} printable ASCII string${strings.length === 1 ? "" : "s"} (from first 128 KB)</span>
      </div>
      <div class="preview-toolbar-group">
        <input id="str-filter" type="search" placeholder="Filter strings…">
      </div>
    `;

    const draw = (q = "") => {
      const ql = q.trim().toLowerCase();
      const list = ql ? strings.filter((s) => s.toLowerCase().includes(ql)) : strings;
      if (!list.length) {
        body.innerHTML = `<div class="empty-state"><p class="muted">No printable strings found.</p></div>`;
        return;
      }
      body.innerHTML = `<div class="strings-list">${list.map((s) => `<div class="strings-item">${escapeHtml(s)}</div>`).join("")}</div>`;
    };
    draw();
    toolbar.querySelector("#str-filter").addEventListener("input", (e) => draw(e.target.value));
  }

  // ---------------------------------------------------------------------------
  // Event Wiring
  // ---------------------------------------------------------------------------

  function initEvents() {
    // Login form
    $("login-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const errEl = $("login-error");
      const btn = $("login-submit");
      errEl.classList.add("hidden");
      btn.disabled = true;
      btn.textContent = "Signing in…";

      try {
        const body = new URLSearchParams({
          username: $("login-username").value.trim(),
          password: $("login-password").value,
        });
        const resp = await fetch(`${CORE_API}/login`, {
          method: "POST",
          headers: { "Content-Type": "application/x-www-form-urlencoded" },
          body,
        });
        if (!resp.ok) {
          throw new Error(
            resp.status === 401
              ? "Invalid username or password."
              : resp.status === 429
                ? "Too many login attempts. Please wait a minute."
                : `Login failed (${resp.status}).`
          );
        }
        const data = await resp.json();
        saveToken(data.access_token, $("login-remember").checked);
        $("login-password").value = "";
        await bootstrapSession();
      } catch (err) {
        errEl.textContent = err.message;
        errEl.classList.remove("hidden");
      } finally {
        btn.disabled = false;
        btn.textContent = "Sign In";
      }
    });

    // Logout
    $("logout-btn").addEventListener("click", async () => {
      try {
        await apiFetch(`${CORE_API}/logout`, { method: "POST" });
      } catch {
        // ignore network errors on logout
      }
      handleUnauthorized();
      toast("Signed out", "info");
    });

    // Theme toggle
    $("theme-toggle-btn").addEventListener("click", () => {
      const current = document.documentElement.getAttribute("data-theme") || "dark";
      applyTheme(current === "dark" ? "light" : "dark");
    });

    // WebSocket reconnect button
    $("ws-status-btn").addEventListener("click", () => {
      if (state.ws && state.ws.readyState === WebSocket.OPEN) {
        toast("Live event stream is connected", "success");
      } else {
        connectWebSocket({ reconnecting: true });
      }
    });

    // Search
    $("search-input").addEventListener("input", (e) => {
      state.search = e.target.value;
      $("search-clear").classList.toggle("hidden", !state.search);
      renderFiles();
    });
    $("search-clear").addEventListener("click", () => {
      state.search = "";
      $("search-input").value = "";
      $("search-clear").classList.add("hidden");
      renderFiles();
    });

    // Sort & View & Refresh & Inspector
    $("sort-field").addEventListener("change", (e) => {
      state.sortField = e.target.value;
      renderFiles();
    });
    $("sort-dir-btn").addEventListener("click", () => {
      state.sortAsc = !state.sortAsc;
      renderToolbar();
      renderFiles();
    });
    $("view-list-btn").addEventListener("click", () => {
      state.viewMode = "list";
      localStorage.setItem("consortium_repo_view", "list");
      renderToolbar();
      renderFiles();
    });
    $("view-grid-btn").addEventListener("click", () => {
      state.viewMode = "grid";
      localStorage.setItem("consortium_repo_view", "grid");
      renderToolbar();
      renderFiles();
    });
    $("refresh-btn").addEventListener("click", async () => {
      if (state.dirContext) {
        await openDirectoryResource(
          state.dirContext.repo,
          state.dirContext.resource,
          state.dirContext.subpath
        );
      } else {
        await loadAllRepositories();
      }
      toast("Refreshed", "info");
    });
    $("sidebar-toggle-btn").addEventListener("click", () => {
      state.sidebarOpen = !state.sidebarOpen;
      localStorage.setItem(SIDEBAR_DEFAULTS.sidebar.openKey, String(state.sidebarOpen));
      applyPaneLayout();
    });
    $("inspector-toggle-btn").addEventListener("click", () => {
      state.inspectorOpen = !state.inspectorOpen;
      localStorage.setItem(SIDEBAR_DEFAULTS.inspector.openKey, String(state.inspectorOpen));
      applyPaneLayout();
    });
    initPaneResizer("sidebar");
    initPaneResizer("inspector");

    // Directory Up button
    $("dir-up-btn").addEventListener("click", navigateUpDirectory);

    // Bulk actions
    $("bulk-download-btn").addEventListener("click", () => batchDownloadSelected());
    $("bulk-delete-btn").addEventListener("click", () => confirmDeleteItems(getSelectedItems()));
    $("bulk-clear-btn").addEventListener("click", () => {
      state.selectedKeys.clear();
      renderToolbar();
      renderFiles();
      renderInspector();
    });

    // Upload modal controls
    $("upload-open-btn").addEventListener("click", openUploadModal);
    $("upload-close-btn").addEventListener("click", closeUploadModal);
    $("upload-clear-btn").addEventListener("click", () => {
      state.uploadQueue = [];
      renderUploadQueue();
    });
    $("pick-files-btn").addEventListener("click", () => $("file-input").click());
    $("pick-folder-btn").addEventListener("click", () => $("folder-input").click());
    $("file-input").addEventListener("change", (e) => {
      addFilesToQueue(e.target.files, false);
      e.target.value = "";
    });
    $("folder-input").addEventListener("change", (e) => {
      addFilesToQueue(e.target.files, true);
      e.target.value = "";
    });
    $("instant-drop-checkbox").addEventListener("change", (e) => {
      state.instantDrop = e.target.checked;
      localStorage.setItem("consortium_repo_instant_drop", String(state.instantDrop));
    });
    $("upload-start-btn").addEventListener("click", async () => {
      const toUpload = [...state.uploadQueue];
      state.uploadQueue = [];
      closeUploadModal();
      await runUploadItems(toUpload);
    });

    const modalDz = $("upload-modal-dropzone");
    modalDz.addEventListener("dragover", (e) => {
      e.preventDefault();
      modalDz.classList.add("drag-over");
    });
    modalDz.addEventListener("dragleave", () => modalDz.classList.remove("drag-over"));
    modalDz.addEventListener("drop", async (e) => {
      e.preventDefault();
      e.stopPropagation();
      modalDz.classList.remove("drag-over");
      const items = await extractDroppedPayloads(e.dataTransfer);
      state.uploadQueue.push(...items);
      renderUploadQueue();
    });

    // Preview modal controls
    $("preview-close-btn").addEventListener("click", closePreview);
    $("preview-prev-btn").addEventListener("click", () => stepPreview(-1));
    $("preview-next-btn").addEventListener("click", () => stepPreview(1));
    $("preview-download-btn").addEventListener("click", () => {
      if (state.preview) downloadSingleItem(state.preview.item);
    });
    $("preview-modal").addEventListener("click", (e) => {
      if (e.target === $("preview-modal")) closePreview();
    });

    // Confirm modal controls
    $("confirm-close-btn").addEventListener("click", closeConfirmModal);
    $("confirm-cancel-btn").addEventListener("click", closeConfirmModal);
    $("confirm-ok-btn").addEventListener("click", async () => {
      const cb = state.confirmCallback;
      closeConfirmModal();
      if (cb) await cb();
    });

    // Internal Drag Dock drop handlers
    const bindDockZone = (el, handler) => {
      el.addEventListener("dragover", (e) => {
        if (!state.activeDragItems) return;
        e.preventDefault();
        e.dataTransfer.dropEffect = "copy";
        el.classList.add("drag-over");
      });
      el.addEventListener("dragleave", () => el.classList.remove("drag-over"));
      el.addEventListener("drop", async (e) => {
        e.preventDefault();
        e.stopPropagation();
        el.classList.remove("drag-over");
        const dragged = state.activeDragItems;
        showDragDock(false);
        if (dragged && dragged.length) {
          await handler(dragged);
        }
      });
    };

    bindDockZone($("dock-download-zone"), (items) => batchDownloadSelected(items));
    bindDockZone($("dock-preview-zone"), (items) => {
      if (items[0]) activateItem(items[0]);
    });

    // Global External File/Folder Drag & Drop Upload
    const isExternalFileDrag = (e) =>
      !state.activeDragItems &&
      e.dataTransfer &&
      Array.from(e.dataTransfer.types || []).includes("Files");

    window.addEventListener("dragenter", (e) => {
      if (!state.session || !isExternalFileDrag(e)) return;
      e.preventDefault();
      state.externalDragDepth++;
      const allowed = canRepo("assets", "upload");
      $("drop-overlay-title").textContent = allowed
        ? "Drop files or folders to upload"
        : "Upload permission required";
      $("drop-overlay-subtitle").textContent = allowed
        ? "Files and folders will be uploaded into the Assets repository"
        : "Your role does not have UPLOAD_ASSET permission";
      $("global-drop-overlay").classList.remove("hidden");
    });

    window.addEventListener("dragover", (e) => {
      if (!state.session || !isExternalFileDrag(e)) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = canRepo("assets", "upload") ? "copy" : "none";
    });

    window.addEventListener("dragleave", (e) => {
      if (!state.session || !isExternalFileDrag(e)) return;
      state.externalDragDepth = Math.max(0, state.externalDragDepth - 1);
      if (state.externalDragDepth === 0) {
        $("global-drop-overlay").classList.add("hidden");
      }
    });

    window.addEventListener("drop", async (e) => {
      if (!state.session || !isExternalFileDrag(e)) return;
      e.preventDefault();
      state.externalDragDepth = 0;
      $("global-drop-overlay").classList.add("hidden");

      if (!canRepo("assets", "upload")) {
        toast("You do not have permission to upload assets.", "error");
        return;
      }

      const items = await extractDroppedPayloads(e.dataTransfer);
      if (!items.length) return;

      const hasArchive = items.some((it) => it.kind === "file" && it.isArchive);
      if (state.instantDrop && !hasArchive && $("upload-modal").classList.contains("hidden")) {
        await runUploadItems(items);
      } else {
        state.uploadQueue.push(...items);
        openUploadModal();
      }
    });

    // Keyboard shortcuts
    window.addEventListener("keydown", (e) => {
      if (!state.session) return;
      const inInput = ["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName);

      if (e.key === "Escape") {
        if (state.preview) {
          closePreview();
        } else if (!$("upload-modal").classList.contains("hidden")) {
          closeUploadModal();
        } else if (!$("confirm-modal").classList.contains("hidden")) {
          closeConfirmModal();
        } else if (document.activeElement === $("search-input")) {
          $("search-input").blur();
        } else {
          state.selectedKeys.clear();
          renderToolbar();
          renderFiles();
          renderInspector();
        }
        return;
      }

      if (state.preview) {
        if (e.key === "ArrowLeft") {
          e.preventDefault();
          stepPreview(-1);
        } else if (e.key === "ArrowRight") {
          e.preventDefault();
          stepPreview(1);
        } else if (e.key === " " && !inInput) {
          e.preventDefault();
          closePreview();
        }
        return;
      }

      if (inInput) return;

      if (e.key === "/") {
        e.preventDefault();
        $("search-input").focus();
      } else if (e.key === "Backspace" && state.dirContext) {
        e.preventDefault();
        navigateUpDirectory();
      } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        const visible = getVisibleItems();
        if (!visible.length) return;
        e.preventDefault();
        const curIdx = visible.findIndex((it) => itemKey(it) === state.lastSelectedKey);
        const nextIdx =
          e.key === "ArrowDown"
            ? Math.min(visible.length - 1, curIdx + 1)
            : Math.max(0, curIdx <= 0 ? 0 : curIdx - 1);
        const nextItem = visible[nextIdx];
        state.selectedKeys.clear();
        state.selectedKeys.add(itemKey(nextItem));
        state.lastSelectedKey = itemKey(nextItem);
        renderToolbar();
        renderFiles();
        renderInspector();
      } else if (e.key === "Enter" || e.key === " ") {
        const selected = getSelectedItems();
        if (selected.length === 1) {
          e.preventDefault();
          activateItem(selected[0]);
        }
      }
    });
  }

  function navigateUpDirectory() {
    if (!state.dirContext) return;
    if (!state.dirContext.subpath) {
      state.dirContext = null;
      state.selectedKeys.clear();
      renderAll();
      return;
    }
    const parts = state.dirContext.subpath.split("/");
    parts.pop();
    openDirectoryResource(state.dirContext.repo, state.dirContext.resource, parts.join("/"));
  }

  // ---------------------------------------------------------------------------
  // Boot
  // ---------------------------------------------------------------------------

  function init() {
    applyTheme(localStorage.getItem("consortium_repo_theme") || "dark");
    initEvents();

    const stored = getStoredToken();
    if (stored) {
      state.token = stored;
      bootstrapSession();
    } else {
      $("login-view").classList.remove("hidden");
      $("login-username").focus();
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
