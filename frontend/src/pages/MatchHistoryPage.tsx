import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Eye, NotebookPen, RefreshCw, Trash2 } from "lucide-react";
import { api } from "../api/client";
import {
  buildDraftInitialFromMatch,
  DraftNoteModal,
  type DraftNoteInitial,
} from "../components/DraftNoteModal";
import { Pagination } from "../components/Pagination";
import { BanAvatars, LineupAvatars } from "../components/ShikigamiAvatar";
import { formatLocalTime } from "../utils/format";
import type { MatchSearchResponse, Shikigami } from "../types";

interface Props {
  shikigamiList: Shikigami[];
  onNavigateLive: () => void;
}

export const MatchHistoryPage: React.FC<Props> = ({ shikigamiList, onNavigateLive }) => {
  const [data, setData] = useState<MatchSearchResponse | null>(null);
  const [resultFilter, setResultFilter] = useState("全部");
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [loading, setLoading] = useState(false);
  const [batchMode, setBatchMode] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [selectedIds, setSelectedIds] = useState<Set<string>>(() => new Set());
  const [noteModal, setNoteModal] = useState<DraftNoteInitial | null>(null);
  const [noteToast, setNoteToast] = useState<string | null>(null);
  const selectAllRef = useRef<HTMLInputElement | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await api.searchMatches({
        source: "live_screen",
        result: resultFilter,
        limit: pageSize,
        offset: (page - 1) * pageSize,
      });
      const maxPage = Math.max(1, Math.ceil(res.total / pageSize));
      if (page > maxPage) {
        setPage(maxPage);
        return;
      }
      setData(res);
    } finally {
      setLoading(false);
    }
  }, [resultFilter, page, pageSize]);

  useEffect(() => {
    load();
  }, [load]);

  const pageItems = data?.items || [];
  const pageItemIds = useMemo(() => pageItems.map((m) => m.id), [pageItems]);
  const selectedOnPageCount = useMemo(
    () => pageItemIds.filter((id) => selectedIds.has(id)).length,
    [pageItemIds, selectedIds]
  );
  const allPageSelected = pageItemIds.length > 0 && selectedOnPageCount === pageItemIds.length;
  const somePageSelected = selectedOnPageCount > 0 && !allPageSelected;

  useEffect(() => {
    if (selectAllRef.current) {
      selectAllRef.current.indeterminate = somePageSelected;
    }
  }, [somePageSelected]);

  const toggleSelectAllPage = () => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (allPageSelected) {
        for (const id of pageItemIds) next.delete(id);
      } else {
        for (const id of pageItemIds) next.add(id);
      }
      return next;
    });
  };

  const toggleSelectOne = (id: string) => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const handleBatchDelete = async () => {
    const ids = Array.from(selectedIds);
    if (ids.length === 0 || deleting) return;
    if (!window.confirm(`确定要批量删除选中的 ${ids.length} 场个人对局记录吗？此操作不可撤销。`)) {
      return;
    }
    setDeleting(true);
    try {
      await api.batchDeleteMatches(ids);
      setSelectedIds(new Set());
      setBatchMode(false);
      await load();
    } finally {
      setDeleting(false);
    }
  };

  const exitBatchMode = () => {
    setBatchMode(false);
    setSelectedIds(new Set());
  };

  const colCount = batchMode ? 8 : 7;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
      <div className="card">
        <div className="card-header">
          <div className="card-title">个人斗技历史（MuMu 实时识别战绩）</div>
          <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 8 }}>
            {batchMode ? (
              <>
                <button
                  className="btn btn-sm btn-danger"
                  disabled={selectedIds.size === 0 || deleting}
                  onClick={handleBatchDelete}
                  title="删除已勾选的对局记录"
                >
                  <Trash2 size={13} /> {deleting ? "删除中..." : `确认删除 (${selectedIds.size})`}
                </button>
                <button
                  className="btn btn-sm"
                  disabled={deleting}
                  onClick={exitBatchMode}
                >
                  取消
                </button>
              </>
            ) : (
              <button
                className="btn btn-sm"
                disabled={pageItems.length === 0}
                onClick={() => {
                  setSelectedIds(new Set());
                  setBatchMode(true);
                }}
                title="进入批量选择模式以删除多条对局"
              >
                <Trash2 size={13} /> 批量删除
              </button>
            )}
            <select
              value={resultFilter}
              onChange={(e) => {
                setResultFilter(e.target.value);
                setSelectedIds(new Set());
                setPage(1);
              }}
            >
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

        {noteToast && (
          <div className="alert alert-success" style={{ marginBottom: 10, padding: "7px 12px", fontSize: 12.5 }}>
            {noteToast}
          </div>
        )}

        <div style={{ overflowX: "auto" }}>
          <table className="data-table">
            <thead>
              <tr>
                {batchMode && (
                  <th style={{ width: 34, textAlign: "center" }}>
                    <input
                      ref={selectAllRef}
                      type="checkbox"
                      checked={allPageSelected}
                      disabled={pageItemIds.length === 0}
                      onChange={toggleSelectAllPage}
                      aria-label="全选本页对局"
                      title="全选/取消全选本页"
                      style={{ cursor: pageItemIds.length > 0 ? "pointer" : "default", accentColor: "var(--gold)" }}
                    />
                  </th>
                )}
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
                  <td colSpan={colCount} style={{ textAlign: "center", color: "var(--text-muted)" }}>加载中...</td>
                </tr>
              ) : pageItems.length === 0 ? (
                <tr>
                  <td colSpan={colCount} style={{ textAlign: "center", color: "var(--text-muted)", padding: 28 }}>
                    暂无个人 MuMu 斗技战绩。前往
                    <button className="btn btn-sm" style={{ margin: "0 6px" }} onClick={onNavigateLive}>
                      <Eye size={13} /> 实时识别
                    </button>
                    连接 MuMu 后进入斗技即可自动识别阵容与结算胜负并保存（未捕获胜负画面时记为未知；全服战报请在「战报搜索」查看）。
                  </td>
                </tr>
              ) : (
                pageItems.map((m) => {
                  const checked = batchMode && selectedIds.has(m.id);
                  return (
                    <tr
                      key={m.id}
                      style={checked ? { background: "rgba(229, 185, 108, 0.08)" } : undefined}
                    >
                      {batchMode && (
                        <td style={{ textAlign: "center" }}>
                          <input
                            type="checkbox"
                            checked={checked}
                            onChange={() => toggleSelectOne(m.id)}
                            aria-label={`选择对局 ${m.id}`}
                            style={{ cursor: "pointer", accentColor: "var(--gold)" }}
                          />
                        </td>
                      )}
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
                        <div style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                          <button
                            className="btn btn-sm"
                            title="将本局阵容加入导图笔记"
                            onClick={() => setNoteModal(buildDraftInitialFromMatch(m, "history"))}
                          >
                            <NotebookPen size={12} />
                          </button>
                          <button
                            className="btn btn-sm btn-danger"
                            title="删除该条对局"
                            onClick={async () => {
                              await api.deleteMatch(m.id);
                              setSelectedIds((prev) => {
                                if (!prev.has(m.id)) return prev;
                                const next = new Set(prev);
                                next.delete(m.id);
                                return next;
                              });
                              load();
                            }}
                          >
                            <Trash2 size={12} />
                          </button>
                        </div>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
        <Pagination
          total={data?.total ?? 0}
          page={page}
          pageSize={pageSize}
          onPageChange={setPage}
          onPageSizeChange={(sz) => {
            setPageSize(sz);
            setPage(1);
          }}
        />
      </div>

      {noteModal && (
        <DraftNoteModal
          shikigamiList={shikigamiList}
          initial={noteModal}
          onSaved={(saved) => {
            setNoteModal(null);
            setNoteToast(`已加入导图笔记「${saved.title}」`);
            window.setTimeout(() => setNoteToast(null), 2800);
          }}
          onClose={() => setNoteModal(null)}
        />
      )}
    </div>
  );
};
