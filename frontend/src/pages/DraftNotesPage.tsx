import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  BookMarked,
  Check,
  ChevronDown,
  ChevronRight,
  Download,
  Edit3,
  FolderPlus,
  GitBranch,
  LayoutGrid,
  NotebookPen,
  Plus,
  RotateCcw,
  Search,
  Trash2,
  X,
} from "lucide-react";
import { api } from "../api/client";
import { DraftNoteModal, type DraftNoteInitial } from "../components/DraftNoteModal";
import { LineupAvatars } from "../components/ShikigamiAvatar";
import { exportDraftMindmapImage } from "../utils/exportDraftMindmap";
import type { DraftNotebookItem, DraftNoteItem, DraftTrashResponse, Shikigami } from "../types";

interface Props {
  shikigamiList: Shikigami[];
}

const ACTIVE_NOTEBOOK_KEY = "yiner_active_notebook_id";

function formatCategoryLabel(cat: string): string {
  const c = (cat || "").trim() || "未分类";
  if (c === "未分类" || c === "默认分组" || c.startsWith("打")) return c;
  return `打 ${c}`;
}

type ConfirmAction =
  | { type: "delete_notebook"; notebook: DraftNotebookItem }
  | { type: "empty_trash" }
  | null;

export const DraftNotesPage: React.FC<Props> = ({ shikigamiList }) => {
  const [notebooks, setNotebooks] = useState<DraftNotebookItem[]>([]);
  const [activeNotebookId, setActiveNotebookId] = useState<string>(() => {
    try {
      return localStorage.getItem(ACTIVE_NOTEBOOK_KEY) || "";
    } catch {
      return "";
    }
  });
  const [items, setItems] = useState<DraftNoteItem[]>([]);
  const [categories, setCategories] = useState<string[]>([]);
  const [activeCategory, setActiveCategory] = useState("全部");
  const [query, setQuery] = useState("");
  const [viewMode, setViewMode] = useState<"mindmap" | "cards">("mindmap");
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({});
  const [loading, setLoading] = useState(false);

  // Modals & inline editors
  const [modalInitial, setModalInitial] = useState<DraftNoteInitial | null | undefined>(undefined);
  const [creatingNb, setCreatingNb] = useState(false);
  const [newNbName, setNewNbName] = useState("");
  const [renamingNbId, setRenamingNbId] = useState<string | null>(null);
  const [renameDraft, setRenameDraft] = useState("");
  const [confirmAction, setConfirmAction] = useState<ConfirmAction>(null);
  const [showTrash, setShowTrash] = useState(false);
  const [trashData, setTrashData] = useState<DraftTrashResponse | null>(null);
  const [trashLoading, setTrashLoading] = useState(false);
  const [exporting, setExporting] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await api.listDraftNotes({
        notebook_id: activeNotebookId || undefined,
        q: query.trim() || undefined,
        category: activeCategory !== "全部" ? activeCategory : undefined,
      });
      setNotebooks(res.notebooks || []);
      setItems(res.items || []);
      setCategories(res.categories || []);
      if (res.notebook_id && res.notebook_id !== activeNotebookId) {
        setActiveNotebookId(res.notebook_id);
        try {
          localStorage.setItem(ACTIVE_NOTEBOOK_KEY, res.notebook_id);
        } catch {
          /* ignore */
        }
      }
    } finally {
      setLoading(false);
    }
  }, [activeNotebookId, query, activeCategory]);

  useEffect(() => {
    const t = window.setTimeout(() => {
      load();
    }, 150);
    return () => window.clearTimeout(t);
  }, [load]);

  const loadTrash = useCallback(async () => {
    setTrashLoading(true);
    try {
      const data = await api.listDraftTrash();
      setTrashData(data);
    } finally {
      setTrashLoading(false);
    }
  }, []);

  useEffect(() => {
    if (showTrash) {
      loadTrash();
    }
  }, [showTrash, loadTrash]);

  const activeNotebook = useMemo(
    () => notebooks.find((b) => b.id === activeNotebookId) || notebooks[0] || null,
    [notebooks, activeNotebookId]
  );

  const groupedByCategory = useMemo(() => {
    const map = new Map<string, DraftNoteItem[]>();
    for (const item of items) {
      const cat = item.category || "未分类";
      const arr = map.get(cat) || [];
      arr.push(item);
      map.set(cat, arr);
    }
    return Array.from(map.entries());
  }, [items]);

  const switchNotebook = (id: string) => {
    setActiveNotebookId(id);
    setActiveCategory("全部");
    setRenamingNbId(null);
    try {
      localStorage.setItem(ACTIVE_NOTEBOOK_KEY, id);
    } catch {
      /* ignore */
    }
  };

  const handleCreateNotebook = async (e: React.FormEvent) => {
    e.preventDefault();
    const nm = newNbName.trim();
    if (!nm) return;
    const created = await api.createDraftNotebook(nm);
    setNewNbName("");
    setCreatingNb(false);
    switchNotebook(created.id);
    load();
  };

  const handleRenameNotebook = async (id: string) => {
    const nm = renameDraft.trim();
    if (!nm) {
      setRenamingNbId(null);
      return;
    }
    await api.renameDraftNotebook(id, nm);
    setRenamingNbId(null);
    load();
  };

  const handleExportImage = async () => {
    if (exporting || items.length === 0) return;
    setExporting(true);
    try {
      const isLight =
        typeof document !== "undefined" && document.documentElement.dataset.theme === "light";
      await exportDraftMindmapImage({
        notebookName: activeNotebook?.name || "导图笔记",
        items,
        isLight,
      });
    } finally {
      setExporting(false);
    }
  };

  // Single lineup delete: NO confirmation dialog, NO toast banner, silently moved to 7-day trash
  const handleInstantDeleteNote = async (note: DraftNoteItem) => {
    await api.deleteDraftNote(note.id);
    load();
  };

  const handleConfirmExecute = async () => {
    if (!confirmAction) return;
    const act = confirmAction;
    setConfirmAction(null);
    if (act.type === "delete_notebook") {
      await api.deleteDraftNotebook(act.notebook.id);
      setActiveNotebookId("");
      setActiveCategory("全部");
      await load();
    } else if (act.type === "empty_trash") {
      await api.emptyDraftTrash();
      await loadTrash();
      await load();
    }
  };

  const openEditModal = (note: DraftNoteItem) => {
    setModalInitial({
      id: note.id,
      notebook_id: note.notebook_id,
      category: note.category,
      ally_lineup: note.ally_lineup_ids,
      enemy_lineup: note.enemy_lineup_ids,
      ally_onmyoji_id: note.ally_onmyoji_id,
      enemy_onmyoji_id: note.enemy_onmyoji_id,
      ally_souls: note.ally_souls,
      enemy_souls: note.enemy_souls,
      source_type: note.source_type,
      source_match_id: note.source_match_id,
      notes: note.notes,
    });
  };

  const renderNoteCard = (note: DraftNoteItem, showCategoryPill = false) => (
    <div key={note.id} className="dn-note-card compact">
      <div className="dn-note-main-row">
        <div className="dn-note-matchup">
          {showCategoryPill && (
            <span className="tag tag-gold" style={{ fontWeight: 700 }}>
              {formatCategoryLabel(note.category)}
            </span>
          )}
          {note.ally_lineup.length > 0 && (
            <div className="dn-side-strip ally">
              <span className="dn-side-pill ally">我方</span>
              <LineupAvatars items={note.ally_lineup} onmyoji={note.ally_onmyoji_ref} size={34} />
            </div>
          )}
          {note.ally_lineup.length > 0 && note.enemy_lineup.length > 0 && (
            <span className="dn-vs-badge">VS</span>
          )}
          {note.enemy_lineup.length > 0 && (
            <div className="dn-side-strip enemy">
              <span className="dn-side-pill enemy">敌方</span>
              <LineupAvatars items={note.enemy_lineup} onmyoji={note.enemy_onmyoji_ref} size={34} />
            </div>
          )}
        </div>

        <div style={{ display: "inline-flex", alignItems: "center", gap: 6, flexShrink: 0 }}>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => openEditModal(note)}
            title="编辑阵容"
          >
            <Edit3 size={12} />
          </button>
          <button
            type="button"
            className="btn btn-sm btn-danger"
            onClick={() => handleInstantDeleteNote(note)}
            title="删除该阵容（移入垃圾箱保留 7 天）"
          >
            <Trash2 size={12} />
          </button>
        </div>
      </div>

      {note.notes && <div className="dn-note-body">{note.notes}</div>}
    </div>
  );

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
      <div className="card">
        {/* Top Toolbar */}
        <div className="card-header">
          <div className="card-title">
            <NotebookPen size={16} color="var(--gold)" /> 导图笔记
            <span className="tag" style={{ marginLeft: 4 }}>{items.length} 条</span>
          </div>
          <div style={{ display: "flex", alignItems: "center", flexWrap: "wrap", gap: 8 }}>
            <div className="bs-input-group" style={{ width: 210 }}>
              <Search size={13} className="bs-input-icon" />
              <input
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="搜体系 / 式神 / 备注..."
              />
            </div>
            <div className="dn-view-toggle">
              <button
                type="button"
                className={`btn btn-sm ${viewMode === "mindmap" ? "btn-primary" : ""}`}
                onClick={() => setViewMode("mindmap")}
                title="按对阵体系导图分支展示"
              >
                <GitBranch size={13} /> 导图
              </button>
              <button
                type="button"
                className={`btn btn-sm ${viewMode === "cards" ? "btn-primary" : ""}`}
                onClick={() => setViewMode("cards")}
                title="平铺列表展示"
              >
                <LayoutGrid size={13} /> 列表
              </button>
            </div>
            <button
              type="button"
              className="btn btn-sm"
              disabled={exporting || items.length === 0}
              onClick={handleExportImage}
              title="一键导出当前笔记本导图为高清小体积 JPG 图片"
            >
              <Download size={13} /> {exporting ? "导出中..." : "导出导图"}
            </button>
            <button
              type="button"
              className="btn btn-sm btn-primary"
              onClick={() =>
                setModalInitial({
                  notebook_id: activeNotebook?.id || "",
                  source_type: "manual",
                  category: activeCategory !== "全部" ? activeCategory : "",
                })
              }
            >
              <Plus size={14} /> 添加阵容
            </button>
          </div>
        </div>

        {/* Notebooks Strip */}
        <div className="dn-notebooks-bar">
          <span className="dn-notebooks-label">
            <BookMarked size={13} color="var(--gold)" /> 笔记本
          </span>
          <div className="dn-notebooks-list">
            {notebooks.map((nb) => {
              const isActive = nb.id === activeNotebook?.id;
              if (renamingNbId === nb.id) {
                return (
                  <form
                    key={nb.id}
                    className="dn-nb-inline-form"
                    onSubmit={(e) => {
                      e.preventDefault();
                      handleRenameNotebook(nb.id);
                    }}
                  >
                    <input
                      value={renameDraft}
                      onChange={(e) => setRenameDraft(e.target.value)}
                      autoFocus
                      style={{ width: 120, padding: "2px 6px", fontSize: 12 }}
                    />
                    <button type="submit" className="btn btn-sm btn-primary" style={{ padding: "2px 6px" }}>
                      <Check size={12} />
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm"
                      style={{ padding: "2px 6px" }}
                      onClick={() => setRenamingNbId(null)}
                    >
                      <X size={12} />
                    </button>
                  </form>
                );
              }
              return (
                <div key={nb.id} className={`dn-nb-tab ${isActive ? "active" : ""}`}>
                  <button
                    type="button"
                    className="dn-nb-tab-btn"
                    onClick={() => switchNotebook(nb.id)}
                  >
                    <span>{nb.name}</span>
                    <span className="dn-nb-count">{nb.note_count}</span>
                  </button>
                  {isActive && (
                    <span className="dn-nb-actions">
                      <button
                        type="button"
                        className="dn-nb-icon-btn"
                        title="重命名当前笔记本"
                        onClick={() => {
                          setRenamingNbId(nb.id);
                          setRenameDraft(nb.name);
                        }}
                      >
                        <Edit3 size={11} />
                      </button>
                      <button
                        type="button"
                        className="dn-nb-icon-btn danger"
                        title="删除当前笔记本（需确认，移入垃圾箱保留 7 天）"
                        onClick={() => setConfirmAction({ type: "delete_notebook", notebook: nb })}
                      >
                        <Trash2 size={11} />
                      </button>
                    </span>
                  )}
                </div>
              );
            })}

            {creatingNb ? (
              <form className="dn-nb-inline-form" onSubmit={handleCreateNotebook}>
                <input
                  value={newNbName}
                  onChange={(e) => setNewNbName(e.target.value)}
                  placeholder="新笔记本名称..."
                  autoFocus
                  style={{ width: 130, padding: "2px 7px", fontSize: 12 }}
                />
                <button type="submit" className="btn btn-sm btn-primary" style={{ padding: "2px 7px" }}>
                  <Check size={12} />
                </button>
                <button
                  type="button"
                  className="btn btn-sm"
                  style={{ padding: "2px 6px" }}
                  onClick={() => {
                    setCreatingNb(false);
                    setNewNbName("");
                  }}
                >
                  <X size={12} />
                </button>
              </form>
            ) : (
              <button
                type="button"
                className="dn-nb-add-btn"
                onClick={() => setCreatingNb(true)}
                title="新建一个独立的导图笔记本"
              >
                <FolderPlus size={13} /> 新建笔记本
              </button>
            )}
          </div>
        </div>

        {/* Category Filter Strip (within current notebook) */}
        {categories.length > 0 && (
          <div className="dn-cat-bar">
            <button
              type="button"
              className={`btn btn-sm ${activeCategory === "全部" ? "btn-primary" : ""}`}
              onClick={() => setActiveCategory("全部")}
            >
              全部
            </button>
            {categories.map((cat) => (
              <button
                key={cat}
                type="button"
                className={`btn btn-sm ${activeCategory === cat ? "btn-primary" : ""}`}
                onClick={() => setActiveCategory(cat)}
              >
                {formatCategoryLabel(cat)}
              </button>
            ))}
          </div>
        )}

        {/* Content */}
        {loading && items.length === 0 ? (
          <div style={{ textAlign: "center", color: "var(--text-muted)", padding: 32 }}>加载中...</div>
        ) : items.length === 0 ? (
          <div style={{ textAlign: "center", color: "var(--text-muted)", padding: 34, lineHeight: 1.8 }}>
            <div>当前笔记本「{activeNotebook?.name || "默认笔记本"}」中暂无阵容笔记。</div>
            <div style={{ fontSize: 12.5, marginTop: 4 }}>
              点击右上角「添加阵容」手动配置，或在「对局历史」「战报搜索」中一键加入。
            </div>
          </div>
        ) : viewMode === "mindmap" ? (
          <div className="dn-mindmap">
            {groupedByCategory.map(([cat, list]) => {
              const isCollapsed = Boolean(collapsed[cat]);
              return (
                <div key={cat} className="dn-branch">
                  <button
                    type="button"
                    className="dn-branch-root"
                    onClick={() => setCollapsed((prev) => ({ ...prev, [cat]: !prev[cat] }))}
                  >
                    {isCollapsed ? <ChevronRight size={15} /> : <ChevronDown size={15} />}
                    <GitBranch size={14} color="var(--gold)" />
                    <span className="dn-branch-name">{formatCategoryLabel(cat)}</span>
                    <span className="dn-branch-count">{list.length}</span>
                  </button>
                  {!isCollapsed && (
                    <div className="dn-branch-children">
                      {list.map((note) => (
                        <div key={note.id} className="dn-branch-leaf">
                          <span className="dn-branch-connector" />
                          {renderNoteCard(note, false)}
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
            {items.map((note) => renderNoteCard(note, true))}
          </div>
        )}

        {/* Subtle, inconspicuous Trash Bin button at bottom-right of the notes card */}
        <div style={{ display: "flex", justifyContent: "flex-end", marginTop: 12 }}>
          <button
            type="button"
            onClick={() => setShowTrash(true)}
            title="垃圾箱（已删内容保留 7 天）"
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: 4,
              border: "none",
              background: "transparent",
              color: "var(--text-muted)",
              fontSize: 11,
              padding: "2px 6px",
              borderRadius: 6,
              cursor: "pointer",
              opacity: 0.52,
              transition: "opacity 0.15s",
            }}
            onMouseEnter={(e) => (e.currentTarget.style.opacity = "0.95")}
            onMouseLeave={(e) => (e.currentTarget.style.opacity = "0.52")}
          >
            <Trash2 size={11} /> 垃圾箱
          </button>
        </div>
      </div>

      {/* Add / Edit Lineup Note Modal */}
      {modalInitial !== undefined && (
        <DraftNoteModal
          shikigamiList={shikigamiList}
          notebooks={notebooks}
          existingCategories={categories}
          initial={modalInitial}
          onSaved={(saved) => {
            setModalInitial(undefined);
            if (saved.notebook_id && saved.notebook_id !== activeNotebookId) {
              switchNotebook(saved.notebook_id);
            }
            load();
          }}
          onClose={() => setModalInitial(undefined)}
        />
      )}

      {/* Confirm Modal for Notebook / Category / Empty Trash Delete */}
      {confirmAction && (
        <div className="modal-backdrop" onClick={() => setConfirmAction(null)}>
          <div className="modal-panel" style={{ maxWidth: 420 }} onClick={(e) => e.stopPropagation()}>
            <div className="card-header">
              <div className="card-title">
                <AlertTriangle size={16} color="var(--crimson)" />{" "}
                {confirmAction.type === "delete_notebook" ? "确认删除笔记本" : "确认清空垃圾箱"}
              </div>
              <button type="button" className="btn btn-sm" onClick={() => setConfirmAction(null)}>
                <X size={14} />
              </button>
            </div>
            <div style={{ fontSize: 13, lineHeight: 1.7, color: "var(--text-secondary)", marginBottom: 16 }}>
              {confirmAction.type === "delete_notebook" ? (
                <>
                  确定要删除笔记本 <strong>「{confirmAction.notebook.name}」</strong>
                  {confirmAction.notebook.note_count > 0
                    ? ` 及其中的 ${confirmAction.notebook.note_count} 条阵容`
                    : ""}
                  吗？删除后将移入垃圾箱，最多保留 <strong>7 天</strong>，可随时找回。
                </>
              ) : (
                <>确定要彻底清空垃圾箱中的所有已删除笔记本和阵容吗？清空后将无法恢复。</>
              )}
            </div>
            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
              <button type="button" className="btn btn-sm" onClick={() => setConfirmAction(null)}>
                取消
              </button>
              <button type="button" className="btn btn-sm btn-danger" onClick={handleConfirmExecute}>
                <Trash2 size={13} /> 确认删除
              </button>
            </div>
          </div>
        </div>
      )}

      {/* 7-Day Trash Bin Modal */}
      {showTrash && (
        <div className="modal-backdrop" onClick={() => setShowTrash(false)}>
          <div className="modal-panel" style={{ maxWidth: 760 }} onClick={(e) => e.stopPropagation()}>
            <div className="card-header">
              <div className="card-title">
                <Trash2 size={16} color="var(--gold)" /> 垃圾箱（已删内容保留 7 天）
              </div>
              <div style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
                {((trashData?.deleted_notebooks?.length || 0) > 0 ||
                  (trashData?.deleted_notes?.length || 0) > 0) && (
                  <button
                    type="button"
                    className="btn btn-sm btn-danger"
                    onClick={() => setConfirmAction({ type: "empty_trash" })}
                  >
                    清空垃圾箱
                  </button>
                )}
                <button type="button" className="btn btn-sm" onClick={() => setShowTrash(false)}>
                  <X size={15} />
                </button>
              </div>
            </div>

            {trashLoading ? (
              <div style={{ textAlign: "center", color: "var(--text-muted)", padding: 28 }}>加载中...</div>
            ) : (trashData?.deleted_notebooks?.length || 0) === 0 &&
              (trashData?.deleted_notes?.length || 0) === 0 ? (
              <div style={{ textAlign: "center", color: "var(--text-muted)", padding: 32 }}>
                垃圾箱为空。删除的笔记本或阵容会在此保留最多 7 天。
              </div>
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
                {(trashData?.deleted_notebooks?.length || 0) > 0 && (
                  <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                    <div style={{ fontSize: 12, fontWeight: 600, color: "var(--text-muted)" }}>
                      已删除的笔记本（恢复将同时恢复其内阵容）
                    </div>
                    {trashData!.deleted_notebooks.map((nb) => (
                      <div key={nb.id} className="dn-trash-row">
                        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                          <BookMarked size={14} color="var(--gold)" />
                          <strong>{nb.name}</strong>
                          <span className="tag">{nb.note_count} 条阵容</span>
                          <span className="tag tag-amber">剩余 {nb.days_left ?? 7} 天</span>
                        </div>
                        <div style={{ display: "inline-flex", gap: 6 }}>
                          <button
                            type="button"
                            className="btn btn-sm btn-primary"
                            onClick={async () => {
                              await api.restoreTrashedNotebook(nb.id);
                              await loadTrash();
                              await load();
                            }}
                          >
                            <RotateCcw size={12} /> 恢复笔记本
                          </button>
                          <button
                            type="button"
                            className="btn btn-sm btn-danger"
                            onClick={async () => {
                              await api.permanentlyDeleteTrashedNotebook(nb.id);
                              await loadTrash();
                              await load();
                            }}
                          >
                            彻底删除
                          </button>
                        </div>
                      </div>
                    ))}
                  </div>
                )}

                {(trashData?.deleted_notes?.length || 0) > 0 && (
                  <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                    <div style={{ fontSize: 12, fontWeight: 600, color: "var(--text-muted)" }}>
                      已删除的阵容（{trashData!.deleted_notes.length} 条）
                    </div>
                    {trashData!.deleted_notes.map((note) => (
                      <div key={note.id} className="dn-trash-row column">
                        <div className="dn-note-main-row" style={{ width: "100%" }}>
                          <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                            <span className="tag">{note.notebook_name}</span>
                            <span className="tag tag-gold">{formatCategoryLabel(note.category)}</span>
                            <span className="tag tag-amber">剩余 {note.days_left ?? 7} 天</span>
                          </div>
                          <div style={{ display: "inline-flex", gap: 6 }}>
                            <button
                              type="button"
                              className="btn btn-sm btn-primary"
                              onClick={async () => {
                                await api.restoreTrashedNote(note.id);
                                await loadTrash();
                                await load();
                              }}
                            >
                              <RotateCcw size={12} /> 恢复
                            </button>
                            <button
                              type="button"
                              className="btn btn-sm btn-danger"
                              onClick={async () => {
                                await api.permanentlyDeleteTrashedNote(note.id);
                                await loadTrash();
                                await load();
                              }}
                            >
                              彻底删除
                            </button>
                          </div>
                        </div>
                        <div className="dn-note-matchup">
                          {note.ally_lineup.length > 0 && (
                            <div className="dn-side-strip ally">
                              <span className="dn-side-pill ally">我方</span>
                              <LineupAvatars items={note.ally_lineup} onmyoji={note.ally_onmyoji_ref} size={30} />
                            </div>
                          )}
                          {note.ally_lineup.length > 0 && note.enemy_lineup.length > 0 && (
                            <span className="dn-vs-badge">VS</span>
                          )}
                          {note.enemy_lineup.length > 0 && (
                            <div className="dn-side-strip enemy">
                              <span className="dn-side-pill enemy">敌方</span>
                              <LineupAvatars items={note.enemy_lineup} onmyoji={note.enemy_onmyoji_ref} size={30} />
                            </div>
                          )}
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
};
