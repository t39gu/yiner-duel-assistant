import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Bookmark, Check, NotebookPen, Plus, RotateCcw, Search, Star, Trash2, User, X } from "lucide-react";
import { api } from "../api/client";
import {
  buildDraftInitialFromMatch,
  DraftNoteModal,
  type DraftNoteInitial,
} from "../components/DraftNoteModal";
import { Pagination } from "../components/Pagination";
import { LineupAvatars, ShikigamiAvatar } from "../components/ShikigamiAvatar";
import { ShikigamiPickerModal } from "../components/ShikigamiPickerModal";
import { formatLocalTime } from "../utils/format";
import type { MatchSearchResponse, Shikigami } from "../types";

interface Props {
  shikigamiList: Shikigami[];
  initialSourceFilter?: string;
}

type FilterPickerTarget = "ally" | "enemy" | null;

interface SearchFilterState {
  allyIds: string[];
  enemyIds: string[];
  playerId: string;
  rank: string;
  result: string;
  datePreset: string;
}

interface SavedSearchFilter extends SearchFilterState {
  id: string;
  savedAt: string;
}

const DATE_PRESET_LABELS: Record<string, string> = {
  "1d": "近1天",
  "3d": "近3天",
  "7d": "近7天",
  before_7d: "7天前",
};

const EMPTY_FILTER: SearchFilterState = {
  allyIds: [],
  enemyIds: [],
  playerId: "",
  rank: "全部",
  result: "全部",
  datePreset: "全部",
};

const LAST_FILTER_KEY = "yiner_battle_search_last_v2";
const SAVED_FILTERS_KEY = "yiner_battle_search_saved_v2";

function loadLastFilter(): SearchFilterState {
  try {
    const raw = localStorage.getItem(LAST_FILTER_KEY);
    if (!raw) return EMPTY_FILTER;
    const p = JSON.parse(raw);
    return {
      allyIds: Array.isArray(p.allyIds) ? p.allyIds.filter((x: unknown) => typeof x === "string") : [],
      enemyIds: Array.isArray(p.enemyIds) ? p.enemyIds.filter((x: unknown) => typeof x === "string") : [],
      playerId: typeof p.playerId === "string" ? p.playerId : "",
      rank: typeof p.rank === "string" && p.rank ? p.rank : "全部",
      result: typeof p.result === "string" && p.result ? p.result : "全部",
      datePreset: typeof p.datePreset === "string" && p.datePreset ? p.datePreset : "全部",
    };
  } catch {
    return EMPTY_FILTER;
  }
}

function loadSavedFilters(): SavedSearchFilter[] {
  try {
    const raw = localStorage.getItem(SAVED_FILTERS_KEY);
    if (!raw) return [];
    const arr = JSON.parse(raw);
    if (!Array.isArray(arr)) return [];
    return arr.slice(0, 12);
  } catch {
    return [];
  }
}

function filterSignature(f: SearchFilterState): string {
  return JSON.stringify({
    a: [...f.allyIds].sort(),
    e: [...f.enemyIds].sort(),
    p: f.playerId.trim().toLowerCase(),
    r: f.rank,
    res: f.result,
    dp: f.datePreset,
  });
}

function hasAnyFilter(f: SearchFilterState): boolean {
  return (
    f.allyIds.length > 0 ||
    f.enemyIds.length > 0 ||
    Boolean(f.playerId.trim()) ||
    f.rank !== "全部" ||
    f.result !== "全部" ||
    f.datePreset !== "全部"
  );
}

