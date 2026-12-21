import React, { useCallback, useEffect, useState } from "react";
import { ExternalLink, Plus, Trash2, Video } from "lucide-react";
import { api } from "../api/client";
import { ShikigamiAvatar } from "../components/ShikigamiAvatar";
import type { Shikigami, VideoReportItem } from "../types";

interface Props {
  shikigamiList: Shikigami[];
}

export const VideoReportsPage: React.FC<Props> = ({ shikigamiList }) => {
  const [videos, setVideos] = useState<VideoReportItem[]>([]);
  const [query, setQuery] = useState("");
  const [shFilter, setShFilter] = useState("");
  const [showAdd, setShowAdd] = useState(false);

  const [title, setTitle] = useState("");
  const [url, setUrl] = useState("");
  const [platform, setPlatform] = useState("B站");
  const [author, setAuthor] = useState("");
  const [tagsText, setTagsText] = useState("名士, 翻牌教学");
  const [selectedSh, setSelectedSh] = useState<string[]>([]);
  const [notes, setNotes] = useState("");

  const load = useCallback(async () => {
    const res = await api.listVideos(query || undefined, shFilter || undefined);
    setVideos(res);
  }, [query, shFilter]);

  useEffect(() => {
    load();
  }, [load]);

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!title.trim() || !url.trim()) return;
    await api.createVideo({
      title,
      url,
      platform,
      author,
      tags: tagsText.split(/[,，]/).map((s) => s.trim()).filter(Boolean),
      shikigami_ids: selectedSh,
      notes,
    });
    setTitle("");
    setUrl("");
    setAuthor("");
    setNotes("");
    setSelectedSh([]);
    setShowAdd(false);
    load();
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
      <div className="card">
        <div className="card-header">
          <div className="card-title">
            <Video size={16} color="var(--gold)" /> 视频战报库
          </div>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="搜索标题 / 作者 / 标签..."
              style={{ width: 200 }}
            />
            <select value={shFilter} onChange={(e) => setShFilter(e.target.value)}>
              <option value="">按式神筛选</option>
              {shikigamiList
                .filter((s) => s.rarity !== "ONMYOJI")
                .map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.name}
                  </option>
                ))}
            </select>
            <button className="btn btn-primary btn-sm" onClick={() => setShowAdd(!showAdd)}>
              <Plus size={14} /> 收藏视频战报
            </button>
          </div>
        </div>

        {showAdd && (
          <form
            onSubmit={handleCreate}
            style={{
              padding: 14,
              borderRadius: 10,
              background: "var(--bg-surface)",
              border: "1px solid var(--border-strong)",
              marginBottom: 14,
            }}
          >
            <div className="grid-2">
              <div className="form-field">
                <label className="form-label">标题 *</label>
                <input required value={title} onChange={(e) => setTitle(e.target.value)} placeholder="如：Ban禅镜内战五手变阵拆解" />
              </div>
              <div className="form-field">
                <label className="form-label">视频链接 *</label>
                <input required value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://www.bilibili.com/video/..." />
              </div>
            </div>
            <div className="grid-3">
              <div className="form-field">
                <label className="form-label">平台</label>
                <select value={platform} onChange={(e) => setPlatform(e.target.value)}>
                  <option value="B站">B站</option>
                  <option value="网易大神">网易大神</option>
                  <option value="抖音">抖音</option>
                  <option value="其他">其他</option>
                </select>
              </div>
              <div className="form-field">
                <label className="form-label">UP主 / 作者</label>
                <input value={author} onChange={(e) => setAuthor(e.target.value)} />
              </div>
              <div className="form-field">
                <label className="form-label">标签（逗号分隔）</label>
                <input value={tagsText} onChange={(e) => setTagsText(e.target.value)} />
              </div>
            </div>
            <div className="form-field">
              <label className="form-label">关联式神（点击添加）</label>
              <select
                value=""
                onChange={(e) => {
                  if (e.target.value && !selectedSh.includes(e.target.value)) {
                    setSelectedSh([...selectedSh, e.target.value]);
                  }
                }}
              >
                <option value="">+ 选择核心式神</option>
                {shikigamiList.filter((s) => s.rarity !== "ONMYOJI").map((s) => (
                  <option key={s.id} value={s.id}>{s.name}</option>
                ))}
              </select>
              <div className="chip-list" style={{ marginTop: 6 }}>
                {selectedSh.map((sid) => {
                  const info = shikigamiList.find((x) => x.id === sid);
                  return (
                    <span key={sid} className="tag tag-gold" onClick={() => setSelectedSh(selectedSh.filter((x) => x !== sid))}>
                      {info?.name || sid} ×
                    </span>
                  );
                })}
              </div>
            </div>
            <div className="form-field">
              <label className="form-label">复盘笔记</label>
              <textarea rows={2} value={notes} onChange={(e) => setNotes(e.target.value)} />
            </div>
            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
              <button type="button" className="btn btn-sm" onClick={() => setShowAdd(false)}>取消</button>
              <button type="submit" className="btn btn-sm btn-primary">保存视频战报</button>
            </div>
          </form>
        )}

        <div className="grid-2">
          {videos.map((v) => (
            <div
              key={v.id}
              style={{
                padding: 14,
                borderRadius: 10,
                background: "var(--bg-surface)",
                border: "1px solid var(--border)",
                display: "flex",
                flexDirection: "column",
                gap: 8,
              }}
            >
              <div style={{ display: "flex", justifyContent: "space-between", gap: 8 }}>
                <a href={v.url} target="_blank" rel="noreferrer" style={{ fontWeight: 600, fontSize: 14 }}>
                  {v.title} <ExternalLink size={12} style={{ display: "inline", marginLeft: 4 }} />
                </a>
                <button
                  className="btn btn-sm btn-danger"
                  onClick={async () => {
                    await api.deleteVideo(v.id);
                    load();
                  }}
                >
                  <Trash2 size={12} />
                </button>
              </div>
              <div style={{ display: "flex", gap: 6, flexWrap: "wrap", fontSize: 12 }}>
                <span className="tag tag-blue">{v.platform}</span>
                {v.author && <span className="tag">{v.author}</span>}
                <span className="tag">{v.rank_tier}</span>
                {v.tags.map((t) => (
                  <span key={t} className="tag tag-gold">{t}</span>
                ))}
              </div>
              <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                {v.shikigami.map((s) => (
                  <ShikigamiAvatar
                    key={s.id}
                    shikigamiId={s.id}
                    name={s.name}
                    colorHex={s.color_hex}
                    hasAvatar
                    size={30}
                    title={s.name}
                  />
                ))}
              </div>
              {v.notes && <div style={{ fontSize: 12.5, color: "var(--text-secondary)" }}>{v.notes}</div>}
            </div>
          ))}
        </div>
      </div>
    </div>
  );
};
