import React, { useMemo, useState } from "react";
import { Search, X } from "lucide-react";
import { ShikigamiAvatar } from "./ShikigamiAvatar";
import type { Shikigami } from "../types";

interface Props {
  title: string;
  shikigamiList: Shikigami[];
  onmyojiOnly?: boolean;
  hideClear?: boolean;
  selectedIds?: string[];
  onSelect: (shikigamiId: string | null) => void;
  onClose: () => void;
}

const RARITY_TABS = ["全部", "UR", "SP", "SSR", "SR", "R", "N"];

export const ShikigamiPickerModal: React.FC<Props> = ({
  title,
  shikigamiList,
  onmyojiOnly = false,
  hideClear = false,
  selectedIds = [],
  onSelect,
  onClose,
}) => {
  const [query, setQuery] = useState("");
  const [rarity, setRarity] = useState(onmyojiOnly ? "ONMYOJI" : "全部");

  const selectedSet = useMemo(() => new Set(selectedIds), [selectedIds]);

  const filtered = useMemo(() => {
    const ql = query.trim().toLowerCase();
    return shikigamiList.filter((s) => {
      if (onmyojiOnly) {
        if (s.rarity !== "ONMYOJI") return false;
      } else {
        if (s.rarity === "ONMYOJI" && rarity !== "ONMYOJI") return false;
        if (rarity !== "全部" && s.rarity !== rarity) return false;
      }
      if (!ql) return true;
      return (
        s.name.toLowerCase().includes(ql) ||
        (s.pinyin_initials || "").toLowerCase().includes(ql) ||
        s.id.toLowerCase().includes(ql) ||
        s.role.toLowerCase().includes(ql) ||
        s.aliases.some((a) => a.toLowerCase().includes(ql))
      );
    });
  }, [shikigamiList, query, rarity, onmyojiOnly]);

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-panel" style={{ maxWidth: 720 }} onClick={(e) => e.stopPropagation()}>
        <div className="card-header">
          <div className="card-title">{title}</div>
          <button className="btn btn-sm" onClick={onClose}>
            <X size={15} />
          </button>
        </div>

        <div style={{ display: "flex", gap: 8, marginBottom: 10 }}>
          <div style={{ position: "relative", flex: 1 }}>
            <Search
              size={14}
              style={{ position: "absolute", left: 10, top: 10, color: "var(--text-muted)" }}
            />
            <input
              autoFocus
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="搜索式神名或简称（如 鬼吞 / 禅镜 / 神无月 / 须佐）..."
              style={{ width: "100%", paddingLeft: 30 }}
            />
          </div>
          {!hideClear && (
            <button className="btn btn-danger btn-sm" onClick={() => onSelect(null)}>
              清空格位
            </button>
          )}
        </div>

        {!onmyojiOnly && (
          <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginBottom: 12 }}>
            {RARITY_TABS.map((tab) => (
              <button
                key={tab}
                className={`btn btn-sm ${rarity === tab ? "btn-primary" : ""}`}
                onClick={() => setRarity(tab)}
              >
                {tab}
              </button>
            ))}
          </div>
        )}

        <div
          style={{
            display: "grid",
            gridTemplateColumns: "repeat(auto-fill, minmax(72px, 1fr))",
            gap: 10,
            maxHeight: "54vh",
            overflowY: "auto",
            padding: 4,
          }}
        >
          {filtered.map((s) => {
            const isSel = selectedSet.has(s.id);
            return (
              <button
                key={s.id}
                onClick={() => onSelect(s.id)}
                title={`${s.name}（${s.rarity}${s.aliases[0] ? " · " + s.aliases[0] : ""}）`}
                style={{
                  display: "flex",
                  flexDirection: "column",
                  alignItems: "center",
                  gap: 4,
                  padding: "6px 4px",
                  borderRadius: 10,
                  background: isSel ? "rgba(229, 185, 108, 0.16)" : "var(--bg-surface)",
                  border: isSel ? "1.5px solid var(--gold)" : "1px solid var(--border)",
                  cursor: "pointer",
                }}
              >
                <ShikigamiAvatar
                  shikigamiId={s.id}
                  name={s.name}
                  colorHex={s.color_hex}
                  hasAvatar={s.has_icon_template}
                  size={44}
                />
                <span
                  style={{
                    fontSize: 11,
                    color: "var(--text-secondary)",
                    maxWidth: "100%",
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                    whiteSpace: "nowrap",
                  }}
                >
                  {s.name}
                </span>
              </button>
            );
          })}
        </div>
      </div>
    </div>
  );
};
