export type NavTab =
  | "live"
  | "history"
  | "search"
  | "hot_lineups"
  | "notes"
  | "aliases"
  | "sync"
  | "logs";

export interface Shikigami {
  id: string;
  name: string;
  rarity: string;
  role: string;
  color_hex: string;
  aliases: string[];
  pinyin_initials?: string;
  in_pool: boolean;
  has_icon_template: boolean;
  avatar_url?: string | null;
  release_order?: number;
  popularity_count?: number;
}

export interface SlotState {
  shikigami_id: string | null;
  name: string;
  rarity: string;
  color_hex: string;
  confidence: number;
  low_confidence: boolean;
  manual_override: boolean;
}

export interface RecognitionState {
  active: boolean;
  source_mode: "browser_share" | "adb_screencap";
  phase: "idle" | "ban" | "draft" | "battle" | "settlement";
  scene_label?: string;
  frames_processed: number;
  completed_matches: number;
  interval_ms: number;
  gpu_acceleration: boolean;
  last_frame_ms: number;
  last_frame_at: string | null;
  template_count: number;
  skin_template_count?: number;
  status_hint: string;
  preview_jpeg?: string;
  mumu_disconnected?: boolean;
  disconnect_reason?: string;
  last_auto_saved_match?: {
    match_id: string;
    result: "ally_win" | "enemy_win" | "unknown";
    saved_at: string;
  } | null;
  ally_slots: SlotState[];
  enemy_slots: SlotState[];
  ally_ban: SlotState;
  enemy_ban: SlotState;
  draft_history: Array<{
    step: number;
    side: string;
    action: string;
    shikigami_id: string;
    confidence: number;
    source: string;
  }>;
}

export interface LikelySoul {
  name: string;
  rate: number;
  count: number;
  total_samples: number;
  source: "scraped" | "meta_prior";
}

export interface AllyRecommendation {
  shikigami_id: string;
  name: string;
  rarity: string;
  role: string;
  color_hex: string;
  score: number;
  predicted_winrate: number;
  winrate_delta: number;
  sample_count: number;
  synergy_count: number;
  low_sample: boolean;
  reason: string;
  likely_souls?: LikelySoul[];
}

export interface EnemyPrediction {
  shikigami_id: string;
  name: string;
  rarity: string;
  role: string;
  color_hex: string;
  probability: number;
  threat_delta: number;
  sample_count: number;
  transition_count: number;
  low_sample: boolean;
  reason: string;
  likely_souls?: LikelySoul[];
}

export interface RecommendationResponse {
  winrate: {
    point: number;
    low: number;
    high: number;
    low_sample_warning: boolean;
  };
  ally_next_picks: AllyRecommendation[];
  enemy_next_picks: EnemyPrediction[];
  ally_board_souls?: Record<string, LikelySoul[]>;
  enemy_board_souls?: Record<string, LikelySoul[]>;
  meta: {
    sample_count_val: number;
    sample_count_seq: number;
    total_matches_db: number;
    data_updated_at: string | null;
    model_version_id: string;
    model_type: string;
    trained_at: string | null;
    tier_label: string;
  };
}

export interface ExplainResponse {
  recommendation: RecommendationResponse;
  llm: {
    ok: boolean;
    model: string;
    explanation: string;
    error?: string;
    citations?: {
      model_version_id?: string;
      model_type?: string;
      n_val?: number;
      n_seq?: number;
      data_updated_at?: string | null;
    };
  };
}

export interface MatchShikigamiRef {
  id: string;
  name: string;
  rarity: string;
  color_hex: string;
  has_icon_template?: boolean;
  soul?: string;
}