export const BattleSearchPage: React.FC<Props> = ({ shikigamiList }) => {
  const [initial] = useState<SearchFilterState>(() => loadLastFilter());
  const [allyIds, setAllyIds] = useState<string[]>(initial.allyIds);
  const [enemyIds, setEnemyIds] = useState<string[]>(initial.enemyIds);
  const [playerInput, setPlayerInput] = useState<string>(initial.playerId);
  const [playerId, setPlayerId] = useState<string>(initial.playerId);
  const [rank, setRank] = useState<string>(initial.rank);
  const [result, setResult] = useState<string>(initial.result);
  const [datePreset, setDatePreset] = useState<string>(initial.datePreset);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [pickerTarget, setPickerTarget] = useState<FilterPickerTarget>(null);
  const [savedFilters, setSavedFilters] = useState<SavedSearchFilter[]>(() => loadSavedFilters());
  const [res, setRes] = useState<MatchSearchResponse | null>(null);
  const [searching, setSearching] = useState(false);
  const searchSeqRef = useRef(0);
  const [noteModal, setNoteModal] = useState<DraftNoteInitial | null>(null);
  const [noteToast, setNoteToast] = useState<string | null>(null);

  const nameMap = useMemo(
    () => Object.fromEntries(shikigamiList.map((s) => [s.id, s])),
    [shikigamiList]
  );

  // Battle Search picker defaults to hot/popular duel Shikigami first (ties broken by newest release)
  const hotShikigamiList = useMemo(
    () =>
      [...shikigamiList].sort(
        (a, b) =>
          (b.popularity_count ?? 0) - (a.popularity_count ?? 0) ||
          (b.release_order ?? 0) - (a.release_order ?? 0)
      ),
    [shikigamiList]
  );

  // Debounce player ID typing so auto-filter feels smooth
  useEffect(() => {
    const t = window.setTimeout(() => {
      const trimmed = playerInput.trim();
      setPlayerId((prev) => {
        if (prev !== trimmed) setPage(1);
        return trimmed;
      });
    }, 260);
    return () => window.clearTimeout(t);
  }, [playerInput]);

  const currentFilter: SearchFilterState = useMemo(
    () => ({
      allyIds,
      enemyIds,
      playerId,
      rank,
      result,
      datePreset,
    }),
    [allyIds, enemyIds, playerId, rank, result, datePreset]
  );

  const currentSig = useMemo(() => filterSignature(currentFilter), [currentFilter]);
  const isFiltered = useMemo(() => hasAnyFilter(currentFilter), [currentFilter]);
  const isCurrentSaved = useMemo(
    () => isFiltered && savedFilters.some((item) => filterSignature(item) === currentSig),
    [isFiltered, savedFilters, currentSig]
  );

  // Persist last active search filter automatically
  useEffect(() => {
    try {
      localStorage.setItem(LAST_FILTER_KEY, JSON.stringify(currentFilter));
    } catch {
      /* ignore */
    }
  }, [currentFilter]);

  const saveConditionToList = useCallback((f: SearchFilterState) => {
    if (!hasAnyFilter(f)) return;
    const sig = filterSignature(f);
    setSavedFilters((prev) => {
      const next: SavedSearchFilter[] = [
        { ...f, id: `sf-${Date.now()}`, savedAt: new Date().toISOString() },
        ...prev.filter((item) => filterSignature(item) !== sig),
      ].slice(0, 10);
      try {
        localStorage.setItem(SAVED_FILTERS_KEY, JSON.stringify(next));
      } catch {
        /* ignore */
      }
      return next;
    });
  }, []);

  const deleteSavedFilter = (id: string) => {
    setSavedFilters((prev) => {
      const next = prev.filter((x) => x.id !== id);
      try {
        localStorage.setItem(SAVED_FILTERS_KEY, JSON.stringify(next));
      } catch {
        /* ignore */
      }
      return next;
    });
  };

  const clearAllSavedFilters = () => {
    setSavedFilters([]);
    try {
      localStorage.removeItem(SAVED_FILTERS_KEY);
    } catch {
      /* ignore */
    }
  };

  const applyFilter = (f: SearchFilterState) => {
    setAllyIds(f.allyIds || []);
    setEnemyIds(f.enemyIds || []);
    setPlayerInput(f.playerId || "");
    setPlayerId((f.playerId || "").trim());
    setRank(f.rank || "全部");
    setResult(f.result || "全部");
    setDatePreset(f.datePreset || "全部");
    setPage(1);
  };

  const runSearch = useCallback(async () => {
    const seq = ++searchSeqRef.current;
    setSearching(true);
    try {
      const data = await api.searchMatches({
        ally: allyIds.join(","),
        enemy: enemyIds.join(","),
        source: "dashen_adb",
        player_id: playerId || undefined,
        rank,
        result,
        date_preset: datePreset !== "全部" ? datePreset : undefined,
        limit: pageSize,
        offset: (page - 1) * pageSize,
      });
      if (seq === searchSeqRef.current) {
        setRes(data);
      }
    } finally {
      if (seq === searchSeqRef.current) {
        setSearching(false);
      }
    }
  }, [allyIds, enemyIds, playerId, rank, result, datePreset, page, pageSize]);

  useEffect(() => {
    runSearch();
  }, [runSearch]);

  const handleSelectAvatar = (sid: string | null) => {
    if (!pickerTarget) return;
    if (pickerTarget === "ally") {
      if (sid) {
        setAllyIds((prev) => (prev.includes(sid) ? prev.filter((x) => x !== sid) : [...prev, sid]));
        setPage(1);
      }
    } else if (pickerTarget === "enemy") {
      if (sid) {
        setEnemyIds((prev) => (prev.includes(sid) ? prev.filter((x) => x !== sid) : [...prev, sid]));
        setPage(1);
      }
    }
    setPickerTarget(null);
  };

  const summarizeFilter = (f: SearchFilterState): string => {
    const parts: string[] = [];
    if (f.playerId.trim()) parts.push(`玩家: ${f.playerId.trim()}`);
    if (f.allyIds.length > 0) {
      parts.push(`我: ${f.allyIds.map((id) => nameMap[id]?.name || id).join("+")}`);
    }
    if (f.enemyIds.length > 0) {
      parts.push(`敌: ${f.enemyIds.map((id) => nameMap[id]?.name || id).join("+")}`);
    }
    if (f.rank && f.rank !== "全部") parts.push(f.rank);
    if (f.result === "ally_win") parts.push("我方胜");
    else if (f.result === "enemy_win") parts.push("我方负");
    if (f.datePreset && f.datePreset !== "全部") {
      parts.push(DATE_PRESET_LABELS[f.datePreset] || f.datePreset);
    }
    return parts.join(" · ") || "全部战报";
  };

  const renderAvatarChip = (id: string, onRemove: () => void, borderColor: string) => {
    const sh = nameMap[id];
    return (
      <div
        key={id}
        title={`${sh?.name || id}（点击移除）`}
        onClick={onRemove}
        className="bs-avatar-chip compact"
        style={{ borderColor }}
      >
        <ShikigamiAvatar
          shikigamiId={id}
          name={sh?.name || id}
          colorHex={sh?.color_hex || borderColor}
          hasAvatar={Boolean(sh?.has_icon_template)}
          size={26}
        />
        <span className="bs-avatar-chip-x">
          <X size={8} />
        </span>
      </div>
    );
  };

  const renderAddAvatarBtn = (title: string, onClick: () => void, accent: string, showHint: boolean) => (
    <button
      type="button"
      onClick={onClick}
      title={title}
      className={`bs-add-avatar-pill ${showHint ? "with-hint" : ""}`}
      style={{ borderColor: accent, color: accent }}
    >
      <Plus size={13} />
      {showHint && <span>添加式神</span>}
    </button>
  );

  const renderPlayerRow = (label: string, side: "ally" | "enemy") => {
    const clean = (label || "").trim();
    const isReal = Boolean(clean && clean !== "我方" && clean !== "对方" && clean !== "榜单玩家" && clean !== "对手");
    if (!isReal) {
      return (
        <div className="bs-player-row muted">
          <span className={`bs-dot ${side}`} />
          <span>—</span>
        </div>
      );
    }
    const isMatched = Boolean(playerId && clean.toLowerCase().includes(playerId.toLowerCase()));
    return (
      <button
        type="button"
        onClick={() => {
          setPlayerInput(clean);
          setPlayerId(clean);
          setPage(1);
        }}
        title={`点击筛选玩家「${clean}」的全部对局`}
        className={`bs-player-row ${isMatched ? "matched" : ""}`}
      >
        <span className={`bs-dot ${side}`} />
        <span className="bs-player-name">{clean}</span>
      </button>
    );
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
      {/* Redesigned Battle Search Filter Card */}
      <div className="card bs-filter-card">
        <div className="bs-header">
          <div className="card-title">
            <Search size={16} color="var(--gold)" /> 战报条件检索
          </div>
          <div className="bs-header-right">
            <div className="bs-summary-pill">
              <strong>{res?.total ?? 0} 场</strong>
              <span className="bs-summary-sep" />
              <strong style={{ color: "var(--gold)" }} title={playerId ? "该玩家胜率" : "胜率"}>
                {res ? `${(res.winrate * 100).toFixed(1)}%` : "--"}
              </strong>
            </div>
            <button
              className={`btn btn-sm ${isFiltered && !isCurrentSaved ? "btn-primary" : ""}`}
              disabled={!isFiltered || isCurrentSaved}
              style={{ minWidth: 86, justifyContent: "center" }}
              onClick={() => saveConditionToList(currentFilter)}
              title={isCurrentSaved ? "当前条件已保存在历史检索中" : "确认并保存当前检索条件到历史检索"}
            >
              {isCurrentSaved ? <Check size={12} /> : <Bookmark size={12} />}
              {isCurrentSaved ? "已保存" : "保存条件"}
            </button>
            <button
              className="btn btn-sm"
              disabled={!isFiltered}
              onClick={() => applyFilter(EMPTY_FILTER)}
              title="清空当前全部检索条件"
            >
              <RotateCcw size={12} /> 清空
            </button>
          </div>
        </div>

        {/* Tier 1: Compact Unified Inline Lineup Strip */}
        <div className="bs-lineup-strip">
          <div className="bs-side-pill-box ally">
            <span className="bs-side-badge ally">我方</span>
            <div className="bs-avatar-list compact">
              {allyIds.map((id) =>
                renderAvatarChip(
                  id,
                  () => {
                    setAllyIds((prev) => prev.filter((x) => x !== id));
                    setPage(1);
                  },
                  "#38bdf8"
                )
              )}
              {renderAddAvatarBtn("添加我方包含式神", () => setPickerTarget("ally"), "#38bdf8", allyIds.length === 0)}
            </div>
          </div>

          <span className="bs-strip-vs">VS</span>

          <div className="bs-side-pill-box enemy">
            <span className="bs-side-badge enemy">对方</span>
            <div className="bs-avatar-list compact">
              {enemyIds.map((id) =>
                renderAvatarChip(
                  id,
                  () => {
                    setEnemyIds((prev) => prev.filter((x) => x !== id));
                    setPage(1);
                  },
                  "#fb7185"
                )
              )}
              {renderAddAvatarBtn("添加对方包含式神", () => setPickerTarget("enemy"), "#fb7185", enemyIds.length === 0)}
            </div>
          </div>
        </div>

        {/* Tier 2: Player ID + Rank + Result + Simple Date Preset Toolbar */}
        <div className="bs-toolbar">
          <div className="bs-input-group bs-player-input">
            <User size={14} className="bs-input-icon" />
            <input
              type="text"
              value={playerInput}
              onChange={(e) => setPlayerInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  const trimmed = playerInput.trim();
                  setPlayerId(trimmed);
                  setPage(1);
                  saveConditionToList({ ...currentFilter, playerId: trimmed });
                }
              }}
              placeholder="玩家 ID（支持我方或对方）"
              aria-label="按玩家 ID 过滤"
            />
            {playerInput && (
              <button
                type="button"
                className="bs-inline-clear"
                onClick={() => {
                  setPlayerInput("");
                  setPlayerId("");
                  setPage(1);
                }}
                title="清除玩家 ID"
              >
                <X size={12} />
              </button>
            )}
          </div>

          <select
            value={rank}
            onChange={(e) => {
              setRank(e.target.value);
              setPage(1);
            }}
            aria-label="星级筛选"
          >
            <option value="全部">全部星级</option>
            <option value="名士">名士</option>
            <option value="大名士">大名士</option>
            <option value="50星">50星</option>
            <option value="100星">100星</option>
          </select>

          <select
            value={result}
            onChange={(e) => {
              setResult(e.target.value);
              setPage(1);
            }}
            aria-label="胜负筛选"
          >
            <option value="全部">全部胜负</option>
            <option value="ally_win">我方胜</option>
            <option value="enemy_win">我方负</option>
          </select>

          <select
            value={datePreset}
            onChange={(e) => {
              setDatePreset(e.target.value);
              setPage(1);
            }}
            aria-label="日期筛选"
          >
            <option value="全部">全部时间</option>
            <option value="1d">近1天</option>
            <option value="3d">近3天</option>
            <option value="7d">近7天</option>
            <option value="before_7d">7天前</option>
          </select>
        </div>

        {/* Tier 3: Saved Search Conditions (compact visual avatar & micro-badge cards) */}
        {savedFilters.length > 0 && (
          <div className="bs-saved-bar">
            <span className="bs-saved-label">历史检索</span>
            <div className="bs-saved-chips">
              {savedFilters.map((sf) => {
                const active = filterSignature(sf) === currentSig;
                const summaryText = summarizeFilter(sf);
                const hasAlly = (sf.allyIds || []).length > 0;
                const hasEnemy = (sf.enemyIds || []).length > 0;
                return (
                  <div key={sf.id} className={`bs-saved-chip ${active ? "active" : ""}`}>
                    <button
                      type="button"
                      className="bs-saved-chip-apply"
                      onClick={() => applyFilter(sf)}
                      title={`点击恢复：${summaryText}`}
                    >
                      {hasAlly && (
                        <span className="bs-saved-group ally">
                          <span className="bs-saved-avatars">
                            {sf.allyIds.map((id) => {
                              const sh = nameMap[id];
                              return (
                                <span key={`sa-${id}`} className="bs-saved-av ally">
                                  <ShikigamiAvatar
                                    shikigamiId={id}
                                    name={sh?.name || id}
                                    colorHex="#38bdf8"
                                    hasAvatar={Boolean(sh?.has_icon_template)}
                                    size={20}
                                    hideNativeTitle
                                  />
                                </span>
                              );
                            })}
                          </span>
                        </span>
                      )}

                      {hasAlly && hasEnemy && <span className="bs-saved-vs">vs</span>}

                      {hasEnemy && (
                        <span className="bs-saved-group enemy">
                          <span className="bs-saved-avatars">
                            {sf.enemyIds.map((id) => {
                              const sh = nameMap[id];
                              return (
                                <span key={`se-${id}`} className="bs-saved-av enemy">
                                  <ShikigamiAvatar
                                    shikigamiId={id}
                                    name={sh?.name || id}
                                    colorHex="#fb7185"
                                    hasAvatar={Boolean(sh?.has_icon_template)}
                                    size={20}
                                    hideNativeTitle
                                  />
                                </span>
                              );
                            })}
                          </span>
                        </span>
                      )}

                      {sf.playerId.trim() && (
                        <span className="bs-saved-meta player">
                          <User size={10} />
                          <span className="bs-saved-player-text">{sf.playerId.trim()}</span>
                        </span>
                      )}

                      {sf.rank && sf.rank !== "全部" && (
                        <span className="bs-saved-meta rank">{sf.rank}</span>
                      )}

                      {sf.result === "ally_win" && (
                        <span className="bs-saved-meta win">胜</span>
                      )}
                      {sf.result === "enemy_win" && (
                        <span className="bs-saved-meta loss">负</span>
                      )}

                      {sf.datePreset && sf.datePreset !== "全部" && (
                        <span className="bs-saved-meta date">
                          {DATE_PRESET_LABELS[sf.datePreset] || sf.datePreset}
                        </span>
                      )}
                    </button>
                    <button
                      type="button"
                      className="bs-saved-chip-del"
                      onClick={() => deleteSavedFilter(sf.id)}
                      title="删除此检索条件"
                      aria-label="删除检索条件"
                    >
                      <X size={11} />
                    </button>
                  </div>
                );
              })}
            </div>
            {savedFilters.length > 1 && (
              <button
                type="button"
                className="bs-saved-clear-all"
                onClick={clearAllSavedFilters}
                title="清空全部保存的检索条件"
              >
                <Trash2 size={11} /> 清空
              </button>
            )}
          </div>
        )}
      </div>

      {/* Results Table */}
      <div className="card">
        {noteToast && (
          <div className="alert alert-success" style={{ marginBottom: 10, padding: "7px 12px", fontSize: 12.5 }}>
            {noteToast}
          </div>
        )}
        <div style={{ overflowX: "auto", opacity: searching && res ? 0.65 : 1, transition: "opacity 0.12s" }}>
          <table className="data-table">
            <thead>
              <tr>
                <th>时间</th>
                <th>胜负</th>
                <th>对阵玩家</th>
                <th>我方阵容</th>
                <th>对方阵容</th>
                <th>星级</th>
                <th style={{ width: 52, textAlign: "center" }}>笔记</th>
              </tr>
            </thead>
            <tbody>
              {(res?.items || []).length === 0 ? (
                <tr>
                  <td colSpan={7} style={{ textAlign: "center", color: "var(--text-muted)", padding: 24 }}>
                    没有匹配的战报记录
                  </td>
                </tr>
              ) : (
                res!.items.map((m) => (
                  <tr key={m.id}>
                    <td style={{ fontSize: 12, whiteSpace: "nowrap" }}>{formatLocalTime(m.started_at)}</td>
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
                      <div className="bs-players-cell">
                        {renderPlayerRow(m.ally_label, "ally")}
                        {renderPlayerRow(m.enemy_label, "enemy")}
                      </div>
                    </td>
                    <td>
                      <LineupAvatars items={m.ally_lineup} onmyoji={m.ally_onmyoji_ref} size={34} />
                    </td>
                    <td>
                      <LineupAvatars items={m.enemy_lineup} onmyoji={m.enemy_onmyoji_ref} size={34} />
                    </td>
                    <td style={{ fontSize: 12.5, whiteSpace: "nowrap" }}>
                      {(() => {
                        const rk = (m.rank || "").trim();
                        const starMatch = rk.match(/^(\d+)\s*[星★]$/);
                        if (starMatch) {
                          return (
                            <span style={{ display: "inline-flex", alignItems: "center", gap: 3, fontWeight: 600, color: "var(--gold)" }}>
                              {starMatch[1]}
                              <Star size={13} fill="var(--gold)" color="var(--gold)" />
                            </span>
                          );
                        }
                        const scoreMatch = rk.match(/^(\d+)\s*分$/);
                        if (scoreMatch) {
                          return (
                            <span style={{ fontWeight: 600, color: "var(--text-secondary)" }}>
                              {scoreMatch[1]}分
                            </span>
                          );
                        }
                        if (rk === "名士" || rk === "大名士") {
                          return (
                            <span style={{ display: "inline-flex", alignItems: "center", gap: 3, fontWeight: 600, color: "var(--gold)" }}>
                              <Star size={13} fill="var(--gold)" color="var(--gold)" />
                            </span>
                          );
                        }
                        return <span>{rk || "—"}</span>;
                      })()}
                    </td>
                    <td style={{ textAlign: "center" }}>
                      <button
                        type="button"
                        className="btn btn-sm"
                        title="将该战报阵容加入导图笔记"
                        onClick={() => setNoteModal(buildDraftInitialFromMatch(m, "battle_search"))}
                      >
                        <NotebookPen size={12} />
                      </button>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
        <Pagination
          total={res?.total ?? 0}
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

      {pickerTarget && (
        <ShikigamiPickerModal
          title={
            pickerTarget === "ally"
              ? "选择我方包含式神（按热门排序）"
              : "选择对方包含式神（按热门排序）"
          }
          shikigamiList={hotShikigamiList}
          hideClear
          selectedIds={pickerTarget === "ally" ? allyIds : enemyIds}
          onSelect={handleSelectAvatar}
          onClose={() => setPickerTarget(null)}
        />
      )}
    </div>
  );
};
