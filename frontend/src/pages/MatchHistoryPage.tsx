import React, { useCallback, useEffect, useState } from "react";
import { Eye, RefreshCw, Trash2 } from "lucide-react";
import { api } from "../api/client";
import { BanAvatars, LineupAvatars } from "../components/ShikigamiAvatar";
import { formatLocalTime } from "../utils/format";
import type { MatchSearchResponse } from "../types";

interface Props {
  onNavigateLive: () => void;
}

export const MatchHistoryPage: React.FC<Props> = ({ onNavigateLive }) => {
  const [data, setData] = useState<MatchSearchResponse | null>(null);
  const [resultFilter, setResultFilter] = useState("全部");
  const [loading, setLoading] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await api.searchMatches({
        source: "live_screen",
        result: resultFilter,
        limit: 100,
      });
      setData(res);
    } finally {
      setLoading(false);
    }
  }, [resultFilter]);

  useEffect(() => {
    load();
  }, [load]);

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
      <div className="card">
        <div className="card-header">
          <div className="card-title">个人斗技历史（MuMu 实时识别战绩）</div>
          <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
            <select value={resultFilter} onChange={(e) => setResultFilter(e.target.value)}>
              <option value="全部">全部胜负</option>
              <option value="ally_win">我方胜</option>
              <option value="enemy_win">我方负</option>
              <option value="unknown">未知</option>
            </select>
            <button className="btn btn-sm" onClick={load}>
              <RefreshCw size={13} /> 刷新
            </button>
          </div>
        </div>

        <div className="metrics-strip">
          <div className="metric-box">
            <div className="metric-label">个人对局总数</div>
            <div className="metric-val">{data?.total ?? 0}</div>
          </div>
          <div className="metric-box">
            <div className="metric-label">我方胜场</div>
            <div className="metric-val" style={{ color: "var(--emerald)" }}>{data?.ally_wins ?? 0}</div>
          </div>
          <div className="metric-box">
            <div className="metric-label">我方负场</div>
            <div className="metric-val" style={{ color: "var(--crimson)" }}>{data?.enemy_wins ?? 0}</div>
          </div>
          <div className="metric-box">
            <div className="metric-label">个人胜率</div>
            <div className="metric-val" style={{ color: "var(--gold)" }}>
              {data ? `${(data.winrate * 100).toFixed(1)}%` : "--"}
            </div>
          </div>
        </div>

        <div style={{ overflowX: "auto" }}>
          <table className="data-table">
            <thead>
              <tr>
                <th>时间</th>
                <th>胜负</th>
                <th>我方阵容</th>
                <th>对方阵容</th>
                <th>Ban 位</th>
                <th>段位</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {loading ? (
                <tr>
                  <td colSpan={7} style={{ textAlign: "center", color: "var(--text-muted)" }}>加载中...</td>
                </tr>
              ) : (data?.items || []).length === 0 ? (
                <tr>
                  <td colSpan={7} style={{ textAlign: "center", color: "var(--text-muted)", padding: 28 }}>
                    暂无个人 MuMu 斗技战绩。前往
                    <button className="btn btn-sm" style={{ margin: "0 6px" }} onClick={onNavigateLive}>
                      <Eye size={13} /> 实时识别
                    </button>
                    连接 MuMu 后进入斗技即可自动识别阵容与结算胜负并保存（未捕获胜负画面时记为未知；网易大神全服战报请在「战报搜索」查看）。
                  </td>
                </tr>
              ) : (
                data!.items.map((m) => (
                  <tr key={m.id}>
                    <td style={{ fontSize: 12 }}>{formatLocalTime(m.started_at)}</td>
                    <td>
                      <span
                        className={`tag ${
                          m.result === "ally_win" ? "tag-green" : m.result === "enemy_win" ? "tag-red" : ""
                        }`}
                      >
                        {m.result === "ally_win" ? "胜" : m.result === "enemy_win" ? "负" : "未知"}
                      </span>
                    </td>
                    <td>
                      <LineupAvatars items={m.ally_lineup} onmyoji={m.ally_onmyoji_ref} size={34} />
                    </td>
                    <td>
                      <LineupAvatars items={m.enemy_lineup} onmyoji={m.enemy_onmyoji_ref} size={34} />
                    </td>
                    <td>
                      <BanAvatars allyBans={m.ally_bans} enemyBans={m.enemy_bans} size={30} />
                    </td>
                    <td style={{ fontSize: 12 }}>{m.rank}</td>
                    <td>
                      <button
                        className="btn btn-sm btn-danger"
                        onClick={async () => {
                          await api.deleteMatch(m.id);
                          load();
                        }}
                      >
                        <Trash2 size={12} />
                      </button>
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
