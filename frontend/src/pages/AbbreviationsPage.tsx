import React, { useCallback, useEffect, useMemo, useState } from "react";
import { BookOpen, Check, Edit3, Image as ImageIcon, Pause, Upload } from "lucide-react";
import { api } from "../api/client";
import { ShikigamiAvatar } from "../components/ShikigamiAvatar";
import type { AvatarSyncStatus, Shikigami } from "../types";

interface Props {
  shikigamiList: Shikigami[];
  onRefreshCatalog: () => Promise<void>;
  isAdmin: boolean;
}

const RARITY_TABS: Array<{ id: string; label: string }> = [
  { id: "全部", label: "全部" },
  { id: "UR", label: "UR" },
  { id: "SP", label: "SP" },
  { id: "SSR", label: "SSR" },
  { id: "SR", label: "SR" },
  { id: "R", label: "R" },
  { id: "N", label: "N" },
  { id: "ONMYOJI", label: "阴阳师" },
];

function rarityTagClass(rarity: string): string {
  switch (rarity) {
    case "UR":
      return "tag tag-red";
    case "SP":
      return "tag tag-red";
    case "SSR":
      return "tag tag-gold";
    case "SR":
      return "tag tag-blue";
    case "R":
      return "tag tag-green";
    default:
      return "tag";
  }
}