export interface MatchItem {
  id: string;
  source: string;
  started_at: string;
  season: string;
  server: string;
  mode: string;
  rank: string;
  result: string;
  duration: number;
  ban_env: string;
  notes: string;
  ally_label: string;
  enemy_label: string;
  ally_onmyoji: string;
  enemy_onmyoji: string;
  ally_onmyoji_ref?: MatchShikigamiRef | null;
  enemy_onmyoji_ref?: MatchShikigamiRef | null;
  ally_lineup: MatchShikigamiRef[];
  enemy_lineup: MatchShikigamiRef[];
  ally_bans?: MatchShikigamiRef[];
  enemy_bans?: MatchShikigamiRef[];
  has_sequence: boolean;
}

export interface HotLineupItem {
  id: string;
  rank: number;
  sort_mode: string;
  winrate: number;
  pickrate: number;
  onmyoji_id: string;
  onmyoji_ref?: MatchShikigamiRef | null;
  lineup: MatchShikigamiRef[];
}

export interface HotLineupSyncStatus {
  running: boolean;
  progress_message: string;
  last_count: number;
  last_error: string;
}

export interface HotLineupsResponse {
  sort_mode: string;
  total: number;
  updated_at: string | null;
  items: HotLineupItem[];
  sync?: HotLineupSyncStatus;
}

export interface MatchSearchResponse {
  total: number;
  ally_wins: number;
  enemy_wins: number;
  winrate: number;
  items: MatchItem[];
}

export interface DraftMapNode {
  shikigami_id: string;
  name: string;
  color_hex: string;
  step: number;
  count: number;
  wins: number;
  winrate: number;
  smoothed_winrate: number;
  children: DraftMapNode[];
}

export interface DraftMapResponse {
  total_samples: number;
  ban_filter: string;
  roots: DraftMapNode[];
}

export interface AdbStatus {
  adb_available: boolean;
  adb_path: string;
  port: number;
  open_ports: number[];
  connected: boolean;
  dashen_installed: boolean;
  foreground_package: string;
  foreground_activity: string;
  dashen_login_status: "logged_in" | "not_logged_in" | "unknown";
  message: string;
}

export interface SyncRunItem {
  id: string;
  started_at: string;
  finished_at: string | null;
  status: string;
  mode: string;
  actions: number;
  new_matches: number;
  error_summary: string;
  cursor_json: string;
}

export interface SyncStatus {
  running: boolean;
  current_run_id: string | null;
  progress_message: string;
  live_recognition_active: boolean;
  circuit_breaker: string | null;
  risk_acknowledged: boolean;
  paused: boolean;
  today_actions: number;
  daily_limit: number;
  delay_min: number;
  delay_max: number;
  top_n: number;
  server_name: string;
  schedule_time: string;
  preview_count: number;
  real_dashen_matches_7d?: number;
  real_dashen_matches_total?: number;
  last_auto_train?: {
    ok: boolean;
    version_id?: string;
    promoted?: boolean;
    reason?: string;
  } | null;
  last_run: SyncRunItem | null;
}

export interface AvatarSyncStatus {
  running: boolean;
  mode?: "full" | "incremental";
  progress: string;
  last_saved_count: number;
  last_skipped_count?: number;
  catalog_total?: number;
  total_avatars_saved: number;
  last_error: string;
}

export interface ModelVersionItem {
  id: string;
  trained_at: string;
  window: string;
  model_type: string;
  n_val: number;
  n_seq: number;
  status: "champion" | "challenger" | "retired";
  metrics: any;
}

export interface ModelsListResponse {
  n_val_current: number;
  tier: { tier: string; label: string; candidates: string[] };
  champion: ModelVersionItem | null;
  versions: ModelVersionItem[];
}

export interface VideoReportItem {
  id: string;
  title: string;
  url: string;
  platform: string;
  author: string;
  season: string;
  rank_tier: string;
  tags: string[];
  shikigami: Array<{ id: string; name: string; color_hex: string }>;
  notes: string;
  created_at: string;
}

export interface OllamaStatus {
  online: boolean;
  base_url: string;
  installed_models: string[];
  primary_ready: boolean;
  fast_ready: boolean;
  embed_ready: boolean;
  primary_model: string;
  fast_model: string;
  embed_model: string;
  error?: string;
}

