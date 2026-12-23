import React, { useCallback, useEffect, useState } from "react";
import {
  BookOpen,
  Eye,
  FileText,
  Flame,
  HelpCircle,
  History,
  Lock,
  Moon,
  NotebookPen,
  RefreshCw,
  Search,
  Settings,
  Sun,
  X,
} from "lucide-react";
import { api } from "./api/client";
import { HelpModal } from "./components/HelpModal";
import { SettingsDrawer } from "./components/SettingsDrawer";
import { AbbreviationsPage } from "./pages/AbbreviationsPage";
import { BattleSearchPage } from "./pages/BattleSearchPage";
import { DataSyncPage } from "./pages/DataSyncPage";
import { DraftNotesPage } from "./pages/DraftNotesPage";
import { HotLineupsPage } from "./pages/HotLineupsPage";
import { LiveRecognitionPage } from "./pages/LiveRecognitionPage";
import { LogsPage } from "./pages/LogsPage";
import { MatchHistoryPage } from "./pages/MatchHistoryPage";
import type { AppSettings, NavTab, Shikigami } from "./types";

const DEFAULT_SETTINGS: AppSettings = {
  adb_port: 16384,
  adb_capture_mode: false,
  sync_risk_acknowledged: false,
  sync_paused: false,
  sync_server_name: "全服",
  sync_top_n: 50,
  sync_daily_limit: 300,
  sync_delay_min: 3,
  sync_delay_max: 5,
  sync_schedule_time: "23:30",
  recognition_interval_ms: 500,
  gpu_acceleration: true,
  practice_mode: false,
  ollama_base_url: "http://127.0.0.1:11434",
  ollama_primary_model: "qwen3.6:35b-a3b",
  ollama_fast_model: "qwen3:8b",
  ollama_embed_model: "bge-m3",
  ollama_auto_explain: false,
  current_season: "2026-S4",
};

const NAV_ITEMS: Array<{ id: NavTab; label: string; icon: React.ReactNode; adminOnly?: boolean }> = [
  { id: "live", label: "实时识别", icon: <Eye size={14} /> },
  { id: "history", label: "对局历史", icon: <History size={14} /> },
  { id: "notes", label: "导图笔记", icon: <NotebookPen size={14} /> },
  { id: "search", label: "战报搜索", icon: <Search size={14} /> },
  { id: "hot_lineups", label: "热门阵容", icon: <Flame size={14} /> },
  { id: "aliases", label: "式神录", icon: <BookOpen size={14} /> },
  { id: "sync", label: "数据同步", icon: <RefreshCw size={14} />, adminOnly: true },
  { id: "logs", label: "日志", icon: <FileText size={14} />, adminOnly: true },
];

const VALID_TABS: NavTab[] = ["live", "history", "notes", "search", "hot_lineups", "aliases", "sync", "logs"];

