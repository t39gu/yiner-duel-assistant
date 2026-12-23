import type {
  AdbStatus,
  AppSettings,
  AvatarSyncStatus,
  BundleApplyResponse,
  BundleExportResponse,
  DraftMapResponse,
  DraftNotebookItem,
  DraftNoteItem,
  DraftNotesResponse,
  DraftTrashResponse,
  ExplainResponse,
  HotLineupsResponse,
  HotLineupSyncStatus,
  LocalUpdateStatus,
  MatchSearchResponse,
  ModelsListResponse,
  OllamaStatus,
  RecognitionState,
  RecommendationResponse,
  RemoteUpdateCheck,
  Shikigami,
  SyncRunItem,
  SyncStatus,
  VideoReportItem,
} from "../types";

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const adminToken = (() => {
    try {
      return localStorage.getItem("yys_admin_token") || "";
    } catch {
      return "";
    }
  })();
  const res = await fetch(path, {
    headers: {
      "Content-Type": "application/json",
      ...(adminToken ? { "X-Admin-Token": adminToken } : {}),
      ...(init?.headers || {}),
    },
    ...init,
  });
  if (!res.ok) {
    let msg = `请求失败 (${res.status})`;
    try {
      const err = await res.json();
      msg = err.detail || err.message || msg;
    } catch {
      /* ignore */
    }
    throw new Error(msg);
  }
  return res.json();
}