export interface AppSettings {
  adb_port: number;
  adb_capture_mode: boolean;
  sync_risk_acknowledged: boolean;
  sync_paused: boolean;
  sync_server_name: string;
  sync_top_n: number;
  sync_daily_limit: number;
  sync_delay_min: number;
  sync_delay_max: number;
  sync_schedule_time: string;
  recognition_interval_ms: number;
  gpu_acceleration: boolean;
  practice_mode: boolean;
  ollama_base_url: string;
  ollama_primary_model: string;
  ollama_fast_model: string;
  ollama_embed_model: string;
  ollama_auto_explain: boolean;
  current_season: string;
  update_github_repo?: string;
  update_manifest_url?: string;
  update_mirror_prefix?: string;
  roi_preset?: any;
}

export interface LocalUpdateStatus {
  applied_version: string | null;
  applied_at: string | null;
  github_repo: string;
  manifest_url: string;
  mirror_prefix: string;
  local_dashen_matches: number;
  local_hot_lineups: number;
  local_model_version: string | null;
  local_model_type: string | null;
}

export interface RemoteUpdateCheck {
  ok: boolean;
  has_update: boolean;
  error?: string;
  used_url?: string;
  remote?: {
    version: string;
    released_at: string;
    release_notes: string;
    bundle_filename: string;
    bundle_url: string;
    sha256: string;
    size_bytes: number;
    match_count: number;
    hot_lineup_count: number;
    model_version_id: string | null;
    model_type: string | null;
  };
  local: LocalUpdateStatus;
}

export interface BundleApplyResponse {
  ok: boolean;
  version: string;
  added_shikigami: number;
  updated_icons: number;
  added_matches: number;
  hot_lineups_saved: number;
  installed_model_id: string | null;
  installed_model_type: string | null;
  downloaded_from?: string;
}

export interface BundleExportResponse {
  ok: boolean;
  version: string;
  bundle_path: string;
  manifest_path: string;
  size_bytes: number;
  size_mb: number;
  sha256: string;
  match_count: number;
  hot_lineup_count: number;
  icons_count: number;
  model_version_id: string | null;
  model_type: string | null;
  gh_command: string;
}

export interface DraftNotebookItem {
  id: string;
  name: string;
  note_count: number;
  created_at?: string | null;
  updated_at?: string | null;
  deleted_at?: string | null;
  days_left?: number;
}

export interface DraftNoteItem {
  id: string;
  notebook_id: string;
  notebook_name: string;
  title: string;
  category: string;
  tags: string[];
  ally_lineup_ids: string[];
  enemy_lineup_ids: string[];
  ally_lineup: MatchShikigamiRef[];
  enemy_lineup: MatchShikigamiRef[];
  ally_souls: string[];
  enemy_souls: string[];
  ally_onmyoji_id: string;
  enemy_onmyoji_id: string;
  ally_onmyoji_ref?: MatchShikigamiRef | null;
  enemy_onmyoji_ref?: MatchShikigamiRef | null;
  ally_ban_id: string;
  enemy_ban_id: string;
  ally_bans: MatchShikigamiRef[];
  enemy_bans: MatchShikigamiRef[];
  result: "ally_win" | "enemy_win" | "unknown";
  source_type: "manual" | "history" | "battle_search";
  source_match_id: string;
  notes: string;
  created_at: string | null;
  updated_at: string | null;
  deleted_at?: string | null;
  days_left?: number;
}

export interface DraftNotesResponse {
  total: number;
  notebook_id: string;
  notebooks: DraftNotebookItem[];
  categories: string[];
  trash_count: number;
  items: DraftNoteItem[];
}

export interface DraftTrashResponse {
  retention_days: number;
  deleted_notebooks: DraftNotebookItem[];
  deleted_notes: DraftNoteItem[];
}
