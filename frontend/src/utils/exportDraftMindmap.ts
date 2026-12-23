import type { DraftNoteItem, MatchShikigamiRef } from "../types";

function formatCat(cat: string): string {
  const c = (cat || "").trim() || "未分类";
  if (c === "未分类" || c === "默认分组" || c.startsWith("打")) return c;
  return `打 ${c}`;
}

function loadImage(src: string): Promise<HTMLImageElement | null> {
  return new Promise((resolve) => {
    const img = new Image();
    img.crossOrigin = "anonymous";
    img.onload = () => resolve(img);
    img.onerror = () => resolve(null);
    img.src = src;
  });
}

function drawRoundedRect(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  w: number,
  h: number,
  r: number
) {
  const radius = Math.min(r, w / 2, h / 2);
  ctx.beginPath();
  ctx.moveTo(x + radius, y);
  ctx.arcTo(x + w, y, x + w, y + h, radius);
  ctx.arcTo(x + w, y + h, x, y + h, radius);
  ctx.arcTo(x, y + h, x, y, radius);
  ctx.arcTo(x, y, x + w, y, radius);
  ctx.closePath();
}

function drawBezierLink(
  ctx: CanvasRenderingContext2D,
  x1: number,
  y1: number,
  x2: number,
  y2: number,
  color: string,
  width = 1.8
) {
  const midX = x1 + (x2 - x1) * 0.52;
  ctx.save();
  ctx.strokeStyle = color;
  ctx.lineWidth = width;
  ctx.beginPath();
  ctx.moveTo(x1, y1);
  ctx.bezierCurveTo(midX, y1, midX, y2, x2, y2);
  ctx.stroke();
  ctx.restore();
}

function wrapText(ctx: CanvasRenderingContext2D, text: string, maxWidth: number): string[] {
  const lines: string[] = [];
  for (const para of text.split(/\r?\n/)) {
    let cur = "";
    for (const ch of para) {
      const test = cur + ch;
      if (ctx.measureText(test).width > maxWidth && cur) {
        lines.push(cur);
        cur = ch;
      } else {
        cur = test;
      }
    }
    if (cur) lines.push(cur);
  }
  return lines.slice(0, 3);
}

function drawAvatarCircle(
  ctx: CanvasRenderingContext2D,
  img: HTMLImageElement | null,
  ref: MatchShikigamiRef,
  cx: number,
  cy: number,
  radius: number,
  borderColor: string
) {
  ctx.save();
  ctx.beginPath();
  ctx.arc(cx, cy, radius, 0, Math.PI * 2);
  ctx.closePath();
  ctx.clip();

  if (img) {
    // Cover-crop square
    const iw = img.naturalWidth || img.width;
    const ih = img.naturalHeight || img.height;
    const side = Math.min(iw, ih);
    const sx = (iw - side) / 2;
    const sy = (ih - side) / 2;
    ctx.drawImage(img, sx, sy, side, side, cx - radius, cy - radius, radius * 2, radius * 2);
  } else {
    ctx.fillStyle = ref.color_hex || "#6366f1";
    ctx.fillRect(cx - radius, cy - radius, radius * 2, radius * 2);
    ctx.fillStyle = "#ffffff";
    ctx.font = `700 ${Math.round(radius * 0.85)}px -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif`;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText((ref.name || "?").slice(0, 1), cx, cy + 1);
  }
  ctx.restore();

  ctx.save();
  ctx.beginPath();
  ctx.arc(cx, cy, radius, 0, Math.PI * 2);
  ctx.strokeStyle = borderColor;
  ctx.lineWidth = 1.8;
  ctx.stroke();
  ctx.restore();
}