export const api = {
  // Shikigami & aliases
  listShikigami: (q?: string, rarity?: string) => {
    const sp = new URLSearchParams();
    if (q) sp.set("q", q);
    if (rarity && rarity !== "全部") sp.set("rarity", rarity);
    const qs = sp.toString();
    return req<Shikigami[]>(`/api/shikigami${qs ? `?${qs}` : ""}`);
  },
  updateShikigami: (id: string, body: Partial<Shikigami>) =>
    req<Shikigami>(`/api/shikigami/${id}`, {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  createShikigami: (body: {
    id: string;
    name: string;
    rarity: string;
    role: string;
    color_hex: string;
    aliases: string[];
  }) =>
    req<Shikigami>("/api/shikigami", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  uploadShikigamiIcon: async (id: string, file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    const res = await fetch(`/api/shikigami/${id}/icon`, { method: "POST", body: fd });
    if (!res.ok) throw new Error("上传图标模板失败");
    return res.json();
  },

  // Live Recognition
  getRecognitionState: () => req<RecognitionState>("/api/recognition/state"),
  startRecognition: (source_mode: "browser_share" | "adb_screencap") =>
    req<RecognitionState>("/api/recognition/start", {
      method: "POST",
      body: JSON.stringify({ source_mode }),
    }),
  stopRecognition: () =>
    req<RecognitionState>("/api/recognition/stop", { method: "POST" }),
  resetRecognition: () =>
    req<RecognitionState>("/api/recognition/reset", { method: "POST" }),
  setSlot: (body: {
    side: "ally" | "enemy";
    kind: "pick" | "ban";
    index: number;
    shikigami_id: string | null;
    calibrate_from_frame?: boolean;
  }) =>
    req<{ ok: boolean; calibrated_template: boolean; template_count: number; state: RecognitionState }>(
      "/api/recognition/slot",
      { method: "POST", body: JSON.stringify(body) }
    ),
  listMumuInstances: () =>
    req<{
      instances: {
        index: number;
        name: string;
        port: number;
        foreground_package: string;
        app_label: string;
      }[];
    }>("/api/recognition/mumu-instances"),
  getMumuPreview: (port?: number) =>
    req<{
      ok: boolean;
      port: number;
      width: number;
      height: number;
      foreground_package: string;
      preview_jpeg: string;
    }>(`/api/recognition/mumu-preview${port ? `?port=${port}` : ""}`),
  adbSnapRecognize: (port?: number) =>
    req<RecognitionState>("/api/recognition/adb-snap", {
      method: "POST",
      body: JSON.stringify(port ? { port } : {}),
    }),
  saveLiveMatch: (body: { result: string; rank?: string; server?: string; notes?: string }) =>
    req<{ saved: boolean; match_id: string; state: RecognitionState }>(
      "/api/recognition/save-match",
      { method: "POST", body: JSON.stringify(body) }
    ),

  // Recommendation & Ollama
  recommend: (body: {
    ally_picks: string[];
    enemy_picks: string[];
    ally_ban?: string | null;
    enemy_ban?: string | null;
    respect_pool?: boolean;
    top_k?: number;
  }) =>
    req<RecommendationResponse>("/api/recommend", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  explain: (body: {
    ally_picks: string[];
    enemy_picks: string[];
    ally_ban?: string | null;
    enemy_ban?: string | null;
    respect_pool?: boolean;
    top_k?: number;
    use_fast_model?: boolean;
    custom_question?: string;
  }) =>
    req<ExplainResponse>("/api/explain", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  getOllamaStatus: () => req<OllamaStatus>("/api/ollama/status"),

  // Matches, Draft Map, Battle Search
  searchMatches: (params: Record<string, string | number | undefined>) => {
    const sp = new URLSearchParams();
    Object.entries(params).forEach(([k, v]) => {
      if (v !== undefined && v !== "" && v !== "全部") sp.set(k, String(v));
    });
    return req<MatchSearchResponse>(`/api/matches?${sp.toString()}`);
  },
  deleteMatch: (id: string) => req(`/api/matches/${id}`, { method: "DELETE" }),
  batchDeleteMatches: (match_ids: string[]) =>
    req<{ deleted: number; deleted_ids: string[] }>("/api/matches/batch-delete", {
      method: "POST",
      body: JSON.stringify({ match_ids }),
    }),
  clearDemoMatches: () => req<{ deleted: number }>("/api/matches/demo/clear", { method: "DELETE" }),
  getDraftMap: (params: { ban_filter?: string; first_pick_id?: string; max_depth?: number; min_count?: number }) => {
    const sp = new URLSearchParams();
    if (params.ban_filter && params.ban_filter !== "全部") sp.set("ban_filter", params.ban_filter);
    if (params.first_pick_id) sp.set("first_pick_id", params.first_pick_id);
    if (params.max_depth) sp.set("max_depth", String(params.max_depth));
    if (params.min_count) sp.set("min_count", String(params.min_count));
    return req<DraftMapResponse>(`/api/draft-map?${sp.toString()}`);
  },
  getShikigamiStats: () => req<any[]>("/api/stats/shikigami"),

  // Hot Duel Lineups (网易大神热门斗技阵容 Top-10)
  listHotLineups: (limit = 10) => req<HotLineupsResponse>(`/api/hot-lineups?limit=${limit}`),
  syncHotLineups: (body?: { port?: number; top_k?: number }) =>
    req<{ started: boolean; reason?: string }>("/api/hot-lineups/sync", {
      method: "POST",
      body: JSON.stringify(body || { top_k: 10 }),
    }),
  getHotLineupsStatus: () => req<HotLineupSyncStatus>("/api/hot-lineups/status"),

  // Personal Draft Mind-Map Notebooks, Notes & 7-Day Trash (`导图笔记`)
  listDraftNotebooks: () =>
    req<{ notebooks: DraftNotebookItem[]; trash_count: number }>("/api/draft-notebooks"),
  createDraftNotebook: (name: string) =>
    req<DraftNotebookItem>("/api/draft-notebooks", {
      method: "POST",
      body: JSON.stringify({ name }),
    }),
  renameDraftNotebook: (id: string, name: string) =>
    req<{ id: string; name: string }>(`/api/draft-notebooks/${id}`, {
      method: "PUT",
      body: JSON.stringify({ name }),
    }),
  deleteDraftNotebook: (id: string) =>
    req<{ deleted_notebook_id: string; deleted_notes: number }>(`/api/draft-notebooks/${id}`, {
      method: "DELETE",
    }),
  listDraftNotes: (params?: { notebook_id?: string; q?: string; category?: string; shikigami_id?: string }) => {
    const sp = new URLSearchParams();
    if (params?.notebook_id) sp.set("notebook_id", params.notebook_id);
    if (params?.q) sp.set("q", params.q);
    if (params?.category && params.category !== "全部") sp.set("category", params.category);
    if (params?.shikigami_id) sp.set("shikigami_id", params.shikigami_id);
    const qs = sp.toString();
    return req<DraftNotesResponse>(`/api/draft-notes${qs ? `?${qs}` : ""}`);
  },
  createDraftNote: (body: {
    notebook_id?: string;
    title?: string;
    category?: string;
    tags?: string[];
    ally_lineup: string[];
    enemy_lineup: string[];
    ally_onmyoji_id?: string;
    enemy_onmyoji_id?: string;
    ally_ban_id?: string;
    enemy_ban_id?: string;
    ally_souls?: string[];
    enemy_souls?: string[];
    result?: string;
    source_type?: string;
    source_match_id?: string;
    notes?: string;
  }) =>
    req<DraftNoteItem>("/api/draft-notes", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  updateDraftNote: (
    id: string,
    body: {
      notebook_id?: string;
      title?: string;
      category?: string;
      tags?: string[];
      ally_lineup?: string[];
      enemy_lineup?: string[];
      ally_onmyoji_id?: string;
      enemy_onmyoji_id?: string;
      ally_ban_id?: string;
      enemy_ban_id?: string;
      ally_souls?: string[];
      enemy_souls?: string[];
      result?: string;
      notes?: string;
    }
  ) =>
    req<DraftNoteItem>(`/api/draft-notes/${id}`, {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  deleteDraftNote: (id: string) =>
    req<{ deleted: string; trashed: boolean }>(`/api/draft-notes/${id}`, { method: "DELETE" }),
  deleteDraftCategory: (notebook_id: string, category: string) =>
    req<{ deleted: number; notebook_id: string; category: string }>("/api/draft-notes/delete-category", {
      method: "POST",
      body: JSON.stringify({ notebook_id, category }),
    }),
  listDraftTrash: () => req<DraftTrashResponse>("/api/draft-notes/trash"),
  restoreTrashedNote: (id: string) =>
    req<DraftNoteItem>(`/api/draft-notes/trash/restore-note/${id}`, { method: "POST" }),
  restoreTrashedNotebook: (id: string) =>
    req<{ restored_notebook_id: string; restored_notes: number }>(
      `/api/draft-notes/trash/restore-notebook/${id}`,
      { method: "POST" }
    ),
  permanentlyDeleteTrashedNote: (id: string) =>
    req<{ permanently_deleted: string }>(`/api/draft-notes/trash/note/${id}`, { method: "DELETE" }),
  permanentlyDeleteTrashedNotebook: (id: string) =>
    req<{ permanently_deleted_notebook: string; deleted_notes: number }>(
      `/api/draft-notes/trash/notebook/${id}`,
      { method: "DELETE" }
    ),
  emptyDraftTrash: () =>
    req<{ deleted_notes: number; deleted_notebooks: number }>("/api/draft-notes/trash/empty", {
      method: "DELETE",
    }),

  // Sync & ADB & Import
  getAdbStatus: (port?: number) =>
    req<AdbStatus>(`/api/sync/adb/status${port ? `?port=${port}` : ""}`),
  connectAdb: (port: number) =>
    req<{ connected: boolean; connect_message: string; status: AdbStatus }>("/api/sync/adb/connect", {
      method: "POST",
      body: JSON.stringify({ port }),
    }),
  getSyncStatus: () => req<SyncStatus>("/api/sync/status"),
  ackSyncRisk: (acknowledged: boolean) =>
    req<SyncStatus>("/api/sync/risk-ack", {
      method: "POST",
      body: JSON.stringify({ acknowledged }),
    }),
  startSync: (body: {
    mode: "leaderboard" | "personal";
    port?: number;
    top_n?: number;
    max_pages?: number;
    days_window?: number;
    auto_train?: boolean;
  }) =>
    req<{ started: boolean; run_id?: string; top_n?: number; days_window?: number }>("/api/sync/start", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  getAvatarSyncStatus: () => req<AvatarSyncStatus>("/api/sync/avatars/status"),
  startAvatarSync: (body: { port?: number; mode?: "full" | "incremental"; max_pages?: number; overwrite?: boolean }) =>
    req<{ started: boolean; run_id?: string; mode?: string }>("/api/sync/avatars/start", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  stopAvatarSync: () => req<AvatarSyncStatus>("/api/sync/avatars/stop", { method: "POST" }),
  pauseSync: () => req<SyncStatus>("/api/sync/pause", { method: "POST" }),
  resumeSync: () => req<SyncStatus>("/api/sync/resume", { method: "POST" }),
  clearCircuitBreaker: () => req<SyncStatus>("/api/sync/clear-circuit-breaker", { method: "POST" }),
  listSyncRuns: () => req<SyncRunItem[]>("/api/sync/runs"),
  clearRawDumps: () => req<{ deleted_files: number }>("/api/sync/clear-dumps", { method: "POST" }),
  importText: (text: string, season?: string, server?: string) =>
    req<{ added: number; skipped: number; errors: string[] }>("/api/import/text", {
      method: "POST",
      body: JSON.stringify({ text, season: season || "2026-S4", server: server || "手动粘贴" }),
    }),
  importJson: (matches: any[]) =>
    req<{ added: number; skipped: number; errors: string[] }>("/api/import/json", {
      method: "POST",
      body: JSON.stringify({ matches }),
    }),
  generateDemoMatches: (count = 160) =>
    req<{ added: number; skipped: number }>("/api/import/demo", {
      method: "POST",
      body: JSON.stringify({ count }),
    }),

  // Models & Arena
  listModels: () => req<ModelsListResponse>("/api/models"),
  trainModels: (force_all_candidates = false) =>
    req<any>("/api/models/train", {
      method: "POST",
      body: JSON.stringify({ force_all_candidates }),
    }),
  rollbackModel: (versionId: string) =>
    req<{ ok: boolean; champion_id: string }>(`/api/models/${versionId}/rollback`, {
      method: "POST",
    }),

  // Videos
  listVideos: (q?: string, shikigami_id?: string) => {
    const sp = new URLSearchParams();
    if (q) sp.set("q", q);
    if (shikigami_id) sp.set("shikigami_id", shikigami_id);
    return req<VideoReportItem[]>(`/api/videos?${sp.toString()}`);
  },
  createVideo: (body: any) =>
    req<{ id: string; ok: boolean }>("/api/videos", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  deleteVideo: (id: string) => req(`/api/videos/${id}`, { method: "DELETE" }),

  // Settings & Health & Updates
  getHealth: () => req<{ status: string; version: string; client_mode?: boolean }>("/api/health"),
  getUpdateStatus: () => req<LocalUpdateStatus>("/api/updates/status"),
  checkUpdate: (manifest_url?: string) =>
    req<RemoteUpdateCheck>("/api/updates/check", {
      method: "POST",
      body: JSON.stringify(manifest_url ? { manifest_url } : {}),
    }),
  applyRemoteUpdate: (manifest_url?: string) =>
    req<BundleApplyResponse>("/api/updates/apply", {
      method: "POST",
      body: JSON.stringify(manifest_url ? { manifest_url } : {}),
    }),
  importBundleZip: async (file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    const res = await fetch("/api/updates/import-zip", { method: "POST", body: fd });
    if (!res.ok) {
      let detail = `HTTP ${res.status}`;
      try {
        const j = await res.json();
        detail = j.detail || JSON.stringify(j);
      } catch {
        detail = await res.text();
      }
      throw new Error(detail);
    }
    return res.json() as Promise<BundleApplyResponse>;
  },
  exportReleaseBundle: (body?: { github_repo?: string; include_icons?: boolean; release_notes?: string }) =>
    req<BundleExportResponse>("/api/updates/export", {
      method: "POST",
      body: JSON.stringify(body || {}),
    }),
  getSettings: () => req<AppSettings>("/api/settings"),
  updateSettings: (updates: Partial<AppSettings>) =>
    req<AppSettings>("/api/settings", {
      method: "PUT",
      body: JSON.stringify({ updates }),
    }),
  adminLogin: (username: string, password: string) =>
    req<{ ok: boolean; is_admin: boolean; token: string }>("/api/admin/login", {
      method: "POST",
      body: JSON.stringify({ username, password }),
    }),
  adminVerify: (token: string) =>
    req<{ ok: boolean; is_admin: boolean }>("/api/admin/verify", {
      method: "POST",
      body: JSON.stringify({ token }),
    }),
};

export function createRecognizeWebSocket(): WebSocket {
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  return new WebSocket(`${proto}//${window.location.host}/ws/recognize`);
}
