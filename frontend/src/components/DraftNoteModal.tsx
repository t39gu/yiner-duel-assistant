import React, { useEffect, useMemo, useState } from "react";
import { NotebookPen, Plus, Save, X } from "lucide-react";
import { api } from "../api/client";
import { ShikigamiAvatar } from "./ShikigamiAvatar";
import { ShikigamiPickerModal } from "./ShikigamiPickerModal";
import type { DraftNotebookItem, DraftNoteItem, MatchItem, Shikigami } from "../types";

export interface DraftNoteInitial {
  id?: string;
  notebook_id?: string;
  category?: string;
  ally_lineup?: string[];
  enemy_lineup?: string[];
  ally_onmyoji_id?: string;
  enemy_onmyoji_id?: string;
  ally_souls?: string[];
  enemy_souls?: string[];
  source_type?: "manual" | "history" | "battle_search";
  source_match_id?: string;
  notes?: string;
}

interface Props {
  shikigamiList: Shikigami[];
  notebooks?: DraftNotebookItem[];
  existingCategories?: string[];
  initial?: DraftNoteInitial | null;
  onSaved: (note: DraftNoteItem) => void;
  onClose: () => void;
}

type PickerTarget =
  | { kind: "ally_pick" }
  | { kind: "enemy_pick" }
  | { kind: "ally_onmyoji" }
  | { kind: "enemy_onmyoji" }
  | null;

const PRESET_ARCHETYPES = ["禅吞", "思祸", "挖土", "离封", "葛叶", "坐地", "先手"];
const ACTIVE_NOTEBOOK_KEY = "yiner_active_notebook_id";

function getRememberedNotebookId(): string {
  try {
    return localStorage.getItem(ACTIVE_NOTEBOOK_KEY) || "";
  } catch {
    return "";
  }
}

export function buildDraftInitialFromMatch(
  m: MatchItem,
  sourceType: "history" | "battle_search"
): DraftNoteInitial {
  return {
    notebook_id: getRememberedNotebookId(),
    category: "",
    ally_lineup: (m.ally_lineup || []).map((s) => s.id).slice(0, 5),
    enemy_lineup: (m.enemy_lineup || []).map((s) => s.id).slice(0, 5),
    ally_onmyoji_id: m.ally_onmyoji_ref?.id || "",
    enemy_onmyoji_id: m.enemy_onmyoji_ref?.id || "",
    ally_souls: (m.ally_lineup || []).map((s) => s.soul || "").slice(0, 5),
    enemy_souls: (m.enemy_lineup || []).map((s) => s.soul || "").slice(0, 5),
    source_type: sourceType,
    source_match_id: m.id,
    notes: "",
  };
}

