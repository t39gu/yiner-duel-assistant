import React, { useCallback, useEffect, useState } from "react";
import { Flame, RefreshCw } from "lucide-react";
import { api } from "../api/client";
import { LineupAvatars } from "../components/ShikigamiAvatar";
import { formatLocalTime } from "../utils/format";
import type { HotLineupsResponse, HotLineupSyncStatus } from "../types";

interface Props {
  isAdmin?: boolean;
}

export const HotLineupsPage: React.FC<Props> = ({ isAdmin = false }) => {
  const [data, setData] = useState<HotLineupsResponse | null>(null);
  const [syncStatus, setSyncStatus] = useState<HotLineupSyncStatus | null>(null);
  const [loading, setLoading] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await api.listHotLineups(10);
      setData(res);
      if (res.sync) setSyncStatus(res.sync);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  useEffect(() => {
    if (!syncStatus?.running) return;
    const t = window.setInterval(async () => {
      try {
        const st = await api.getHotLineupsStatus();
        setSyncStatus(st);
        if (!st.running) {
          load();
          if (st.last_error) {
            setMsg(`抓取失败：${st.last_error}`);
          } else if (st.progress_message) {
            setMsg(st.progress_message);
          }
        }
      } catch {
        /* ignore */
      }
    }, 1500);
    return () => window.clearInterval(t);
  }, [syncStatus?.running, load]);

  const handleSync = async () => {
    setMsg(null);
    try {
      const res = await api.syncHotLineups({ top_k: 10 });
      if (!res.started) {
        setMsg(res.reason || "无法启动抓取");
        return;
      }
      setSyncStatus({
        running: true,
        progress_message: "正在连接网易大神抓取胜率前 10 阵容...",
        last_count: 0,
        last_error: "",
      });
    } catch (e: any) {
      setMsg(e.message || "启动抓取失败");
    }
  };

  const rankBadgeStyle = (rank: number): React.CSSProperties => {
    if (rank === 1) {
      return { background: "rgba(229,185,108,0.22)", color: "var(--gold)", border: "1px solid rgba(229,185,108,0.55)" };
    }
    if (rank === 2) {
      return { background: "rgba(148,163,184,0.22)", color: "#cbd5e1", border: "1px solid rgba(148,163,184,0.45)" };
    }
    if (rank === 3) {
      return { background: "rgba(217,119,6,0.18)", color: "#f59e0b", border: "1px solid rgba(217,119,6,0.45)" };
    }
    return { background: "var(--bg-elevated)", color: "var(--text-secondary)", border: "1px solid var(--border)" };
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
      <div className="card">
        <div className="card-header">
          <div className="card-title">
            <Flame size={16} color="var(--gold)" /> 热门斗技阵容（胜率 Top-10）
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
            {data?.updated_at && (
              <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
                更新于 {formatLocalTime(data.updated_at)}
              </span>
            )}
            {isAdmin && (
              <button
                className="btn btn-primary btn-sm"
                disabled={Boolean(syncStatus?.running)}
                onClick={handleSync}
              >
                <RefreshCw size={13} className={syncStatus?.running ? "spin" : ""} />
                {syncStatus?.running ? "抓取中..." : "更新热门阵容"}
              </button>
            )}
          </div>
        </div>

        {isAdmin && (syncStatus?.running || msg) && (
          <div
            style={{
              marginBottom: 12,
              padding: "8px 12px",
              borderRadius: 8,
              background: "var(--bg-elevated)",
              border: "1px solid var(--border)",
              fontSize: 12.5,
              color: syncStatus?.last_error ? "var(--crimson)" : "var(--text-secondary)",
            }}
          >
            {syncStatus?.running ? syncStatus.progress_message : msg}
          </div>
        )}

        <div style={{ overflowX: "auto" }}>
          <table className="data-table">
            <thead>
              <tr>
                <th style={{ width: 64 }}>排名</th>
                <th>阵容（5 式神 + 阴阳师）</th>
                <th style={{ width: 110 }}>胜率</th>
                <th style={{ width: 110 }}>出场率</th>
              </tr>
            </thead>
            <tbody>
              {loading && !data ? (
                <tr>
                  <td colSpan={4} style={{ textAlign: "center", color: "var(--text-muted)", padding: 24 }}>
                    加载中...
                  </td>
                </tr>
              ) : (data?.items || []).length === 0 ? (
                <tr>
                  <td colSpan={4} style={{ textAlign: "center", color: "var(--text-muted)", padding: 28 }}>
                    暂无热门斗技阵容数据{isAdmin ? "，点击右上角「更新热门阵容」从网易大神抓取胜率前 10。" : "。"}
                  </td>
                </tr>
              ) : (
                data!.items.map((item) => (
                  <tr key={item.id}>
                    <td>
                      <span
                        style={{
                          display: "inline-flex",
                          alignItems: "center",
                          justifyContent: "center",
                          width: 28,
                          height: 24,
                          borderRadius: 6,
                          fontSize: 12.5,
                          fontWeight: 700,
                          ...rankBadgeStyle(item.rank),
                        }}
                      >
                        #{item.rank}
                      </span>
                    </td>
                    <td>
                      <LineupAvatars items={item.lineup} onmyoji={item.onmyoji_ref} size={38} />
                    </td>
                    <td style={{ fontWeight: 700, fontSize: 14, color: "var(--gold)", whiteSpace: "nowrap" }}>
                      {(item.winrate * 100).toFixed(2)}%
                    </td>
                    <td style={{ fontSize: 13, color: "var(--text-secondary)", whiteSpace: "nowrap" }}>
                      {(item.pickrate * 100).toFixed(2)}%
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
};
