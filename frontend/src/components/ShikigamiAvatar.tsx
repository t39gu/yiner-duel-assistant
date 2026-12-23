import React, { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { getSoulBadgeStyle, useIsLightTheme } from "../utils/soulColors";
import type { MatchShikigamiRef } from "../types";

interface Props {
  shikigamiId?: string | null;
  name: string;
  colorHex: string;
  hasAvatar?: boolean;
  size?: number;
  title?: string;
  hideNativeTitle?: boolean;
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
  hideNativeTitle = false,
  shape = "circle",
  fill = false,
}) => {
  const [imgError, setImgError] = useState(false);
  const radius = shape === "square" ? (fill ? 0 : 6) : "50%";
  const dim = fill ? "100%" : size;
  const nativeTitle = hideNativeTitle ? undefined : title || name;

  const inner =
    shikigamiId && hasAvatar && !imgError ? (
      <img
        src={`/api/shikigami/${shikigamiId}/avatar`}
        alt={name}
        title={nativeTitle}
        loading="lazy"
        decoding="async"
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
        title={nativeTitle}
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

interface AvatarTooltipData {
  name: string;
  rarity?: string;
  soul?: string;
  roleLabel?: string;
  x: number;
  y: number;
  placeBelow: boolean;
}

const AvatarHoverCard: React.FC<{ data: AvatarTooltipData; isLight: boolean; onDismiss: () => void }> = ({
  data,
  isLight,
  onDismiss,
}) => {
  useEffect(() => {
    const dismiss = () => onDismiss();
    window.addEventListener("scroll", dismiss, true);
    return () => window.removeEventListener("scroll", dismiss, true);
  }, [onDismiss]);

  if (typeof document === "undefined") return null;
  return createPortal(
    <div
      className={`avatar-hover-tooltip ${data.placeBelow ? "below" : "above"}`}
      style={{ left: data.x, top: data.y }}
    >
      <div className="avatar-hover-title">
        <span className="avatar-hover-name">{data.name}</span>
        {data.rarity && (
          <span className="avatar-hover-rarity">
            {data.rarity === "ONMYOJI" ? "阴阳师" : data.rarity}
          </span>
        )}
      </div>
      {data.roleLabel ? (
        <div className="avatar-hover-sub">{data.roleLabel}</div>
      ) : (
        <div className="avatar-hover-soul-row">
          <span className="avatar-hover-soul-label">御魂</span>
          {data.soul ? (
            <span className="soul-chip" style={getSoulBadgeStyle(data.soul, isLight)}>
              {data.soul}
            </span>
          ) : (
            <span className="avatar-hover-soul-empty">暂无记录</span>
          )}
        </div>
      )}
    </div>,
    document.body
  );
};

export const LineupAvatars: React.FC<{
  items: MatchShikigamiRef[];
  onmyoji?: MatchShikigamiRef | null;
  size?: number;
}> = ({ items, onmyoji, size = 34 }) => {
  const isLight = useIsLightTheme();
  const [tooltip, setTooltip] = useState<AvatarTooltipData | null>(null);

  const showTip = (e: React.MouseEvent<HTMLElement>, info: Omit<AvatarTooltipData, "x" | "y" | "placeBelow">) => {
    const rect = e.currentTarget.getBoundingClientRect();
    const placeBelow = rect.top < 78;
    setTooltip({
      ...info,
      x: rect.left + rect.width / 2,
      y: placeBelow ? rect.bottom + 8 : rect.top - 8,
      placeBelow,
    });
  };

  return (
    <div style={{ display: "flex", alignItems: "center", gap: 5, flexWrap: "nowrap" }}>
      {items.map((s, idx) => (
        <div
          key={`${s.id}-${idx}`}
          style={{ display: "inline-flex" }}
          onMouseEnter={(e) =>
            showTip(e, {
              name: s.name,
              rarity: s.rarity,
              soul: s.soul,
            })
          }
          onMouseLeave={() => setTooltip(null)}
        >
          <ShikigamiAvatar
            shikigamiId={s.id}
            name={s.name}
            colorHex={s.color_hex}
            hasAvatar={s.has_icon_template !== false}
            size={size}
            hideNativeTitle
          />
        </div>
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
          <div
            style={{ display: "inline-flex" }}
            onMouseEnter={(e) =>
              showTip(e, {
                name: onmyoji.name,
                rarity: "ONMYOJI",
                roleLabel: "出战阴阳师",
              })
            }
            onMouseLeave={() => setTooltip(null)}
          >
            <ShikigamiAvatar
              shikigamiId={onmyoji.id}
              name={onmyoji.name}
              colorHex="#e5b96c"
              hasAvatar={onmyoji.has_icon_template !== false}
              size={size}
              hideNativeTitle
            />
          </div>
        </>
      )}
      {tooltip && <AvatarHoverCard data={tooltip} isLight={isLight} onDismiss={() => setTooltip(null)} />}
    </div>
  );
};

export const BanAvatars: React.FC<{
  allyBans?: MatchShikigamiRef[];
  enemyBans?: MatchShikigamiRef[];
  size?: number;
}> = ({ allyBans = [], enemyBans = [], size = 30 }) => {
  const isLight = useIsLightTheme();
  const [tooltip, setTooltip] = useState<AvatarTooltipData | null>(null);

  if (allyBans.length === 0 && enemyBans.length === 0) {
    return <span style={{ fontSize: 12, color: "var(--text-muted)" }}>—</span>;
  }

  const showTip = (e: React.MouseEvent<HTMLElement>, name: string, rarity: string | undefined, roleLabel: string) => {
    const rect = e.currentTarget.getBoundingClientRect();
    const placeBelow = rect.top < 78;
    setTooltip({
      name,
      rarity,
      roleLabel,
      x: rect.left + rect.width / 2,
      y: placeBelow ? rect.bottom + 8 : rect.top - 8,
      placeBelow,
    });
  };

  return (
    <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "nowrap" }}>
      {allyBans.map((s) => (
        <div
          key={`ab-${s.id}`}
          style={{ position: "relative", display: "inline-flex" }}
          onMouseEnter={(e) => showTip(e, s.name, s.rarity, "我方 Ban")}
          onMouseLeave={() => setTooltip(null)}
        >
          <ShikigamiAvatar
            shikigamiId={s.id}
            name={s.name}
            colorHex={s.color_hex}
            hasAvatar={s.has_icon_template !== false}
            size={size}
            banned
            hideNativeTitle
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
        <div
          key={`eb-${s.id}`}
          style={{ position: "relative", display: "inline-flex" }}
          onMouseEnter={(e) => showTip(e, s.name, s.rarity, "对方 Ban")}
          onMouseLeave={() => setTooltip(null)}
        >
          <ShikigamiAvatar
            shikigamiId={s.id}
            name={s.name}
            colorHex={s.color_hex}
            hasAvatar={s.has_icon_template !== false}
            size={size}
            banned
            hideNativeTitle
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
      {tooltip && <AvatarHoverCard data={tooltip} isLight={isLight} onDismiss={() => setTooltip(null)} />}
    </div>
  );
};
