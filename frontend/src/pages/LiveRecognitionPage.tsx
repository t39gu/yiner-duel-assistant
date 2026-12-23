import React, { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import {
  Eye,
  EyeOff,
  ExternalLink,
  Monitor,
  Zap,
} from "lucide-react";
import { api } from "../api/client";
import { ShikigamiAvatar } from "../components/ShikigamiAvatar";
import { getSoulBadgeColors, getSoulBadgeStyle } from "../utils/soulColors";
import type {
  AppSettings,
  RecognitionState,
  RecommendationResponse,
  Shikigami,
  SlotState,
} from "../types";

interface Props {
  shikigamiList: Shikigami[];
  settings: AppSettings;
  onUpdateSettings: (u: Partial<AppSettings>) => Promise<void>;
  onNavigateSync: () => void;
  onLiveStatusChange: (active: boolean) => void;
}

export const LiveRecognitionPage: React.FC<Props> = ({
  shikigamiList,
  settings,
  onLiveStatusChange,
}) => {
  const [state, setState] = useState<RecognitionState | null>(null);
  const [rec, setRec] = useState<RecommendationResponse | null>(null);
  const recSeqRef = useRef(0);
  const lastRecSigRef = useRef<string>("");
  const runRecommendRef = useRef<(s?: RecognitionState | null) => Promise<void>>(async () => {});
  const [showPreview, setShowPreview] = useState(false);
  const [showRoiOverlay, setShowRoiOverlay] = useState(true);

  // Capture source state: connecting immediately starts automatic monitoring
  const [mumuInstances, setMumuInstances] = useState<
    { index: number; name: string; port: number; foreground_package: string; app_label: string }[]
  >([]);
  const [selectedPort, setSelectedPort] = useState<number | null>(null);
  const [isLightTheme, setIsLightTheme] = useState<boolean>(
    () => typeof document !== "undefined" && document.documentElement.dataset.theme === "light"
  );
  const selectedPortRef = useRef<number | null>(null);
  const [shareActive, setShareActive] = useState(false);
  const [mumuConnected, setMumuConnected] = useState(false);
  const [recognizing, setRecognizing] = useState(false);
  const mumuConnectedRef = useRef<boolean>(false);
  const reconnectTickRef = useRef<number>(0);
  const consecutiveErrRef = useRef<number>(0);
  const adbBusyRef = useRef<boolean>(false);
  const showPreviewRef = useRef<boolean>(false);
  const lastPreviewUrlRef = useRef<string | null>(null);

  const videoRef = useRef<HTMLVideoElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const offscreenCanvasRef = useRef<HTMLCanvasElement | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const wsRef = useRef<WebSocket | null>(null);
  const timerRef = useRef<number | null>(null);
  const workerRef = useRef<Worker | null>(null);
  const tickFnRef = useRef<(() => Promise<void>) | null>(null);
  const pipWindowRef = useRef<Window | null>(null);

  const stopHeartbeat = useCallback(() => {
    if (timerRef.current) {
      window.clearInterval(timerRef.current);
      timerRef.current = null;
    }
    if (workerRef.current) {
      workerRef.current.terminate();
      workerRef.current = null;
    }
  }, []);

  const startHeartbeat = useCallback(
    (intervalMs: number, onTick: () => void) => {
      stopHeartbeat();
      // Web Worker timer is NOT throttled by Chrome/Edge/Safari when the browser window loses focus or is in background
      try {
        const blob = new Blob(
          [`let t = setInterval(() => self.postMessage(1), ${Math.max(250, intervalMs)});`],
          { type: "application/javascript" }
        );
        const url = URL.createObjectURL(blob);
        const worker = new Worker(url);
        URL.revokeObjectURL(url);
        worker.onmessage = () => onTick();
        workerRef.current = worker;
      } catch {
        timerRef.current = window.setInterval(onTick, Math.max(250, intervalMs));
      }
    },
    [stopHeartbeat]
  );

  useEffect(() => {
    showPreviewRef.current = showPreview;
  }, [showPreview]);

  const showToast = (_msg: string) => {
    /* Inline top banners disabled to prevent any page layout shift */
  };

  const drawRoiOverlays = useCallback(
    (ctx: CanvasRenderingContext2D, w: number, h: number) => {
      if (!showRoiOverlay || !settings.roi_preset) return;
      const drawRoi = (roi: number[] | undefined, color: string, label: string) => {
        if (!roi || roi.length < 4) return;
        ctx.strokeStyle = color;
        ctx.lineWidth = 2;
        ctx.strokeRect(roi[0] * w, roi[1] * h, roi[2] * w, roi[3] * h);
        ctx.fillStyle = color;
        ctx.font = "11px sans-serif";
        ctx.fillText(label, roi[0] * w + 3, roi[1] * h + 13);
      };
      drawRoi(settings.roi_preset.ally_ban, "#f59e0b", "我Ban");
      drawRoi(settings.roi_preset.enemy_ban, "#ef4444", "敌Ban");
      (settings.roi_preset.ally_slots || []).forEach((r: number[], i: number) =>
        drawRoi(r, "#38bdf8", i === 5 ? "我阴阳" : `我${i + 1}`)
      );
      (settings.roi_preset.enemy_slots || []).forEach((r: number[], i: number) =>
        drawRoi(r, "#fb7185", i === 5 ? "敌阴阳" : `敌${i + 1}`)
      );
    },
    [showRoiOverlay, settings.roi_preset]
  );

  const drawImageDataUrlOnCanvas = useCallback(
    (dataUrl: string) => {
      if (!dataUrl) return;
      lastPreviewUrlRef.current = dataUrl;
      const canvas = canvasRef.current;
      if (!canvas || !showPreviewRef.current) return;
      const img = new Image();
      img.onload = () => {
        const w = 960;
        const h = Math.max(180, Math.round(w * (img.height / Math.max(1, img.width))));
        if (canvas.width !== w || canvas.height !== h) {
          canvas.width = w;
          canvas.height = h;
        }
        const ctx = canvas.getContext("2d");
        if (!ctx) return;
        ctx.drawImage(img, 0, 0, w, h);
        drawRoiOverlays(ctx, w, h);
      };
      img.src = dataUrl;
    },
    [drawRoiOverlays]
  );

  const captureVideoFrame = useCallback(() => {
    const video = videoRef.current;
    if (!video || video.readyState < 2) return null;

    const w = 960;
    const ratio = video.videoHeight / Math.max(1, video.videoWidth);
    const h = Math.max(180, Math.round(w * ratio));

    if (!offscreenCanvasRef.current) {
      offscreenCanvasRef.current = document.createElement("canvas");
    }
    const off = offscreenCanvasRef.current;
    if (off.width !== w || off.height !== h) {
      off.width = w;
      off.height = h;
    }
    const offCtx = off.getContext("2d");
    if (!offCtx) return null;
    offCtx.drawImage(video, 0, 0, w, h);
    const dataUrl = off.toDataURL("image/jpeg", 0.72);
    lastPreviewUrlRef.current = dataUrl;

    if (showPreviewRef.current && canvasRef.current) {
      const canvas = canvasRef.current;
      if (canvas.width !== w || canvas.height !== h) {
        canvas.width = w;
        canvas.height = h;
      }
      const ctx = canvas.getContext("2d");
      if (ctx) {
        ctx.drawImage(video, 0, 0, w, h);
        drawRoiOverlays(ctx, w, h);
      }
    }

    return dataUrl;
  }, [drawRoiOverlays]);

  // Redraw latest frame immediately whenever user opens the preview panel or toggles ROI overlay
  useEffect(() => {
    if (!showPreview) return;
    if (shareActive) {
      captureVideoFrame();
    } else if (lastPreviewUrlRef.current) {
      drawImageDataUrlOnCanvas(lastPreviewUrlRef.current);
    }
  }, [showPreview, showRoiOverlay, shareActive, captureVideoFrame, drawImageDataUrlOnCanvas]);

  const refreshMumuInstances = useCallback(async () => {
    try {
      const res = await api.listMumuInstances();
      setMumuInstances(res.instances || []);
      return res.instances || [];
    } catch {
      return [];
    }
  }, []);

  const startMumuMonitoring = useCallback(
    async (explicitPort?: number, initiallyConnected = true) => {
      if (explicitPort !== undefined) {
        selectedPortRef.current = explicitPort;
        setSelectedPort(explicitPort);
      }
      stopHeartbeat();
      if (wsRef.current) {
        wsRef.current.close();
        wsRef.current = null;
      }
      if (streamRef.current) {
        streamRef.current.getTracks().forEach((t) => t.stop());
        streamRef.current = null;
      }
      consecutiveErrRef.current = 0;
      if (initiallyConnected) {
        const nextState = await api.startRecognition("adb_screencap");
        setState(nextState);
        setRecognizing(true);
        onLiveStatusChange(true);
      } else {
        setRecognizing(false);
        onLiveStatusChange(false);
      }
      mumuConnectedRef.current = initiallyConnected;
      setMumuConnected(initiallyConnected);
      setShareActive(false);

      const intervalMs = Math.max(420, settings.recognition_interval_ms || 420);
      const runTick = async () => {
        if (adbBusyRef.current) return;
        // When disconnected, probe gently every ~4 ticks (~1.7s) and refresh running MuMu instance list
        if (!mumuConnectedRef.current) {
          reconnectTickRef.current += 1;
          if (reconnectTickRef.current % 4 !== 1) return;
        }
        adbBusyRef.current = true;
        try {
          if (!mumuConnectedRef.current) {
            const list = await refreshMumuInstances();
            if (list.length > 0 && selectedPortRef.current === null) {
              const preferred = list.find((x) => x.app_label === "阴阳师") || list[0];
              selectedPortRef.current = preferred.port;
              setSelectedPort(preferred.port);
            }
          }
          const s = await api.adbSnapRecognize(selectedPortRef.current ?? undefined);
          consecutiveErrRef.current = 0;
          setState(s);
          // Fire recommendation immediately when board changes (zero React render/useEffect delay)
          const nextSig = [
            s.ally_ban.shikigami_id || "",
            s.enemy_ban.shikigami_id || "",
            ...s.ally_slots.slice(0, 5).map((x) => x.shikigami_id || ""),
            ...s.enemy_slots.slice(0, 5).map((x) => x.shikigami_id || ""),
          ].join("|");
          if (nextSig !== lastRecSigRef.current) {
            lastRecSigRef.current = nextSig;
            void runRecommendRef.current(s);
          }
          if (s.mumu_disconnected) {
            if (mumuConnectedRef.current) {
              mumuConnectedRef.current = false;
              setMumuConnected(false);
              setRecognizing(false);
              onLiveStatusChange(false);
            }
          } else {
            if (!mumuConnectedRef.current) {
              api.startRecognition("adb_screencap").catch(() => {});
              mumuConnectedRef.current = true;
              setMumuConnected(true);
              setRecognizing(true);
              onLiveStatusChange(true);
            }
            if (s.preview_jpeg) {
              drawImageDataUrlOnCanvas(s.preview_jpeg);
            }
          }
        } catch (e: any) {
          consecutiveErrRef.current += 1;
          // Require 2 consecutive failures before marking disconnected so brief hiccups never drop connection
          if (consecutiveErrRef.current >= 2 && mumuConnectedRef.current) {
            mumuConnectedRef.current = false;
            setMumuConnected(false);
            setRecognizing(false);
            onLiveStatusChange(false);
          }
          showToast(e.message || "MuMu 截屏失败");
        } finally {
          adbBusyRef.current = false;
        }
      };

      tickFnRef.current = runTick;
      startHeartbeat(intervalMs, () => {
        void runTick();
      });
    },
    [settings.recognition_interval_ms, drawImageDataUrlOnCanvas, onLiveStatusChange, refreshMumuInstances, startHeartbeat, stopHeartbeat]
  );

  // Document Picture-in-Picture floating recommendation window
  const updatePipContent = useCallback((r: RecommendationResponse, s?: RecognitionState | null) => {
    const win = pipWindowRef.current;
    if (!win || win.closed) return;
    if (win.document.title !== "银耳斗技小助手") {
      win.document.title = "银耳斗技小助手";
    }
    const el = win.document.getElementById("pip-root");
    if (!el) return;
    const isLight = document.documentElement.dataset.theme === "light";
    const pal = isLight
      ? {
          bg: "#f1f5f9",
          card: "#ffffff",
          cardBorder: "rgba(15,23,42,0.12)",
          winBorder: "rgba(180,83,9,0.35)",
          text: "#0f172a",
          muted: "#64748b",
          gold: "#b45309",
          azure: "#0284c7",
          crimson: "#dc2626",
          emerald: "#059669",
          enemyBg: "rgba(220,38,38,0.08)",
          enemyBorder: "rgba(220,38,38,0.28)",
          enemyPct: "#b91c1c",
        }
      : {
          bg: "#0b0e17",
          card: "#171d2f",
          cardBorder: "rgba(148,163,184,0.12)",
          winBorder: "rgba(229,185,108,0.28)",
          text: "#f1f5f9",
          muted: "#94a3b8",
          gold: "#e5b96c",
          azure: "#38bdf8",
          crimson: "#fb7185",
          emerald: "#34d399",
          enemyBg: "#2a1720",
          enemyBorder: "rgba(225,75,91,0.33)",
          enemyPct: "#fda4af",
        };
    const wr = (r.winrate.point * 100).toFixed(1);
    const pipExcludedAlly = new Set<string>(
      [
        s?.ally_ban.shikigami_id,
        s?.enemy_ban.shikigami_id,
        ...(s?.ally_slots.slice(0, 5).map((x) => x.shikigami_id) || []),
      ].filter(Boolean) as string[]
    );
    const pipExcludedEnemy = new Set<string>(
      [
        s?.ally_ban.shikigami_id,
        s?.enemy_ban.shikigami_id,
        ...(s?.enemy_slots.slice(0, 5).map((x) => x.shikigami_id) || []),
      ].filter(Boolean) as string[]
    );
    const allyHtml = r.ally_next_picks
      .filter((x) => !pipExcludedAlly.has(x.shikigami_id))
      .slice(0, 3)
      .map(
        (x, i) => {
          const soulChips = (x.likely_souls || [])
            .slice(0, 2)
            .map((sl) => {
              const sc = getSoulBadgeColors(sl.name, isLight);
              return `<span style="display:inline-block;padding:0px 5px;border-radius:4px;font-size:9.5px;font-weight:600;line-height:14px;border:1px solid ${sc.borderColor};background:${sc.background};color:${sc.color};">${sl.name}</span>`;
            })
            .join("");
          return `<div style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding:6px 8px;background:${pal.card};border-radius:8px;margin-bottom:5px;border:1px solid ${pal.cardBorder};">
            <div style="display:flex;align-items:center;gap:8px;min-width:0;">
              <span style="font-size:11px;font-weight:700;color:${i === 0 ? pal.gold : pal.muted};width:16px;text-align:center;">#${i + 1}</span>
              <img src="/api/shikigami/${x.shikigami_id}/avatar" alt="${x.name}" style="width:28px;height:28px;border-radius:6px;object-fit:cover;border:1px solid ${x.color_hex || pal.gold};flex-shrink:0;" onerror="this.style.display='none'" />
              <div style="min-width:0;">
                <div style="font-weight:700;font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${x.name}</div>
                ${soulChips ? `<div style="display:flex;gap:3px;flex-wrap:wrap;margin-top:2px;">${soulChips}</div>` : ""}
              </div>
            </div>
            <div style="text-align:right;flex-shrink:0;line-height:1.25;">
              <div style="color:${pal.gold};font-weight:700;font-size:13px;">${(x.score * 100).toFixed(1)}分</div>
              <div style="font-size:10px;color:${pal.muted};">胜率 ${(x.predicted_winrate * 100).toFixed(1)}% <span style="color:${x.winrate_delta >= 0 ? pal.emerald : pal.crimson};font-weight:600;">${x.winrate_delta >= 0 ? "+" : ""}${(x.winrate_delta * 100).toFixed(1)}%</span></div>
            </div>
          </div>`;
        }
      )
      .join("");
    const enemyHtml = r.enemy_next_picks
      .filter((x) => !pipExcludedEnemy.has(x.shikigami_id))
      .slice(0, 3)
      .map(
        (x) => {
          const topSoul = x.likely_souls?.[0]?.name || "";
          const sc = topSoul ? getSoulBadgeColors(topSoul, isLight) : null;
          const soulBox = topSoul && sc
            ? `<span style="display:inline-block;padding:0px 4px;margin-left:3px;border-radius:4px;font-size:9.5px;font-weight:600;line-height:14px;border:1px solid ${sc.borderColor};background:${sc.background};color:${sc.color};">${topSoul}</span>`
            : "";
          return `<span style="display:inline-flex;align-items:center;gap:5px;padding:3px 8px 3px 4px;background:${pal.enemyBg};border:1px solid ${pal.enemyBorder};border-radius:8px;font-size:12px;margin:2px;">
            <img src="/api/shikigami/${x.shikigami_id}/avatar" alt="${x.name}" style="width:20px;height:20px;border-radius:4px;object-fit:cover;flex-shrink:0;" onerror="this.style.display='none'" />
            <span>${x.name}${soulBox} <b style="color:${pal.enemyPct};">${(x.probability * 100).toFixed(0)}%</b></span>
          </span>`;
        }
      )
      .join("");
    const enemyPickedSoulsHtml = (s?.enemy_slots.slice(0, 5) || [])
      .filter((sl) => Boolean(sl.shikigami_id))
      .map((sl) => {
        const sArr = (r.enemy_board_souls?.[sl.shikigami_id || ""] || []).slice(0, 2);
        if (!sArr.length) return "";
        const boxes = sArr
          .map((x) => {
            const sc = getSoulBadgeColors(x.name, isLight);
            return `<span style="padding:0px 4px;border-radius:4px;font-size:9.5px;font-weight:600;border:1px solid ${sc.borderColor};background:${sc.background};color:${sc.color};">${x.name}</span>`;
          })
          .join(" ");
        return `<span style="display:inline-flex;align-items:center;gap:3px;font-size:10px;padding:2px 5px;border-radius:5px;background:${pal.card};border:1px solid ${pal.cardBorder};color:${pal.text};">${sl.name} ${boxes}</span>`;
      })
      .filter(Boolean)
      .join("");
    const allyPickedSoulsHtml = (s?.ally_slots.slice(0, 5) || [])
      .filter((sl) => Boolean(sl.shikigami_id))
      .map((sl) => {
        const sArr = (r.ally_board_souls?.[sl.shikigami_id || ""] || []).slice(0, 2);
        if (!sArr.length) return "";
        const boxes = sArr
          .map((x) => {
            const sc = getSoulBadgeColors(x.name, isLight);
            return `<span style="padding:0px 4px;border-radius:4px;font-size:9.5px;font-weight:600;border:1px solid ${sc.borderColor};background:${sc.background};color:${sc.color};">${x.name}</span>`;
          })
          .join(" ");
        return `<span style="display:inline-flex;align-items:center;gap:3px;font-size:10px;padding:2px 5px;border-radius:5px;background:${pal.card};border:1px solid ${pal.cardBorder};color:${pal.text};">${sl.name} ${boxes}</span>`;
      })
      .filter(Boolean)
      .join("");
    const boardSoulsBlock =
      allyPickedSoulsHtml || enemyPickedSoulsHtml
        ? `<div style="margin-top:8px;">
            ${allyPickedSoulsHtml ? `<div style="font-size:11px;color:${pal.azure};margin-bottom:3px;font-weight:600;">我方常见御魂</div><div style="display:flex;flex-wrap:wrap;gap:3px;margin-bottom:5px;">${allyPickedSoulsHtml}</div>` : ""}
            ${enemyPickedSoulsHtml ? `<div style="font-size:11px;color:${pal.crimson};margin-bottom:3px;font-weight:600;">敌方可能御魂</div><div style="display:flex;flex-wrap:wrap;gap:3px;">${enemyPickedSoulsHtml}</div>` : ""}
          </div>`
        : "";
    const boardSummary = s
      ? `我方 ${s.ally_slots.slice(0, 5).filter((x) => x.shikigami_id).length}/5 · 对方 ${s.enemy_slots.slice(0, 5).filter((x) => x.shikigami_id).length}/5`
      : "";
    el.innerHTML = `
      <div style="font-family:-apple-system,BlinkMacSystemFont,'PingFang SC',sans-serif;background:${pal.bg};color:${pal.text};min-height:100vh;box-sizing:border-box;">
        <div style="position:sticky;top:0;z-index:10;display:flex;justify-content:space-between;align-items:center;padding:8px 12px;background:${pal.card};border-bottom:1px solid ${pal.winBorder};">
          <span style="display:inline-flex;align-items:center;gap:6px;">
            <img src="/app-icon.png?v=2" alt="银耳" style="width:18px;height:18px;border-radius:5px;object-fit:cover;border:1px solid ${pal.winBorder};" onerror="this.style.display='none'" />
            <strong style="color:${pal.gold};font-size:13.5px;letter-spacing:0.02em;">银耳斗技小助手</strong>
          </span>
          <span style="font-size:11px;color:${pal.muted};">${boardSummary}</span>
        </div>
        <div style="padding:10px 12px 12px;">
          <div style="display:flex;align-items:baseline;justify-content:space-between;background:${pal.card};padding:10px 12px;border-radius:8px;margin-bottom:10px;border:1px solid ${pal.winBorder};">
            <span style="font-size:12px;color:${pal.muted};">预估胜率</span>
            <span style="font-size:24px;font-weight:800;color:${pal.gold};">${wr}%</span>
          </div>
          <div style="font-size:12px;color:${pal.azure};margin-bottom:5px;font-weight:600;">我方推荐</div>
          ${allyHtml}
          <div style="font-size:12px;color:${pal.crimson};margin:8px 0 4px;font-weight:600;">敌方预测</div>
          <div style="display:flex;flex-wrap:wrap;gap:2px;">${enemyHtml}</div>
          ${boardSoulsBlock}
        </div>
      </div>
    `;
  }, []);

  // Keep main view soul badges & open PiP floating window synchronized with Day/Night theme toggles
  useEffect(() => {
    const obs = new MutationObserver(() => {
      setIsLightTheme(document.documentElement.dataset.theme === "light");
      if (rec) updatePipContent(rec, state);
    });
    obs.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    return () => obs.disconnect();
  }, [rec, state, updatePipContent]);

  const runRecommend = useCallback(
    async (curState?: RecognitionState | null) => {
      const target = curState || state;
      const ally_picks = target
        ? (target.ally_slots.slice(0, 5).map((s) => s.shikigami_id).filter(Boolean) as string[])
        : [];
      const enemy_picks = target
        ? (target.enemy_slots.slice(0, 5).map((s) => s.shikigami_id).filter(Boolean) as string[])
        : [];
      const seq = ++recSeqRef.current;
      try {
        const res = await api.recommend({
          ally_picks,
          enemy_picks,
          ally_ban: target?.ally_ban.shikigami_id || null,
          enemy_ban: target?.enemy_ban.shikigami_id || null,
          respect_pool: false,
          top_k: 5,
        });
        if (seq !== recSeqRef.current) return;
        setRec(res);
        updatePipContent(res, target);
      } catch (e: any) {
        if (seq === recSeqRef.current) {
          showToast(e.message || "推荐请求失败");
        }
      }
    },
    [state, updatePipContent]
  );

  useEffect(() => {
    runRecommendRef.current = runRecommend;
  }, [runRecommend]);

  // On mount: load state and automatically connect MuMu + start monitoring if available
  useEffect(() => {
    let cancelled = false;
    api
      .getRecognitionState()
      .then((s) => {
        if (cancelled) return;
        setState(s);
        setRecognizing(s.active);
        onLiveStatusChange(s.active);
      })
      .catch(() => {});

    refreshMumuInstances()
      .then(async (list) => {
        if (cancelled) return;
        const preferred =
          list.find((x) => x.app_label === "阴阳师") || list[0] || null;
        const initPort = preferred ? preferred.port : undefined;
        if (initPort !== undefined) {
          selectedPortRef.current = initPort;
          setSelectedPort(initPort);
        }
        const res = await api.getMumuPreview(initPort);
        if (cancelled) return;
        selectedPortRef.current = res.port;
        setSelectedPort(res.port);
        lastPreviewUrlRef.current = res.preview_jpeg;
        drawImageDataUrlOnCanvas(res.preview_jpeg);
        await startMumuMonitoring(res.port, true);
      })
      .catch(async () => {
        if (cancelled) return;
        /* MuMu not running yet: keep red light & auto-reconnect loop active */
        await startMumuMonitoring(undefined, false);
      });

    const onResumeFocus = () => {
      if (document.visibilityState === "visible" && tickFnRef.current) {
        void tickFnRef.current();
      }
    };
    window.addEventListener("focus", onResumeFocus);
    document.addEventListener("visibilitychange", onResumeFocus);

    return () => {
      cancelled = true;
      window.removeEventListener("focus", onResumeFocus);
      document.removeEventListener("visibilitychange", onResumeFocus);
      stopHeartbeat();
      if (wsRef.current) {
        wsRef.current.close();
        wsRef.current = null;
      }
      if (streamRef.current) {
        streamRef.current.getTracks().forEach((t) => t.stop());
        streamRef.current = null;
      }
      onLiveStatusChange(false);
      api.stopRecognition().catch(() => {});
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Auto-refresh recommendations whenever recognized BP picks/bans change (deduped with immediate adb-snap trigger)
  const boardSig = state
    ? [
        state.ally_ban.shikigami_id || "",
        state.enemy_ban.shikigami_id || "",
        ...state.ally_slots.slice(0, 5).map((s) => s.shikigami_id || ""),
        ...state.enemy_slots.slice(0, 5).map((s) => s.shikigami_id || ""),
      ].join("|")
    : "";
  useEffect(() => {
    if (state && boardSig !== lastRecSigRef.current) {
      lastRecSigRef.current = boardSig;
      runRecommend(state);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [boardSig, state]);

  const handleSelectMumuPort = async (nextPort: number) => {
    selectedPortRef.current = nextPort;
    setSelectedPort(nextPort);
    try {
      const res = await api.getMumuPreview(nextPort);
      lastPreviewUrlRef.current = res.preview_jpeg;
      drawImageDataUrlOnCanvas(res.preview_jpeg);
      await startMumuMonitoring(nextPort, true);
    } catch (e: any) {
      mumuConnectedRef.current = false;
      setMumuConnected(false);
      setRecognizing(false);
      onLiveStatusChange(false);
      showToast(e.message || "切换 MuMu 模拟器失败");
    }
  };

  const handleOpenPip = async () => {
    try {
      let win: Window | null = null;
      let usedDocPip = false;
      const anyWin = window as any;
      if (anyWin.documentPictureInPicture?.requestWindow) {
        win = await anyWin.documentPictureInPicture.requestWindow({ width: 340, height: 390 });
        usedDocPip = true;
      } else {
        win = window.open("", "yys_pip", "width=360,height=420,resizable=yes");
      }
      if (!win) {
        showToast("悬浮窗被浏览器拦截，请允许弹窗或在 Chrome/Edge 中打开。");
        return;
      }
      if (!usedDocPip) {
        win.document.open();
        win.document.write(
          `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8" /><title>银耳斗技小助手</title><link rel="icon" type="image/png" href="${window.location.origin}/favicon.png?v=2" /></head><body style="margin:0;"><div id="pip-root"></div></body></html>`
        );
        win.document.close();
      } else {
        win.document.title = "银耳斗技小助手";
        if (win.document.head) {
          let titleEl = win.document.head.querySelector("title");
          if (!titleEl) {
            titleEl = win.document.createElement("title");
            win.document.head.appendChild(titleEl);
          }
          titleEl.textContent = "银耳斗技小助手";
          if (!win.document.head.querySelector("link[rel='icon']")) {
            const link = win.document.createElement("link");
            link.rel = "icon";
            link.type = "image/png";
            link.href = `${window.location.origin}/favicon.png?v=2`;
            win.document.head.appendChild(link);
          }
        }
        win.document.body.style.margin = "0";
        win.document.body.innerHTML = `<div id="pip-root"></div>`;
      }
      pipWindowRef.current = win;
      if (rec) updatePipContent(rec, state);
    } catch (e: any) {
      showToast(`无法打开悬浮窗：${e.message || e}`);
    }
  };

  const avatarMap = React.useMemo(
    () => Object.fromEntries(shikigamiList.map((s) => [s.id, s.has_icon_template])),
    [shikigamiList]
  );

  const renderSlot = (slot: SlotState, side: "ally" | "enemy", idx: number) => {
    const isOnmyoji = idx === 5;
    const label = isOnmyoji ? "阴阳师" : `${idx + 1}手`;
    const likelySouls =
      !isOnmyoji && slot.shikigami_id
        ? (side === "ally" ? rec?.ally_board_souls : rec?.enemy_board_souls)?.[slot.shikigami_id] || []
        : [];
    const soulShort = likelySouls
      .slice(0, 2)
      .map((s) => s.name)
      .join("/");
    const soulTooltip = likelySouls.length
      ? `\n可能御魂：${likelySouls
          .map((s) => (s.source === "scraped" ? `${s.name} ${Math.round(s.rate * 100)}% (${s.count}场)` : s.name))
          .join(" · ")}`
      : "";
    const tooltip = slot.shikigami_id
      ? `${side === "ally" ? "我方" : "对方"} ${label}：${slot.name}${soulTooltip}`
      : `${side === "ally" ? "我方" : "对方"} ${label}（待识别）`;
    return (
      <div
        key={`${side}-${idx}`}
        className={`slot-tile readonly ${slot.shikigami_id ? "filled" : ""} ${slot.low_confidence ? "low-conf" : ""}`}
        title={tooltip}
      >
        {slot.shikigami_id ? (
          <>
            <ShikigamiAvatar
              shikigamiId={slot.shikigami_id}
              name={slot.name}
              colorHex={slot.color_hex}
              hasAvatar={Boolean(avatarMap[slot.shikigami_id])}
              size={30}
              shape="square"
              title={tooltip}
            />
            <div className="slot-caption" title={slot.name}>
              {slot.name}
            </div>
            {likelySouls.length > 0 && (
              <div
                className="soul-chip slot-mini"
                style={getSoulBadgeStyle(likelySouls[0].name, isLightTheme)}
                title={soulTooltip.trim()}
              >
                {soulShort}
              </div>
            )}
          </>
        ) : (
          <div
            className="slot-empty-circle"
            style={{ color: slot.low_confidence ? "#f59e0b" : undefined }}
          >
            {slot.low_confidence ? "?" : "·"}
          </div>
        )}
      </div>
    );
  };

  const [navControlsHost, setNavControlsHost] = useState<HTMLElement | null>(null);
  useEffect(() => {
    setNavControlsHost(document.getElementById("nav-live-controls"));
  }, []);
  const isLiveConnected = mumuConnected && recognizing && !state?.mumu_disconnected;

  const navControlsNode = (
    <>
      <span
        aria-label={isLiveConnected ? "已连接 MuMu" : "未连接 MuMu"}
        title={isLiveConnected ? "已连接 MuMu 实时监测" : "未连接 MuMu（启动模拟器后自动连接）"}
        style={{
          width: 10,
          height: 10,
          borderRadius: "50%",
          display: "inline-block",
          cursor: "default",
          userSelect: "none",
          flexShrink: 0,
          background: isLiveConnected ? "#22c55e" : "#ef4444",
          boxShadow: isLiveConnected
            ? "0 0 8px rgba(34, 197, 94, 0.75)"
            : "0 0 6px rgba(239, 68, 68, 0.55)",
        }}
      />

      <select
        value={selectedPort ?? ""}
        onFocus={() => refreshMumuInstances()}
        onChange={(e) => {
          const p = Number(e.target.value);
          if (p) handleSelectMumuPort(p);
        }}
        style={{ fontSize: 12, padding: "4px 6px", maxWidth: 148 }}
        title="选择要监测的 MuMu 模拟器实例"
      >
        {mumuInstances.length === 0 ? (
          <option value="">未检测到 MuMu</option>
        ) : (
          mumuInstances.map((inst) => (
            <option key={inst.port} value={inst.port}>
              {inst.name}
            </option>
          ))
        )}
      </select>

      <button
        className={`btn btn-sm ${showPreview ? "btn-primary" : ""}`}
        onClick={() => setShowPreview((v) => !v)}
        title={showPreview ? "隐藏画面预览" : "预览模拟器画面"}
        style={{ padding: "4px 7px" }}
      >
        {showPreview ? <EyeOff size={13} /> : <Eye size={13} />}
      </button>
    </>
  );

  const shortPhaseText = !isLiveConnected
    ? "未连接"
    : state?.phase === "ban"
    ? "Ban 选"
    : state?.phase === "draft"
    ? "翻牌中"
    : state?.phase === "battle"
    ? "战斗中"
    : state?.phase === "settlement"
    ? "结算"
    : "等待 BP";

  const phaseTagClass = !isLiveConnected
    ? ""
    : state?.phase === "ban" || state?.phase === "draft"
    ? "tag-green"
    : state?.phase === "battle"
    ? "tag-blue"
    : state?.phase === "settlement"
    ? "tag-gold"
    : "";

  // Zero-delay client-side guard: never show ally's already-picked or either banned Shikigami in recommendations
  const excludedAllyIds = React.useMemo(() => {
    const ids = new Set<string>();
    if (state?.ally_ban.shikigami_id) ids.add(state.ally_ban.shikigami_id);
    if (state?.enemy_ban.shikigami_id) ids.add(state.enemy_ban.shikigami_id);
    (state?.ally_slots.slice(0, 5) || []).forEach((s) => {
      if (s.shikigami_id) ids.add(s.shikigami_id);
    });
    return ids;
  }, [state]);

  const excludedEnemyIds = React.useMemo(() => {
    const ids = new Set<string>();
    if (state?.ally_ban.shikigami_id) ids.add(state.ally_ban.shikigami_id);
    if (state?.enemy_ban.shikigami_id) ids.add(state.enemy_ban.shikigami_id);
    (state?.enemy_slots.slice(0, 5) || []).forEach((s) => {
      if (s.shikigami_id) ids.add(s.shikigami_id);
    });
    return ids;
  }, [state]);

  const visibleAllyRecs = React.useMemo(
    () => (rec?.ally_next_picks || []).filter((item) => !excludedAllyIds.has(item.shikigami_id)),
    [rec, excludedAllyIds]
  );

  const visibleEnemyRecs = React.useMemo(
    () => (rec?.enemy_next_picks || []).filter((item) => !excludedEnemyIds.has(item.shikigami_id)),
    [rec, excludedEnemyIds]
  );

  // Also refresh open PiP immediately whenever board state changes so excluded picks vanish with 0ms lag
  useEffect(() => {
    if (rec) updatePipContent(rec, state);
  }, [rec, state, updatePipContent]);

  return (
    <div>
      {navControlsHost && createPortal(navControlsNode, navControlsHost)}

      <div className="live-grid">
        {/* LEFT COLUMN: Live Board (clean, no layout shift) */}
        <div className="card">
          <div className="card-header">
            <div className="card-title">
              <Eye size={16} color="var(--gold)" /> 实时 BP 盘面
            </div>
            <span className={`tag ${phaseTagClass}`}>{shortPhaseText}</span>
          </div>

          {/* Ban 2 slots: blue Ban = Ally, red Ban = Enemy (read-only auto recognition) */}
          <div className="ban-row">
            <div className="ban-group">
              <span className="tag tag-blue">Ban</span>
              <div
                className={`ban-tile readonly ally ${state?.ally_ban.shikigami_id ? "filled" : ""}`}
                title={
                  state?.ally_ban.shikigami_id
                    ? `我方 Ban：${state.ally_ban.name}`
                    : "我方 Ban 位（自动识别）"
                }
              >
                {state?.ally_ban.shikigami_id ? (
                  <>
                    <ShikigamiAvatar
                      shikigamiId={state.ally_ban.shikigami_id}
                      name={state.ally_ban.name}
                      colorHex={state.ally_ban.color_hex}
                      hasAvatar={Boolean(avatarMap[state.ally_ban.shikigami_id])}
                      size={30}
                      shape="square"
                      title={`我方 Ban：${state.ally_ban.name}`}
                    />
                    <div className="slot-caption" title={state.ally_ban.name}>
                      {state.ally_ban.name}
                    </div>
                  </>
                ) : (
                  <div className="slot-empty-circle">·</div>
                )}
              </div>
            </div>

            <div className="ban-group">
              <span className="tag tag-red">Ban</span>
              <div
                className={`ban-tile readonly enemy ${state?.enemy_ban.shikigami_id ? "filled" : ""}`}
                title={
                  state?.enemy_ban.shikigami_id
                    ? `对方 Ban：${state.enemy_ban.name}`
                    : "对方 Ban 位（自动识别）"
                }
              >
                {state?.enemy_ban.shikigami_id ? (
                  <>
                    <ShikigamiAvatar
                      shikigamiId={state.enemy_ban.shikigami_id}
                      name={state.enemy_ban.name}
                      colorHex={state.enemy_ban.color_hex}
                      hasAvatar={Boolean(avatarMap[state.enemy_ban.shikigami_id])}
                      size={30}
                      shape="square"
                      title={`对方 Ban：${state.enemy_ban.name}`}
                    />
                    <div className="slot-caption" title={state.enemy_ban.name}>
                      {state.enemy_ban.name}
                    </div>
                  </>
                ) : (
                  <div className="slot-empty-circle">·</div>
                )}
              </div>
            </div>
          </div>

          {/* Ally 6 square avatar slots */}
          <div className="side-block">
            <div className="side-header">
              <span className="side-ally">我方阵容</span>
            </div>
            <div className="slots-row">
              {(state?.ally_slots || Array.from({ length: 6 }, () => ({} as SlotState))).map(
                (slot, i) => renderSlot(slot, "ally", i)
              )}
            </div>
          </div>

          {/* Enemy 6 square avatar slots */}
          <div className="side-block">
            <div className="side-header">
              <span className="side-enemy">对方阵容</span>
            </div>
            <div className="slots-row">
              {(state?.enemy_slots || Array.from({ length: 6 }, () => ({} as SlotState))).map(
                (slot, i) => renderSlot(slot, "enemy", i)
              )}
            </div>
          </div>

          {/* Hidden video for browser share */}
          <video ref={videoRef} muted playsInline style={{ display: "none" }} />

          {/* Optional Preview Canvas (hidden by default until user clicks 「预览」 in top bar) */}
          {showPreview && (
            <div className="preview-box" style={{ marginBottom: 0 }}>
              <canvas
                ref={canvasRef}
                className="preview-canvas"
                style={{ display: shareActive || mumuConnected ? "block" : "none" }}
              />
              {!shareActive && !mumuConnected && (
                <div className="preview-placeholder">
                  <Monitor size={22} style={{ marginBottom: 4, opacity: 0.6 }} />
                  <div>尚未连接模拟器画面</div>
                </div>
              )}
              {(shareActive || mumuConnected) && (
                <label
                  className="btn btn-sm"
                  style={{
                    position: "absolute",
                    top: 8,
                    right: 8,
                    gap: 4,
                    background: "rgba(11,14,23,0.78)",
                    color: "#f1f5f9",
                  }}
                >
                  <input
                    type="checkbox"
                    checked={showRoiOverlay}
                    onChange={(e) => setShowRoiOverlay(e.target.checked)}
                  />
                  ROI 框
                </label>
              )}
            </div>
          )}
        </div>

        {/* RIGHT COLUMN: Compact Smart Draft Recommendations */}
        <div className="card">
          <div className="card-header">
            <div className="card-title">
              <Zap size={16} color="var(--gold)" /> 智能翻牌推荐
            </div>
            <button
              className="btn btn-sm"
              onClick={handleOpenPip}
              title="打开银耳斗技小助手悬浮窗"
            >
              <ExternalLink size={13} /> 悬浮窗
            </button>
          </div>

          {/* Single-number Winrate Card (no range, no bar, no tag) */}
          <div className="winrate-card">
            <div className="winrate-main" style={{ alignItems: "center" }}>
              <span style={{ fontSize: 13, color: "var(--text-secondary)", fontWeight: 500 }}>
                当前局面预估胜率
              </span>
              <span className="winrate-big">
                {rec ? `${(rec.winrate.point * 100).toFixed(1)}%` : "--"}
              </span>
            </div>
          </div>

          {/* Ally Recommendations */}
          <div style={{ marginBottom: 14 }}>
            <div style={{ fontSize: 13.5, fontWeight: 600, color: "var(--azure)", marginBottom: 8 }}>
              我方推荐
            </div>
            <div className="rec-list">
              {visibleAllyRecs.map((item, idx) => {
                const souls = (item.likely_souls || []).slice(0, 2);
                return (
                  <div key={item.shikigami_id} className="rec-item">
                    <div className="rec-left">
                      <div className={`rec-rank ${idx === 0 ? "top1" : ""}`}>{idx + 1}</div>
                      <ShikigamiAvatar
                        shikigamiId={item.shikigami_id}
                        name={item.name}
                        colorHex={item.color_hex}
                        hasAvatar={Boolean(avatarMap[item.shikigami_id])}
                        size={30}
                        shape="square"
                      />
                      <div style={{ minWidth: 0, lineHeight: 1.25 }}>
                        <strong
                          style={{
                            display: "block",
                            fontSize: 13.5,
                            overflow: "hidden",
                            textOverflow: "ellipsis",
                            whiteSpace: "nowrap",
                          }}
                        >
                          {item.name}
                        </strong>
                        {souls.length > 0 && (
                          <div className="soul-chip-row">
                            {souls.map((s) => (
                              <span
                                key={s.name}
                                className="soul-chip"
                                style={getSoulBadgeStyle(s.name, isLightTheme)}
                                title={
                                  s.source === "scraped"
                                    ? `御魂：${s.name}（占比 ${Math.round(s.rate * 100)}%，基于 ${s.total_samples} 场）`
                                    : `常见御魂：${s.name}`
                                }
                              >
                                {s.name}
                              </span>
                            ))}
                          </div>
                        )}
                      </div>
                    </div>
                    <div style={{ textAlign: "right", flexShrink: 0, lineHeight: 1.25 }}>
                      <div style={{ fontWeight: 700, fontSize: 14, color: "var(--gold)" }}>
                        {(item.score * 100).toFixed(1)}分
                      </div>
                      <div style={{ fontSize: 10.5, color: "var(--text-muted)", whiteSpace: "nowrap" }}>
                        胜率 {(item.predicted_winrate * 100).toFixed(1)}%{" "}
                        <span
                          style={{
                            fontWeight: 600,
                            color: item.winrate_delta >= 0 ? "var(--emerald)" : "var(--crimson)",
                          }}
                        >
                          {item.winrate_delta >= 0 ? "+" : ""}
                          {(item.winrate_delta * 100).toFixed(1)}%
                        </span>
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          </div>

          {/* Enemy Predictions */}
          <div>
            <div style={{ fontSize: 13.5, fontWeight: 600, color: "var(--crimson)", marginBottom: 8 }}>
              敌方预测
            </div>
            <div className="rec-list">
              {visibleEnemyRecs.map((item, idx) => {
                const souls = (item.likely_souls || []).slice(0, 2);
                return (
                  <div key={item.shikigami_id} className="rec-item">
                    <div className="rec-left">
                      <div className="rec-rank">{idx + 1}</div>
                      <ShikigamiAvatar
                        shikigamiId={item.shikigami_id}
                        name={item.name}
                        colorHex={item.color_hex}
                        hasAvatar={Boolean(avatarMap[item.shikigami_id])}
                        size={28}
                        shape="square"
                      />
                      <div style={{ minWidth: 0, lineHeight: 1.25 }}>
                        <strong
                          style={{
                            display: "block",
                            fontSize: 13,
                            overflow: "hidden",
                            textOverflow: "ellipsis",
                            whiteSpace: "nowrap",
                          }}
                        >
                          {item.name}
                        </strong>
                        {souls.length > 0 && (
                          <div className="soul-chip-row">
                            {souls.map((s) => (
                              <span
                                key={s.name}
                                className="soul-chip"
                                style={getSoulBadgeStyle(s.name, isLightTheme)}
                                title={
                                  s.source === "scraped"
                                    ? `御魂：${s.name}（占比 ${Math.round(s.rate * 100)}%，基于 ${s.total_samples} 场）`
                                    : `常见御魂：${s.name}`
                                }
                              >
                                {s.name}
                              </span>
                            ))}
                          </div>
                        )}
                      </div>
                    </div>
                    <div style={{ fontWeight: 700, fontSize: 13.5, color: "var(--crimson)", flexShrink: 0 }}>
                      {(item.probability * 100).toFixed(0)}%
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};
