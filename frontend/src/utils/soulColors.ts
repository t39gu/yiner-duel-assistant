// Auto-extracted authentic signature colors from all 70 official Onmyoji Soul (御魂) icons
import { useEffect, useState } from "react";
import type React from "react";

export const SOUL_COLORS: Record<string, string> = {
  "雪幽魂": "#2877c6",
  "地藏像": "#7051af",
  "蝠翼": "#139ac3",
  "涅槃之火": "#116baf",
  "三味": "#b21828",
  "魍魉之匣": "#7227c8",
  "被服": "#72b3de",
  "招财猫": "#af5041",
  "反枕": "#db154a",
  "轮入道": "#d42518",
  "日女巳时": "#d46b4b",
  "镜姬": "#cb7965",
  "钟灵": "#ce142d",
  "狰": "#b62616",
  "火灵": "#2ab8d4",
  "鸣屋": "#db9d73",
  "薙魂": "#ee6718",
  "心眼": "#af6032",
  "木魅": "#c32e42",
  "树妖": "#c6a537",
  "网切": "#b2213e",
  "阴摩罗": "#af3d41",
  "伤魂鸟": "#bf2f13",
  "破势": "#2ba9e8",
  "镇墓兽": "#3cd0bc",
  "珍珠": "#609aaf",
  "骰子鬼": "#cf3314",
  "蚌精": "#3848af",
  "魅妖": "#ec3925",
  "针女": "#af2344",
  "返魂香": "#14cfb6",
  "狂骨": "#af6c20",
  "幽谷响": "#d2291d",
  "土蜘蛛": "#af402a",
  "胧车": "#af7f48",
  "荒骷髅": "#af713a",
  "地震鲶": "#a1af22",
  "蜃气楼": "#d93125",
  "片叶之苇": "#cf873f",
  "尘冢": "#d69570",
  "油赤子": "#af8260",
  "夜啼石": "#2851af",
  "夜送犬": "#5c72e1",
  "雨降": "#b6994a",
  "飞缘魔": "#af6088",
  "兵主部": "#7a50c1",
  "青女房": "#79abdd",
  "涂佛": "#4fbdd8",
  "鬼灵歌伎": "#c3853e",
  "遗念火": "#45c4d8",
  "共潜": "#3e9ce3",
  "恶楼": "#415eaf",
  "贝吹坊": "#2e99af",
  "海月火玉": "#4945af",
  "出世螺": "#b37a49",
  "火之车": "#e2bb77",
  "隐念": "#606daf",
  "叠叩": "#af8860",
  "应声虫": "#af9154",
  "元兴寺": "#e2a77a",
  "钓瓶火": "#e2481a",
  "夜荒魂": "#bc823f",
  "无刀取": "#5d89b4",
  "奉海图": "#2867af",
  "八咫镜": "#ebad77",
  "天羽羽斩": "#d6b866",
  "预言星盘": "#766ac1",
  "月之石": "#af8e4b",
  "纺缘锤": "#e36b5d",
  "稻荷穗箭": "#e4b177",
  "散件": "#94a3b8",
};

function hexToRgb(hex: string): [number, number, number] {
  const clean = hex.replace("#", "");
  if (clean.length !== 6) return [229, 185, 108];
  return [
    parseInt(clean.slice(0, 2), 16),
    parseInt(clean.slice(2, 4), 16),
    parseInt(clean.slice(4, 6), 16),
  ];
}

function liftForDark(r: number, g: number, b: number): string {
  // Keep authentic hue while guaranteeing crisp legibility on dark cards
  const lum = 0.299 * r + 0.587 * g + 0.114 * b;
  const boost = lum < 145 ? (168 - lum) / 255 : 0.08;
  const nr = Math.min(255, Math.round(r + (255 - r) * Math.min(0.58, boost + 0.14)));
  const ng = Math.min(255, Math.round(g + (255 - g) * Math.min(0.58, boost + 0.14)));
  const nb = Math.min(255, Math.round(b + (255 - b) * Math.min(0.58, boost + 0.14)));
  return `rgb(${nr}, ${ng}, ${nb})`;
}

function deepenForLight(r: number, g: number, b: number): string {
  // Keep authentic hue while guaranteeing crisp contrast on white cards
  const lum = 0.299 * r + 0.587 * g + 0.114 * b;
  const factor = lum > 130 ? 0.58 : 0.78;
  return `rgb(${Math.round(r * factor)}, ${Math.round(g * factor)}, ${Math.round(b * factor)})`;
}

export function getSoulHex(soulName: string): string {
  const clean = (soulName || "").trim();
  return SOUL_COLORS[clean] || "#e5b96c";
}

export function getSoulBadgeColors(soulName: string, isLight?: boolean): {
  color: string;
  background: string;
  borderColor: string;
} {
  const light =
    typeof isLight === "boolean"
      ? isLight
      : typeof document !== "undefined" && document.documentElement.dataset.theme === "light";
  const [r, g, b] = hexToRgb(getSoulHex(soulName));
  if (light) {
    return {
      color: deepenForLight(r, g, b),
      background: `rgba(${r}, ${g}, ${b}, 0.14)`,
      borderColor: `rgba(${r}, ${g}, ${b}, 0.52)`,
    };
  }
  return {
    color: liftForDark(r, g, b),
    background: `rgba(${r}, ${g}, ${b}, 0.20)`,
    borderColor: `rgba(${r}, ${g}, ${b}, 0.65)`,
  };
}

export function getSoulBadgeStyle(soulName: string, isLight?: boolean): React.CSSProperties {
  const c = getSoulBadgeColors(soulName, isLight);
  return {
    color: c.color,
    background: c.background,
    borderColor: c.borderColor,
  };
}

export function useIsLightTheme(): boolean {
  const [isLight, setIsLight] = useState(
    () => typeof document !== "undefined" && document.documentElement.dataset.theme === "light"
  );
  useEffect(() => {
    const sync = () => setIsLight(document.documentElement.dataset.theme === "light");
    sync();
    const observer = new MutationObserver(sync);
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    return () => observer.disconnect();
  }, []);
  return isLight;
}