export const DraftNoteModal: React.FC<Props> = ({
  shikigamiList,
  notebooks: propNotebooks,
  existingCategories = [],
  initial,
  onSaved,
  onClose,
}) => {
  const isEditing = Boolean(initial?.id);
  const [notebooks, setNotebooks] = useState<DraftNotebookItem[]>(propNotebooks || []);
  const [notebookId, setNotebookId] = useState(
    initial?.notebook_id || propNotebooks?.[0]?.id || getRememberedNotebookId()
  );
  const [category, setCategory] = useState(initial?.category || "");
  const [allyIds, setAllyIds] = useState<string[]>(initial?.ally_lineup || []);
  const [enemyIds, setEnemyIds] = useState<string[]>(initial?.enemy_lineup || []);
  const [allySouls, setAllySouls] = useState<string[]>(initial?.ally_souls || []);
  const [enemySouls, setEnemySouls] = useState<string[]>(initial?.enemy_souls || []);
  const [allyOnmyojiId, setAllyOnmyojiId] = useState(initial?.ally_onmyoji_id || "");
  const [enemyOnmyojiId, setEnemyOnmyojiId] = useState(initial?.enemy_onmyoji_id || "");
  const [notes, setNotes] = useState(initial?.notes || "");
  const [picker, setPicker] = useState<PickerTarget>(null);
  const [saving, setSaving] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    if (propNotebooks && propNotebooks.length > 0) {
      setNotebooks(propNotebooks);
      if (!notebookId || !propNotebooks.some((b) => b.id === notebookId)) {
        setNotebookId(propNotebooks[0].id);
      }
      return;
    }
    api
      .listDraftNotebooks()
      .then((res) => {
        const list = res.notebooks || [];
        setNotebooks(list);
        if (list.length > 0) {
          setNotebookId((prev) => (prev && list.some((b) => b.id === prev) ? prev : list[0].id));
        }
      })
      .catch(() => {});
  }, [propNotebooks]);

  const nameMap = useMemo(
    () => Object.fromEntries(shikigamiList.map((s) => [s.id, s])),
    [shikigamiList]
  );

  const hotShikigamiList = useMemo(
    () =>
      [...shikigamiList].sort(
        (a, b) =>
          (b.popularity_count ?? 0) - (a.popularity_count ?? 0) ||
          (b.release_order ?? 0) - (a.release_order ?? 0)
      ),
    [shikigamiList]
  );

  const categoryChoices = useMemo(() => {
    const merged = [...PRESET_ARCHETYPES];
    for (const c of existingCategories) {
      if (c && c !== "默认分组" && c !== "未分类" && !merged.includes(c)) merged.push(c);
    }
    return merged;
  }, [existingCategories]);

  const handlePick = (sid: string | null) => {
    if (!picker) return;
    if (picker.kind === "ally_pick" && sid) {
      if (allyIds.length < 5 && !allyIds.includes(sid)) {
        setAllyIds((prev) => [...prev, sid]);
        setAllySouls((prev) => [...prev, ""]);
      }
    } else if (picker.kind === "enemy_pick" && sid) {
      if (enemyIds.length < 5 && !enemyIds.includes(sid)) {
        setEnemyIds((prev) => [...prev, sid]);
        setEnemySouls((prev) => [...prev, ""]);
      }
    } else if (picker.kind === "ally_onmyoji") {
      setAllyOnmyojiId(sid || "");
    } else if (picker.kind === "enemy_onmyoji") {
      setEnemyOnmyojiId(sid || "");
    }
    setPicker(null);
  };

  const removeAlly = (idx: number) => {
    setAllyIds((prev) => prev.filter((_, i) => i !== idx));
    setAllySouls((prev) => prev.filter((_, i) => i !== idx));
  };

  const removeEnemy = (idx: number) => {
    setEnemyIds((prev) => prev.filter((_, i) => i !== idx));
    setEnemySouls((prev) => prev.filter((_, i) => i !== idx));
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (allyIds.length === 0 && enemyIds.length === 0) {
      setErr("请至少选择一个我方或敌方式神");
      return;
    }
    const cleanCat = category.trim() || "未分类";
    setSaving(true);
    setErr(null);

    try {
      const payload = {
        notebook_id: notebookId || undefined,
        title: cleanCat,
        category: cleanCat,
        tags: [],
        ally_lineup: allyIds,
        enemy_lineup: enemyIds,
        ally_onmyoji_id: allyOnmyojiId,
        enemy_onmyoji_id: enemyOnmyojiId,
        ally_ban_id: "",
        enemy_ban_id: "",
        ally_souls: allyIds.map((_, i) => (allySouls[i] || "").trim()),
        enemy_souls: enemyIds.map((_, i) => (enemySouls[i] || "").trim()),
        result: "unknown",
        source_type: initial?.source_type || "manual",
        source_match_id: initial?.source_match_id || "",
        notes: notes.trim(),
      };
      const saved =
        isEditing && initial?.id
          ? await api.updateDraftNote(initial.id, payload)
          : await api.createDraftNote(payload);
      if (saved.notebook_id) {
        try {
          localStorage.setItem(ACTIVE_NOTEBOOK_KEY, saved.notebook_id);
        } catch {
          /* ignore */
        }
      }
      onSaved(saved);
    } catch (e: any) {
      setErr(e?.message || "保存失败");
    } finally {
      setSaving(false);
    }
  };

  const renderSideRow = (
    side: "ally" | "enemy",
    label: string,
    accent: string,
    ids: string[],
    onmyojiId: string,
    onRemove: (idx: number) => void
  ) => {
    const onmyoji = onmyojiId ? nameMap[onmyojiId] : null;
    return (
      <div className={`dn-simple-side ${side}`}>
        <div className="dn-simple-side-head">
          <span className={`dn-side-pill ${side}`}>{label}</span>
          <span style={{ fontSize: 11.5, color: "var(--text-muted)" }}>
            已选 {ids.length}/5 式神
          </span>
        </div>
        <div className="dn-simple-row">
          <div className="dn-simple-avatars">
            {ids.map((sid, idx) => {
              const sh = nameMap[sid];
              return (
                <div
                  key={`${side}-${sid}-${idx}`}
                  className="dn-simple-slot"
                  title={`${sh?.name || sid}（点击移除）`}
                  onClick={() => onRemove(idx)}
                >
                  <div className="bs-avatar-chip" style={{ borderColor: accent }}>
                    <ShikigamiAvatar
                      shikigamiId={sid}
                      name={sh?.name || sid}
                      colorHex={sh?.color_hex || accent}
                      hasAvatar={Boolean(sh?.has_icon_template)}
                      size={36}
                    />
                    <span className="bs-avatar-chip-x">
                      <X size={9} />
                    </span>
                  </div>
                  <span className="dn-slot-name">{sh?.name || sid}</span>
                </div>
              );
            })}
            {ids.length < 5 && (
              <button
                type="button"
                className="dn-simple-add-btn"
                style={{ borderColor: accent, color: accent }}
                onClick={() => setPicker({ kind: side === "ally" ? "ally_pick" : "enemy_pick" })}
                title={`添加${label}式神`}
              >
                <Plus size={16} />
              </button>
            )}
          </div>

          <span className="dn-simple-divider" />

          <div
            className="dn-simple-slot"
            title={onmyoji ? `阴阳师：${onmyoji.name}（点击更换）` : "点击选择阴阳师"}
            onClick={() => setPicker({ kind: side === "ally" ? "ally_onmyoji" : "enemy_onmyoji" })}
            style={{ cursor: "pointer" }}
          >
            {onmyoji ? (
              <div className="bs-avatar-chip" style={{ borderColor: "var(--gold)" }}>
                <ShikigamiAvatar
                  shikigamiId={onmyoji.id}
                  name={onmyoji.name}
                  colorHex="#e5b96c"
                  hasAvatar={Boolean(onmyoji.has_icon_template)}
                  size={36}
                />
              </div>
            ) : (
              <button
                type="button"
                className="dn-simple-add-btn"
                style={{ borderColor: "var(--gold)", color: "var(--gold)" }}
              >
                <Plus size={15} />
              </button>
            )}
            <span className="dn-slot-name" style={{ color: onmyoji ? "var(--gold)" : "var(--text-muted)" }}>
              {onmyoji ? onmyoji.name : "阴阳师"}
            </span>
          </div>
        </div>
      </div>
    );
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-panel" style={{ maxWidth: 560 }} onClick={(e) => e.stopPropagation()}>
        <div className="card-header">
          <div className="card-title">
            <NotebookPen size={16} color="var(--gold)" />{" "}
            {isEditing ? "编辑导图笔记" : "添加到导图笔记"}
          </div>
          <button type="button" className="btn btn-sm" onClick={onClose}>
            <X size={15} />
          </button>
        </div>

        <form onSubmit={handleSubmit} style={{ display: "flex", flexDirection: "column", gap: 12 }}>
          <div style={{ display: "grid", gridTemplateColumns: notebooks.length > 0 ? "0.95fr 1.25fr" : "1fr", gap: 10 }}>
            {notebooks.length > 0 && (
              <div className="form-field" style={{ marginBottom: 0 }}>
                <label className="form-label">所属笔记本</label>
                <select value={notebookId} onChange={(e) => setNotebookId(e.target.value)}>
                  {notebooks.map((nb) => (
                    <option key={nb.id} value={nb.id}>
                      {nb.name}
                    </option>
                  ))}
                </select>
              </div>
            )}
            <div className="form-field" style={{ marginBottom: 0 }}>
              <label className="form-label">对阵体系分类（如：禅吞 / 思祸 / 挖土）</label>
              <input
                value={category}
                onChange={(e) => setCategory(e.target.value)}
                placeholder="输入体系名或点下方快捷选择"
                autoFocus
              />
            </div>
          </div>

          <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginTop: -4 }}>
            {categoryChoices.map((c) => (
              <button
                key={c}
                type="button"
                className={`btn btn-sm ${category === c ? "btn-primary" : ""}`}
                style={{ padding: "2px 9px", fontSize: 11.5 }}
                onClick={() => setCategory(c)}
              >
                打{c.startsWith("打") ? c.slice(1) : c}
              </button>
            ))}
          </div>

          {renderSideRow("ally", "我方阵容", "#38bdf8", allyIds, allyOnmyojiId, removeAlly)}
          {renderSideRow("enemy", "敌方阵容", "#fb7185", enemyIds, enemyOnmyojiId, removeEnemy)}

          <div className="form-field" style={{ marginBottom: 0 }}>
            <label className="form-label">备注（选填）</label>
            <input
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
              placeholder="简短记录配速或翻牌要点（可留空）..."
            />
          </div>

          {err && (
            <div className="alert alert-danger" style={{ padding: "6px 10px", fontSize: 12 }}>
              {err}
            </div>
          )}

          <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, marginTop: 2 }}>
            <button type="button" className="btn btn-sm" onClick={onClose}>
              取消
            </button>
            <button type="submit" className="btn btn-sm btn-primary" disabled={saving}>
              <Save size={13} /> {saving ? "保存中..." : "保存"}
            </button>
          </div>
        </form>

        {picker && (
          <ShikigamiPickerModal
            title={
              picker.kind === "ally_pick"
                ? "选择我方式神（按热门排序）"
                : picker.kind === "enemy_pick"
                ? "选择敌方式神（按热门排序）"
                : picker.kind === "ally_onmyoji"
                ? "选择我方阴阳师"
                : "选择敌方阴阳师"
            }
            shikigamiList={hotShikigamiList}
            onmyojiOnly={picker.kind === "ally_onmyoji" || picker.kind === "enemy_onmyoji"}
            hideClear={picker.kind === "ally_pick" || picker.kind === "enemy_pick"}
            selectedIds={
              picker.kind === "ally_pick"
                ? allyIds
                : picker.kind === "enemy_pick"
                ? enemyIds
                : picker.kind === "ally_onmyoji" && allyOnmyojiId
                ? [allyOnmyojiId]
                : picker.kind === "enemy_onmyoji" && enemyOnmyojiId
                ? [enemyOnmyojiId]
                : []
            }
            onSelect={handlePick}
            onClose={() => setPicker(null)}
          />
        )}
      </div>
    </div>
  );
};
