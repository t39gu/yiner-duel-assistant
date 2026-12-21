import React, { useState } from "react";
import type { MatchShikigamiRef } from "../types";

interface Props {
  shikigamiId?: string | null;
  name: string;
  colorHex: string;
  hasAvatar?: boolean;
  size?: number;
  title?: string;
  banned?: boolean;
  shape?: "circle" | "square";
  fill?: boolean;
}

export const ShikigamiAvatar: React.FC<Props> = ({
  shikigamiId,
  name,
  colorHex,
  hasAvatar = false,
  size = 32,
  title,
  shape = "circle",
  fill = false,
}) => {
  const [imgError, setImgError] = useState(false);
  const radius = shape === "square" ? (fill ? 0 : 6) : "50%";
  const dim = fill ? "100%" : size;

  const inner =
    shikigamiId && hasAvatar && !imgError ? (
      <img
        src={`/api/shikigami/${shikigamiId}/avatar`}
        alt={name}
        title={title || name}
        onError={() => setImgError(true)}
        style={{
          width: dim,
          height: dim,
          borderRadius: radius,
          objectFit: "cover",
          border: fill ? "none" : `1.5px solid ${colorHex}`,
          display: "block",
          flexShrink: 0,
        }}
      />
    ) : (
      <div
        className="slot-avatar"
        title={title || name}
        style={{
          width: dim,
          height: dim,
          borderRadius: radius,
          fontSize: fill ? 20 : Math.max(10, Math.round(size * 0.38)),
          background: colorHex,
          flexShrink: 0,
        }}
      >
        {(name || "?").slice(0, 1)}
      </div>
    );

  return inner;
};

export const LineupAvatars: React.FC<{
  items: MatchShikigamiRef[];
  onmyoji?: MatchShikigamiRef | null;
  size?: number;
}> = ({ items, onmyoji, size = 34 }) => (
  <div style={{ display: "flex", alignItems: "center", gap: 5, flexWrap: "nowrap" }}>
    {items.map((s, idx) => (
      <ShikigamiAvatar
        key={`${s.id}-${idx}`}
        shikigamiId={s.id}
        name={s.name}
        colorHex={s.color_hex}
        hasAvatar={s.has_icon_template !== false}
        size={size}
        title={s.rarity ? `${s.name} (${s.rarity})` : s.name}
      />
    ))}
    {onmyoji && (
      <>
        <span
          style={{
            width: 1,
            height: Math.round(size * 0.65),
            background: "var(--border)",
            margin: "0 2px",
            flexShrink: 0,
          }}
        />
        <ShikigamiAvatar
          shikigamiId={onmyoji.id}
          name={onmyoji.name}
          colorHex="#e5b96c"
          hasAvatar={onmyoji.has_icon_template !== false}
          size={size}
          title={`阴阳师：${onmyoji.name}`}
        />
      </>
    )}
  </div>
);

export const BanAvatars: React.FC<{
  allyBans?: MatchShikigamiRef[];
  enemyBans?: MatchShikigamiRef[];
  size?: number;
}> = ({ allyBans = [], enemyBans = [], size = 30 }) => {
  if (allyBans.length === 0 && enemyBans.length === 0) {
    return <span style={{ fontSize: 12, color: "var(--text-muted)" }}>—</span>;
  }
  return (
    <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "nowrap" }}>
      {allyBans.map((s) => (
        <div key={`ab-${s.id}`} style={{ position: "relative", display: "inline-flex" }}>
          <ShikigamiAvatar
            shikigamiId={s.id}
            name={s.name}
            colorHex={s.color_hex}
            hasAvatar={s.has_icon_template !== false}
            size={size}
            banned
            title={`我方 Ban：${s.name}`}
          />
          <span
            style={{
              position: "absolute",
              bottom: -3,
              right: -3,
              fontSize: 9,
              lineHeight: "12px",
              padding: "0 3px",
              borderRadius: 4,
              background: "#0284c7",
              color: "#fff",
              fontWeight: 700,
            }}
          >
            我
          </span>
        </div>
      ))}
      {enemyBans.map((s) => (
        <div key={`eb-${s.id}`} style={{ position: "relative", display: "inline-flex" }}>
          <ShikigamiAvatar
            shikigamiId={s.id}
            name={s.name}
            colorHex={s.color_hex}
            hasAvatar={s.has_icon_template !== false}
            size={size}
            banned
            title={`对方 Ban：${s.name}`}
          />
          <span
            style={{
              position: "absolute",
              bottom: -3,
              right: -3,
              fontSize: 9,
              lineHeight: "12px",
              padding: "0 3px",
              borderRadius: 4,
              background: "#e14b5b",
              color: "#fff",
              fontWeight: 700,
            }}
          >
            敌
          </span>
        </div>
      ))}
    </div>
  );
};