export async function exportDraftMindmapImage(params: {
  notebookName: string;
  items: DraftNoteItem[];
  isLight: boolean;
}): Promise<{ filename: string; sizeKb: number; format: string }> {
  const { notebookName, items, isLight } = params;
  if (!items.length) {
    throw new Error("当前没有可导出的阵容笔记");
  }

  // Group items by category in display order
  const groupMap = new Map<string, DraftNoteItem[]>();
  for (const it of items) {
    const key = it.category || "未分类";
    const arr = groupMap.get(key) || [];
    arr.push(it);
    groupMap.set(key, arr);
  }
  const groups = Array.from(groupMap.entries());

  // Preload all distinct Shikigami / Onmyoji avatars in parallel
  const avatarUrls = new Map<string, string>();
  for (const it of items) {
    for (const ref of [
      ...it.ally_lineup,
      ...it.enemy_lineup,
      ...(it.ally_onmyoji_ref ? [it.ally_onmyoji_ref] : []),
      ...(it.enemy_onmyoji_ref ? [it.enemy_onmyoji_ref] : []),
    ]) {
      if (ref.id && ref.has_icon_template !== false && !avatarUrls.has(ref.id)) {
        avatarUrls.set(ref.id, `/api/shikigami/${ref.id}/avatar`);
      }
    }
  }
  const loadedEntries = await Promise.all(
    Array.from(avatarUrls.entries()).map(async ([id, url]) => [id, await loadImage(url)] as const)
  );
  const imgMap = new Map<string, HTMLImageElement | null>(loadedEntries);

  // Theme palette
  const palette = isLight
    ? {
        bg: "#f4f7fb",
        card: "#ffffff",
        cardBorder: "rgba(15, 23, 42, 0.12)",
        rootBg: "#fffbeb",
        rootBorder: "#d97706",
        catBg: "#ffffff",
        catBorder: "rgba(180, 83, 9, 0.45)",
        text: "#0f172a",
        subText: "#475569",
        muted: "#64748b",
        gold: "#b45309",
        linkRoot: "rgba(180, 83, 9, 0.45)",
        linkLeaf: "rgba(100, 116, 139, 0.35)",
        allyBg: "rgba(2, 132, 199, 0.08)",
        allyBorder: "rgba(2, 132, 199, 0.30)",
        allyPillBg: "rgba(2, 132, 199, 0.15)",
        allyText: "#0369a1",
        enemyBg: "rgba(225, 29, 72, 0.07)",
        enemyBorder: "rgba(225, 29, 72, 0.28)",
        enemyPillBg: "rgba(225, 29, 72, 0.14)",
        enemyText: "#be123c",
        noteBg: "#f8fafc",
        divider: "rgba(15, 23, 42, 0.12)",
      }
    : {
        bg: "#0b1020",
        card: "#141b2d",
        cardBorder: "rgba(148, 163, 184, 0.18)",
        rootBg: "#1b2135",
        rootBorder: "#e5b96c",
        catBg: "#171f33",
        catBorder: "rgba(229, 185, 108, 0.52)",
        text: "#f1f5f9",
        subText: "#cbd5e1",
        muted: "#94a3b8",
        gold: "#e5b96c",
        linkRoot: "rgba(229, 185, 108, 0.48)",
        linkLeaf: "rgba(148, 163, 184, 0.34)",
        allyBg: "rgba(56, 189, 248, 0.09)",
        allyBorder: "rgba(56, 189, 248, 0.30)",
        allyPillBg: "rgba(56, 189, 248, 0.18)",
        allyText: "#38bdf8",
        enemyBg: "rgba(251, 113, 133, 0.09)",
        enemyBorder: "rgba(251, 113, 133, 0.30)",
        enemyPillBg: "rgba(251, 113, 133, 0.18)",
        enemyText: "#fb7185",
        noteBg: "#0f1526",
        divider: "rgba(148, 163, 184, 0.20)",
      };

  const FONT_FAMILY =
    '-apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif';

  // Layout geometry (logical pixels; rendered at 2x DPR for crisp text & avatars)
  const padX = 28;
  const padTop = 26;
  const padBottom = 38;
  const rootW = 158;
  const rootH = 66;
  const gapRootToCat = 44;
  const catW = 114;
  const catH = 40;
  const gapCatToCard = 40;

  const avSize = 36;
  const avGap = 6;
  const sidePadX = 9;
  const sideBadgeW = 34;
  const sideW = sidePadX * 2 + sideBadgeW + 7 + 5 * avSize + 4 * avGap + 12 + avSize; // fits 5 shikigami + divider + onmyoji
  const vsGap = 32;
  const cardPadX = 12;
  const cardW = cardPadX * 2 + sideW * 2 + vsGap;
  const totalW = padX * 2 + rootW + gapRootToCat + catW + gapCatToCard + cardW;

  // Measure note lines with an offscreen canvas first
  const measCanvas = document.createElement("canvas");
  const mctx = measCanvas.getContext("2d")!;
  mctx.font = `400 12px ${FONT_FAMILY}`;

  interface CardLayout {
    note: DraftNoteItem;
    y: number;
    h: number;
    noteLines: string[];
  }
  interface GroupLayout {
    category: string;
    yTop: number;
    yBottom: number;
    catCenterY: number;
    cards: CardLayout[];
  }

  const cardGapY = 10;
  const groupGapY = 22;
  const baseCardH = 58;
  let cursorY = padTop;
  const groupLayouts: GroupLayout[] = [];

  for (const [cat, list] of groups) {
    const yTop = cursorY;
    const cards: CardLayout[] = [];
    for (const note of list) {
      const noteLines = note.notes ? wrapText(mctx, note.notes, cardW - cardPadX * 2 - 20) : [];
      const h = noteLines.length > 0 ? baseCardH + 12 + noteLines.length * 17 + 8 : baseCardH;
      cards.push({ note, y: cursorY, h, noteLines });
      cursorY += h + cardGapY;
    }
    cursorY -= cardGapY;
    const yBottom = cursorY;
    groupLayouts.push({
      category: cat,
      yTop,
      yBottom,
      catCenterY: (yTop + yBottom) / 2,
      cards,
    });
    cursorY += groupGapY;
  }
  const contentBottom = cursorY - groupGapY;
  const totalH = Math.max(contentBottom + padBottom, padTop + rootH + padBottom);

  // Use 2x DPR (capped slightly if notebook is extremely tall so canvas stays fast & compact)
  const dpr = totalH > 3200 ? 1.5 : 2;
  const canvas = document.createElement("canvas");
  canvas.width = Math.round(totalW * dpr);
  canvas.height = Math.round(totalH * dpr);
  const ctx = canvas.getContext("2d")!;
  ctx.scale(dpr, dpr);

  // Background fill
  ctx.fillStyle = palette.bg;
  ctx.fillRect(0, 0, totalW, totalH);

  const rootX = padX;
  const rootCenterY = (padTop + contentBottom) / 2;
  const rootY = rootCenterY - rootH / 2;
  const catX = rootX + rootW + gapRootToCat;
  const cardX = catX + catW + gapCatToCard;

  // 1. Draw Bézier links first (under nodes)
  for (const g of groupLayouts) {
    drawBezierLink(ctx, rootX + rootW, rootCenterY, catX, g.catCenterY, palette.linkRoot, 2);
    for (const cl of g.cards) {
      drawBezierLink(ctx, catX + catW, g.catCenterY, cardX, cl.y + cl.h / 2, palette.linkLeaf, 1.6);
    }
  }

  // 2. Draw Root Notebook Node
  ctx.save();
  drawRoundedRect(ctx, rootX, rootY, rootW, rootH, 12);
  ctx.fillStyle = palette.rootBg;
  ctx.fill();
  ctx.strokeStyle = palette.rootBorder;
  ctx.lineWidth = 2;
  ctx.stroke();

  ctx.fillStyle = palette.gold;
  ctx.font = `700 14px ${FONT_FAMILY}`;
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  const rootLabel = notebookName.length > 9 ? `${notebookName.slice(0, 9)}…` : notebookName;
  ctx.fillText(rootLabel, rootX + rootW / 2, rootY + 24);

  ctx.fillStyle = palette.muted;
  ctx.font = `500 11px ${FONT_FAMILY}`;
  ctx.fillText(`${groups.length} 分类 · ${items.length} 套阵容`, rootX + rootW / 2, rootY + 46);
  ctx.restore();

  // 3. Draw Category Nodes & Lineup Cards
  const drawSideStrip = (
    side: "ally" | "enemy",
    x: number,
    y: number,
    lineup: MatchShikigamiRef[],
    onmyoji: MatchShikigamiRef | null | undefined
  ) => {
    const stripH = 44;
    drawRoundedRect(ctx, x, y, sideW, stripH, 9);
    ctx.fillStyle = side === "ally" ? palette.allyBg : palette.enemyBg;
    ctx.fill();
    ctx.strokeStyle = side === "ally" ? palette.allyBorder : palette.enemyBorder;
    ctx.lineWidth = 1;
    ctx.stroke();

    // Side pill ("我方" / "敌方")
    const pillX = x + sidePadX;
    const pillY = y + (stripH - 20) / 2;
    drawRoundedRect(ctx, pillX, pillY, sideBadgeW, 20, 5);
    ctx.fillStyle = side === "ally" ? palette.allyPillBg : palette.enemyPillBg;
    ctx.fill();
    ctx.fillStyle = side === "ally" ? palette.allyText : palette.enemyText;
    ctx.font = `700 11px ${FONT_FAMILY}`;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(side === "ally" ? "我方" : "敌方", pillX + sideBadgeW / 2, pillY + 10.5);

    // 5 Shikigami circular avatars
    const avStartX = pillX + sideBadgeW + 7;
    const cy = y + stripH / 2;
    const ringColor = side === "ally" ? palette.allyText : palette.enemyText;
    lineup.slice(0, 5).forEach((ref, idx) => {
      const cx = avStartX + idx * (avSize + avGap) + avSize / 2;
      drawAvatarCircle(ctx, imgMap.get(ref.id) ?? null, ref, cx, cy, avSize / 2 - 1, ref.color_hex || ringColor);
    });

    // Divider + Onmyoji
    if (onmyoji) {
      const divX = avStartX + 5 * avSize + 4 * avGap + 5;
      ctx.save();
      ctx.strokeStyle = palette.divider;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(divX, y + 10);
      ctx.lineTo(divX, y + stripH - 10);
      ctx.stroke();
      ctx.restore();

      const onmCx = divX + 7 + avSize / 2;
      drawAvatarCircle(ctx, imgMap.get(onmyoji.id) ?? null, onmyoji, onmCx, cy, avSize / 2 - 1, palette.gold);
    }
  };

  for (const g of groupLayouts) {
    // Category pill node
    const cyTop = g.catCenterY - catH / 2;
    drawRoundedRect(ctx, catX, cyTop, catW, catH, 10);
    ctx.fillStyle = palette.catBg;
    ctx.fill();
    ctx.strokeStyle = palette.catBorder;
    ctx.lineWidth = 1.5;
    ctx.stroke();

    ctx.fillStyle = palette.text;
    ctx.font = `700 13px ${FONT_FAMILY}`;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    const catTxt = formatCat(g.category);
    const shortCat = catTxt.length > 7 ? `${catTxt.slice(0, 7)}…` : catTxt;
    ctx.fillText(shortCat, catX + catW / 2, g.catCenterY + 0.5);

    // Lineup cards
    for (const cl of g.cards) {
      drawRoundedRect(ctx, cardX, cl.y, cardW, cl.h, 11);
      ctx.fillStyle = palette.card;
      ctx.fill();
      ctx.strokeStyle = palette.cardBorder;
      ctx.lineWidth = 1;
      ctx.stroke();

      const stripY = cl.y + 7;
      const allyX = cardX + cardPadX;
      const enemyX = allyX + sideW + vsGap;

      drawSideStrip("ally", allyX, stripY, cl.note.ally_lineup, cl.note.ally_onmyoji_ref);

      // VS label
      ctx.fillStyle = palette.muted;
      ctx.font = `800 11px ${FONT_FAMILY}`;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText("VS", allyX + sideW + vsGap / 2, stripY + 22);

      drawSideStrip("enemy", enemyX, stripY, cl.note.enemy_lineup, cl.note.enemy_onmyoji_ref);

      // Optional short note
      if (cl.noteLines.length > 0) {
        const noteBoxY = cl.y + baseCardH + 2;
        const noteBoxH = cl.noteLines.length * 17 + 10;
        drawRoundedRect(ctx, allyX, noteBoxY, cardW - cardPadX * 2, noteBoxH, 6);
        ctx.fillStyle = palette.noteBg;
        ctx.fill();
        ctx.fillStyle = palette.gold;
        ctx.fillRect(allyX, noteBoxY, 3, noteBoxH);

        ctx.fillStyle = palette.subText;
        ctx.font = `400 12px ${FONT_FAMILY}`;
        ctx.textAlign = "left";
        ctx.textBaseline = "top";
        cl.noteLines.forEach((line, li) => {
          ctx.fillText(line, allyX + 10, noteBoxY + 5 + li * 17);
        });
      }
    }
  }

  // Subtle watermark footer
  const now = new Date();
  const dateStr = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
  ctx.fillStyle = palette.muted;
  ctx.font = `500 11px ${FONT_FAMILY}`;
  ctx.textAlign = "right";
  ctx.textBaseline = "bottom";
  ctx.fillText(`银耳斗技小助手 · 导图笔记 · ${dateStr}`, totalW - padX, totalH - 12);

  // Encode as JPG (universal compatibility + high sharpness + compact file size)
  const blob = await new Promise<Blob | null>((resolve) =>
    canvas.toBlob((b) => resolve(b), "image/jpeg", 0.86)
  );
  const ext = "jpg";
  if (!blob) {
    throw new Error("导出图片失败");
  }

  const safeNb = (notebookName || "导图笔记").replace(/[\\/:*?"<>|\s]+/g, "_");
  const stamp = `${now.getFullYear()}${String(now.getMonth() + 1).padStart(2, "0")}${String(now.getDate()).padStart(2, "0")}`;
  const filename = `${safeNb}-导图-${stamp}.${ext}`;

  const dlUrl = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = dlUrl;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(dlUrl), 4000);

  return {
    filename,
    sizeKb: Math.max(1, Math.round(blob.size / 1024)),
    format: ext.toUpperCase(),
  };
}
