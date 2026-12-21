import React, { useCallback, useEffect, useState } from "react";
import { AlertTriangle, FileText, RefreshCw } from "lucide-react";
import { api } from "../api/client";
import { formatLocalTime } from "../utils/format";
import type { SyncRunItem, SyncStatus } from "../types";

export const LogsPage: React.FC = () => {
  const [runs, setRuns] = useState<SyncRunItem[]>([]);
  const [syncStatus, setSyncStatus] = useState<SyncStatus | null>(null);
  const [loading, setLoading] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [r, s] = await Promise.all([api.listSyncRuns(), api.getSyncStatus()]);
      setRuns(r);
      setSyncStatus(s);
    } catch {
      /* ignore */
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
      {syncStatus?.circuit_breaker && (
        <div
          className="alert alert-danger"
          style={{ justifyContent: "space-between", alignItems: "center", marginBottom: 0 }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <AlertTriangle size={16} />
            <span>
              <strong>熔断已触发：</strong>
              {syncStatus.circuit_breaker}
            </span>
          </div>
          <button
            className="btn btn-sm btn-danger"
            onClick={async () => {
              await api.clearCircuitBreaker();
              load();
            }}
          >
            解除熔断
          </button>
        </div>
      )}

      <div className="card">
        <div className="card-header">
          <div className="card-title">
            <FileText size={16} color="var(--gold)" /> 运行与同步日志
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
            <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
              今日操作 {syncStatus?.today_actions ?? 0} / {syncStatus?.daily_limit ?? 300} 次
            </span>
            <button className="btn btn-sm" disabled={loading} onClick={load}>
              <RefreshCw size={13} /> {loading ? "刷新中..." : "刷新"}
            </button>
          </div>
        </div>

        <div style={{ overflowX: "auto" }}>
          <table className="data-table">
            <thead>
              <tr>
                <th>任务 ID</th>
                <th>开始时间</th>
                <th>模式</th>
                <th>状态</th>
                <th>操作次数</th>
                <th>新增条数</th>
                <th>摘要 / 熔断说明</th>
              </tr>
            </thead>
            <tbody>
              {runs.length === 0 ? (
                <tr>
                  <td colSpan={7} style={{ textAlign: "center", color: "var(--text-muted)", padding: 24 }}>
                    暂无运行日志
                  </td>
                </tr>
              ) : (
                runs.map((r) => (
                  <tr key={r.id}>
                    <td style={{ fontFamily: "monospace", fontSize: 12 }}>{r.id}</td>
                    <td style={{ fontSize: 12 }}>{formatLocalTime(r.started_at)}</td>
                    <td>{r.mode}</td>
                    <td>
                      <span
                        className={`tag ${
                          r.status === "ok"
                            ? "tag-green"
                            : r.status === "blocked" || r.status === "error"
                            ? "tag-red"
                            : "tag-amber"
                        }`}
                      >
                        {r.status}
                      </span>
                    </td>
                    <td>{r.actions}</td>
                    <td>{r.new_matches}</td>
                    <td style={{ fontSize: 12, color: "var(--text-secondary)" }}>
                      {r.error_summary || "正常完成"}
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