export const AbbreviationsPage: React.FC<Props> = ({ shikigamiList, onRefreshCatalog, isAdmin }) => {
  const [query, setQuery] = useState("");
  const [rarity, setRarity] = useState("全部");
  const [editingId, setEditingId] = useState<string | null>(null);
  const [aliasDraft, setAliasDraft] = useState("");
  const [rarityDraft, setRarityDraft] = useState("SSR");
  const [avatarStatus, setAvatarStatus] = useState<AvatarSyncStatus | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const refreshAvatarStatus = useCallback(async () => {
    try {
      const av = await api.getAvatarSyncStatus();
      setAvatarStatus(av);
      if (!av.running) {
        await onRefreshCatalog();
      }
    } catch {
      /* ignore */
    }
  }, [onRefreshCatalog]);

  useEffect(() => {
    api.getAvatarSyncStatus().then(setAvatarStatus).catch(() => {});
  }, []);

  useEffect(() => {
    if (!avatarStatus?.running) return;
    const t = window.setInterval(refreshAvatarStatus, 2500);
    return () => window.clearInterval(t);
  }, [avatarStatus?.running, refreshAvatarStatus]);

  const counts = useMemo(() => {
    const map: Record<string, number> = { 全部: shikigamiList.length };
    for (const s of shikigamiList) {
      map[s.rarity] = (map[s.rarity] || 0) + 1;
    }
    return map;
  }, [shikigamiList]);

  const filtered = useMemo(() => {
    const ql = query.trim().toLowerCase();
    return shikigamiList.filter((s) => {
      if (rarity !== "全部" && s.rarity !== rarity) return false;
      if (!ql) return true;
      return (
        s.name.toLowerCase().includes(ql) ||
        (s.pinyin_initials || "").toLowerCase().includes(ql) ||
        s.role.toLowerCase().includes(ql) ||
        s.aliases.some((a) => a.toLowerCase().includes(ql))
      );
    });
  }, [shikigamiList, query, rarity]);

  const handleUpdateCatalog = async () => {
    setErr(null);
    setMsg(null);
    try {
      const instRes = await api.listMumuInstances().catch(() => ({ instances: [] }));
      const list = instRes.instances || [];
      const dashenInst = list.find((x) => x.app_label === "网易大神") || list[0];
      const targetPort = dashenInst ? dashenInst.port : 16384;
      const res = await api.startAvatarSync({
        port: targetPort,
        mode: "full",
        overwrite: false,
      });
      setMsg(`更新式神录已启动（自动跳过已有头像，任务 ${res.run_id}）`);
      const av = await api.getAvatarSyncStatus();
      setAvatarStatus(av);
    } catch (e: any) {
      setErr(e.message || "无法启动更新式神录");
    }
  };

  const saveEdit = async (id: string) => {
    const aliases = aliasDraft
      .split(/[,，、\s]+/)
      .map((x) => x.trim())
      .filter(Boolean);
    await api.updateShikigami(id, { aliases, rarity: rarityDraft });
    setEditingId(null);
    setMsg("式神稀有度与简称已更新。");
    await onRefreshCatalog();
  };

  const handleUploadIcon = async (id: string, file: File) => {
    await api.uploadShikigamiIcon(id, file);
    setMsg(`已为 ${id} 上传识别图标模板。`);
    await onRefreshCatalog();
  };

  const colCount = isAdmin ? 5 : 3;

  return (
    <div className="card">
      <div className="card-header">
        <div className="card-title">
          <BookOpen size={16} color="var(--gold)" /> 式神录
        </div>
        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="搜名字 / 拼音首字母 / 简称（如 hkl / fyj / 禅镜）..."
            style={{ width: 290 }}
          />
          {isAdmin &&
            (!avatarStatus?.running ? (
              <button
                className="btn btn-sm btn-primary"
                onClick={handleUpdateCatalog}
                title="从网易大神更新式神录与头像（永久保留已有头像）"
              >
                <ImageIcon size={13} /> 更新式神录
              </button>
            ) : (
              <button
                className="btn btn-sm btn-danger"
                onClick={async () => {
                  await api.stopAvatarSync();
                  refreshAvatarStatus();
                }}
              >
                <Pause size={13} /> 停止更新
              </button>
            ))}
        </div>
      </div>

      {/* Dashen-style horizontal rarity classification tabs: 全部 | UR | SP | SSR | SR | R | N | 阴阳师 */}
      <div
        style={{
          display: "flex",
          flexWrap: "wrap",
          gap: 6,
          padding: "8px 10px",
          marginBottom: 14,
          borderRadius: 10,
          background: "var(--bg-surface)",
          border: "1px solid var(--border)",
        }}
      >
        {RARITY_TABS.map((t) => {
          const active = rarity === t.id;
          const cnt = counts[t.id] || 0;
          return (
            <button
              key={t.id}
              onClick={() => setRarity(t.id)}
              className={`btn btn-sm ${active ? "btn-primary" : ""}`}
              style={{ minWidth: 68 }}
            >
              <span>{t.label}</span>
              <span style={{ opacity: 0.78, fontSize: 11 }}>({cnt})</span>
            </button>
          );
        })}
      </div>

      {avatarStatus?.running && (
        <div className="alert alert-info" style={{ marginBottom: 10 }}>
          正在更新式神录：{avatarStatus.progress}
        </div>
      )}
      {msg && <div className="alert alert-success">{msg}</div>}
      {err && <div className="alert alert-danger">{err}</div>}

      <div style={{ overflowX: "auto" }}>
        <table className="data-table">
          <thead>
            <tr>
              <th>式神</th>
              <th>稀有度 / 定位</th>
              <th>常用简称</th>
              {isAdmin && <th>识别模板</th>}
              {isAdmin && <th>编辑</th>}
            </tr>
          </thead>
          <tbody>
            {filtered.length === 0 ? (
              <tr>
                <td colSpan={colCount} style={{ textAlign: "center", color: "var(--text-muted)", padding: 28 }}>
                  当前分类「{rarity}」下暂无匹配式神
                </td>
              </tr>
            ) : (
              filtered.map((s) => (
                <tr key={s.id}>
                  <td>
                    <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                      <ShikigamiAvatar
                        shikigamiId={s.id}
                        name={s.name}
                        colorHex={s.color_hex}
                        hasAvatar={s.has_icon_template}
                        size={30}
                      />
                      <strong>{s.name}</strong>
                    </div>
                  </td>
                  <td>
                    {isAdmin && editingId === s.id ? (
                      <select
                        value={rarityDraft}
                        onChange={(e) => setRarityDraft(e.target.value)}
                        style={{ padding: "3px 6px" }}
                      >
                        <option value="UR">UR</option>
                        <option value="SP">SP</option>
                        <option value="SSR">SSR</option>
                        <option value="SR">SR</option>
                        <option value="R">R</option>
                        <option value="N">N</option>
                        <option value="ONMYOJI">阴阳师</option>
                      </select>
                    ) : (
                      <>
                        <span className={rarityTagClass(s.rarity)}>
                          {s.rarity === "ONMYOJI" ? "阴阳师" : s.rarity}
                        </span>{" "}
                        <span style={{ fontSize: 12, color: "var(--text-secondary)" }}>{s.role}</span>
                      </>
                    )}
                  </td>
                  <td>
                    {isAdmin && editingId === s.id ? (
                      <div style={{ display: "flex", gap: 6 }}>
                        <input
                          value={aliasDraft}
                          onChange={(e) => setAliasDraft(e.target.value)}
                          style={{ flex: 1, minWidth: 180 }}
                        />
                        <button className="btn btn-sm btn-primary" onClick={() => saveEdit(s.id)}>
                          <Check size={13} />
                        </button>
                      </div>
                    ) : (
                      <div className="chip-list">
                        {s.aliases.map((a) => (
                          <span key={a} className="tag">
                            {a}
                          </span>
                        ))}
                      </div>
                    )}
                  </td>
                  {isAdmin && (
                    <td>
                      <label className="btn btn-sm" style={{ cursor: "pointer" }}>
                        <Upload size={12} /> {s.has_icon_template ? "已校准" : "上传"}
                        <input
                          type="file"
                          accept="image/*"
                          style={{ display: "none" }}
                          onChange={(e) => {
                            const f = e.target.files?.[0];
                            if (f) handleUploadIcon(s.id, f);
                          }}
                        />
                      </label>
                    </td>
                  )}
                  {isAdmin && (
                    <td>
                      <button
                        className="btn btn-sm"
                        onClick={() => {
                          setEditingId(s.id);
                          setAliasDraft(s.aliases.join(", "));
                          setRarityDraft(s.rarity);
                        }}
                      >
                        <Edit3 size={12} />
                      </button>
                    </td>
                  )}
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
};