function readInitialTab(): NavTab {
  try {
    const hashTab = window.location.hash.replace(/^#\/?/, "") as NavTab;
    if (VALID_TABS.includes(hashTab)) return hashTab;
    const saved = localStorage.getItem("yys_active_tab") as NavTab | null;
    if (saved && VALID_TABS.includes(saved)) return saved;
  } catch {
    /* ignore */
  }
  return "live";
}

export const App: React.FC = () => {
  const [tab, setTab] = useState<NavTab>(readInitialTab);
  const [shikigamiList, setShikigamiList] = useState<Shikigami[]>([]);
  const [settings, setSettings] = useState<AppSettings>(DEFAULT_SETTINGS);

  const [showSettings, setShowSettings] = useState(false);
  const [showHelp, setShowHelp] = useState(false);
  const [searchSourceFilter, setSearchSourceFilter] = useState("全部");
  const [isAdmin, setIsAdmin] = useState(false);
  const [clientMode, setClientMode] = useState(false);
  const [adminChecked, setAdminChecked] = useState(false);
  const [showAdminModal, setShowAdminModal] = useState(false);
  const [adminUser, setAdminUser] = useState("admin");
  const [adminPass, setAdminPass] = useState("");
  const [adminErr, setAdminErr] = useState<string | null>(null);
  const [adminBusy, setAdminBusy] = useState(false);
  const [theme, setTheme] = useState<"dark" | "light">(() => {
    try {
      return localStorage.getItem("yys_theme") === "light" ? "light" : "dark";
    } catch {
      return "dark";
    }
  });

  useEffect(() => {
    api
      .getHealth()
      .then((h) => {
        if (h.client_mode) setClientMode(true);
      })
      .catch(() => {});
    try {
      const savedTok = localStorage.getItem("yys_admin_token");
      if (savedTok) {
        api
          .adminVerify(savedTok)
          .then((r) => {
            if (r.is_admin) setIsAdmin(true);
            else localStorage.removeItem("yys_admin_token");
          })
          .catch(() => {})
          .finally(() => setAdminChecked(true));
      } else {
        setAdminChecked(true);
      }
    } catch {
      setAdminChecked(true);
    }
  }, []);

  // Persist active tab across refreshes (both localStorage and URL hash)
  useEffect(() => {
    try {
      localStorage.setItem("yys_active_tab", tab);
      const nextHash = tab === "live" ? "" : `#${tab}`;
      if (window.location.hash !== nextHash) {
        window.history.replaceState(null, "", `${window.location.pathname}${nextHash}`);
      }
    } catch {
      /* ignore */
    }
  }, [tab]);

  useEffect(() => {
    const onHashChange = () => {
      const hashTab = window.location.hash.replace(/^#\/?/, "") as NavTab;
      if (VALID_TABS.includes(hashTab)) setTab(hashTab);
      else if (!window.location.hash) setTab("live");
    };
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);

  useEffect(() => {
    if (adminChecked && !isAdmin && (tab === "sync" || tab === "logs")) {
      setTab("live");
    }
  }, [adminChecked, isAdmin, tab]);

  const handleAdminLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    setAdminBusy(true);
    setAdminErr(null);
    try {
      const res = await api.adminLogin(adminUser, adminPass);
      if (res.is_admin && res.token) {
        try {
          localStorage.setItem("yys_admin_token", res.token);
        } catch {
          /* ignore */
        }
        setIsAdmin(true);
        setAdminPass("");
        setShowAdminModal(false);
      }
    } catch (err: any) {
      setAdminErr(err.message || "账号或密码错误");
    } finally {
      setAdminBusy(false);
    }
  };

  const handleAdminLogout = () => {
    try {
      localStorage.removeItem("yys_admin_token");
    } catch {
      /* ignore */
    }
    setIsAdmin(false);
    if (tab === "sync" || tab === "logs") {
      setTab("live");
    }
  };

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", theme);
    try {
      localStorage.setItem("yys_theme", theme);
    } catch {
      /* ignore */
    }
  }, [theme]);

  const refreshCatalog = useCallback(async () => {
    try {
      setShikigamiList(await api.listShikigami());
    } catch {
      /* ignore */
    }
  }, []);

  const refreshSettings = useCallback(async () => {
    try {
      setSettings(await api.getSettings());
    } catch {
      /* ignore */
    }
  }, []);

  useEffect(() => {
    refreshCatalog();
    refreshSettings();
  }, [refreshCatalog, refreshSettings]);

  const handleUpdateSettings = async (updates: Partial<AppSettings>) => {
    const next = await api.updateSettings(updates);
    setSettings(next);
  };

  return (
    <div>
      {/* Top Bar */}
      <header className="top-nav">
        <div
          className="brand"
          role="button"
          tabIndex={0}
          onClick={() => setTab("live")}
          onKeyDown={(e) => {
            if (e.key === "Enter" || e.key === " ") setTab("live");
          }}
          title="回到首页（实时识别）"
        >
          <img src="/app-icon.png?v=2" alt="银耳斗技小助手" className="brand-mark-img" />
          <span>银耳斗技小助手</span>
        </div>

        <nav className="nav-tabs">
          {NAV_ITEMS.filter((item) => !item.adminOnly || isAdmin).map((item) => (
            <button
              key={item.id}
              className={`nav-tab ${tab === item.id ? "active" : ""}`}
              onClick={() => setTab(item.id)}
            >
              {item.icon}
              {item.label}
            </button>
          ))}
        </nav>

        <div className="nav-right">
          <div id="nav-live-controls" style={{ display: "flex", alignItems: "center", gap: 6 }} />
          <button
            className="btn btn-sm"
            onClick={() => setTheme((t) => (t === "dark" ? "light" : "dark"))}
            title="切换白天 / 黑夜模式"
          >
            {theme === "dark" ? <Sun size={14} /> : <Moon size={14} />}{" "}
            {theme === "dark" ? "白天" : "黑夜"}
          </button>
          <button className="btn btn-sm" onClick={() => setShowSettings(true)}>
            <Settings size={14} /> 偏好
          </button>
          <button className="btn btn-sm" onClick={() => setShowHelp(true)}>
            <HelpCircle size={14} /> 帮助
          </button>
        </div>
      </header>

      {/* Main Content */}
      <main className="main-container">
        {/* Keep LiveRecognitionPage mounted across tab switches so MuMu connection & PiP stay alive */}
        <div style={{ display: tab === "live" ? "block" : "none" }}>
          <LiveRecognitionPage
            shikigamiList={shikigamiList}
            settings={settings}
            onUpdateSettings={handleUpdateSettings}
            onNavigateSync={() => setTab("sync")}
            onLiveStatusChange={() => {}}
          />
        </div>
        {tab === "history" && (
          <MatchHistoryPage
            shikigamiList={shikigamiList}
            onNavigateLive={() => setTab("live")}
          />
        )}
        {tab === "search" && (
          <BattleSearchPage
            key={`search-${searchSourceFilter}`}
            shikigamiList={shikigamiList}
            initialSourceFilter={searchSourceFilter}
          />
        )}
        {tab === "hot_lineups" && <HotLineupsPage isAdmin={isAdmin} />}
        {tab === "notes" && <DraftNotesPage shikigamiList={shikigamiList} />}
        {tab === "aliases" && (
          <AbbreviationsPage
            shikigamiList={shikigamiList}
            onRefreshCatalog={refreshCatalog}
            isAdmin={isAdmin}
          />
        )}
        {isAdmin && tab === "sync" && (
          <DataSyncPage
            onViewSyncedMatches={() => {
              setSearchSourceFilter("dashen_adb");
              setTab("search");
            }}
          />
        )}
        {isAdmin && tab === "logs" && <LogsPage />}
      </main>

      {/* Subtle inconspicuous Admin trigger in bottom-right corner (hidden in distributed Windows builds) */}
      {!clientMode && (
        <div
          style={{
            position: "fixed",
            right: 12,
            bottom: 8,
            zIndex: 30,
            fontSize: 11,
            color: "var(--text-muted)",
            opacity: isAdmin ? 0.65 : 0.28,
            transition: "opacity 0.15s",
          }}
          onMouseEnter={(e) => (e.currentTarget.style.opacity = "0.9")}
          onMouseLeave={(e) => (e.currentTarget.style.opacity = isAdmin ? "0.65" : "0.28")}
        >
          {isAdmin ? (
            <button onClick={handleAdminLogout} title="退出管理员模式" style={{ fontSize: 11 }}>
              admin · 退出
            </button>
          ) : (
            <button
              onClick={() => {
                setAdminErr(null);
                setShowAdminModal(true);
              }}
              title="管理员登录"
              style={{ fontSize: 11, display: "inline-flex", alignItems: "center", gap: 3 }}
            >
              <Lock size={10} /> admin
            </button>
          )}
        </div>
      )}

      {showAdminModal && (
        <div className="modal-backdrop" onClick={() => setShowAdminModal(false)}>
          <div className="modal-panel" style={{ maxWidth: 340 }} onClick={(e) => e.stopPropagation()}>
            <div className="card-header">
              <div className="card-title">
                <Lock size={15} color="var(--gold)" /> 管理员登录
              </div>
              <button className="btn btn-sm" onClick={() => setShowAdminModal(false)}>
                <X size={14} />
              </button>
            </div>
            <form onSubmit={handleAdminLogin}>
              <div className="form-field">
                <label className="form-label">账号</label>
                <input
                  value={adminUser}
                  onChange={(e) => setAdminUser(e.target.value)}
                  autoComplete="username"
                />
              </div>
              <div className="form-field">
                <label className="form-label">密码</label>
                <input
                  type="password"
                  value={adminPass}
                  onChange={(e) => setAdminPass(e.target.value)}
                  autoFocus
                  autoComplete="current-password"
                  placeholder="请输入管理员密码"
                />
              </div>
              {adminErr && (
                <div className="alert alert-danger" style={{ padding: "7px 10px", fontSize: 12 }}>
                  {adminErr}
                </div>
              )}
              <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, marginTop: 12 }}>
                <button type="button" className="btn btn-sm" onClick={() => setShowAdminModal(false)}>
                  取消
                </button>
                <button type="submit" className="btn btn-sm btn-primary" disabled={adminBusy}>
                  {adminBusy ? "登录中..." : "登录"}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {showSettings && (
        <SettingsDrawer
          settings={settings}
          isAdmin={isAdmin}
          onUpdated={setSettings}
          onDataUpdated={() => {
            refreshCatalog();
            refreshSettings();
          }}
          onClose={() => setShowSettings(false)}
        />
      )}
      {showHelp && <HelpModal onClose={() => setShowHelp(false)} />}
    </div>
  );
};

export default App;
