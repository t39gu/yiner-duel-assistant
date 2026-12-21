import React, { useCallback, useEffect, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Cpu,
  Package,
  Pause,
  Play,
  Plug,
  RefreshCw,
  RotateCcw,
  ShieldAlert,
  Smartphone,
  Trophy,
} from "lucide-react";
import { api } from "../api/client";
import { formatLocalTime } from "../utils/format";
import type { AdbStatus, AvatarSyncStatus, BundleExportResponse, ModelsListResponse, SyncStatus } from "../types";

interface Props {
  onViewSyncedMatches?: () => void;
}

export const DataSyncPage: React.FC<Props> = ({ onViewSyncedMatches }) => {
  const [adb, setAdb] = useState<AdbStatus | null>(null);
  const [mumuInstances, setMumuInstances] = useState<
    { index: number; name: string; port: number; foreground_package: string; app_label: string }[]
  >([]);
  const [portInput, setPortInput] = useState("16384");
  const [syncStatus, setSyncStatus] = useState<SyncStatus | null>(null);
  const [avatarStatus, setAvatarStatus] = useState<AvatarSyncStatus | null>(null);
  const [models, setModels] = useState<ModelsListResponse | null>(null);
  const [topN, setTopN] = useState<number>(() => {
    try {
      const v = Number(localStorage.getItem("yys_sync_top_n"));
      return [50, 100, 200, 500, 1000].includes(v) ? v : 100;
    } catch {
      return 100;
    }
  });
  const [daysWindow, setDaysWindow] = useState<number>(() => {
    try {
      const v = Number(localStorage.getItem("yys_sync_days_window"));
      return [1, 3, 7, 14].includes(v) ? v : 7;
    } catch {
      return 7;
    }
  });
  const [autoTrain, setAutoTrain] = useState<boolean>(() => {
    try {
      const raw = localStorage.getItem("yys_sync_auto_train");
      return raw === null ? true : raw === "true";
    } catch {
      return true;
    }
  });

  useEffect(() => {
    try {
      localStorage.setItem("yys_sync_top_n", String(topN));
      localStorage.setItem("yys_sync_days_window", String(daysWindow));
      localStorage.setItem("yys_sync_auto_train", String(autoTrain));
    } catch {
      /* ignore */
    }
  }, [topN, daysWindow, autoTrain]);

  const [busyAdb, setBusyAdb] = useState(false);
  const [busyTrain, setBusyTrain] = useState(false);
  const [trainResult, setTrainResult] = useState<any>(null);
  const [githubRepo, setGithubRepo] = useState("");
  const [releaseNotes, setReleaseNotes] = useState("");
  const [exporting, setExporting] = useState(false);
  const [exportRes, setExportRes] = useState<BundleExportResponse | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const refreshAll = useCallback(async () => {
    try {
      const [s, av, m, up] = await Promise.all([
        api.getSyncStatus(),
        api.getAvatarSyncStatus(),
        api.listModels(),
        api.getUpdateStatus().catch(() => null),
      ]);
      setSyncStatus(s);
      setAvatarStatus(av);
      setModels(m);
      if (up && up.github_repo) {
        setGithubRepo((prev) => prev || up.github_repo);
      }
    } catch {
      /* ignore */
    }
  }, []);

  const probeAdb = useCallback(async (port?: number) => {
    setBusyAdb(true);
    try {
      const [instRes, st] = await Promise.all([
        api.listMumuInstances().catch(() => ({ instances: [] })),
        api.getAdbStatus(port),
      ]);
      const list = instRes.instances || [];
      setMumuInstances(list);
      setAdb(st);
      if (port) {
        setPortInput(String(port));
      } else {
        const dashenInst = list.find((x) => x.app_label === "网易大神") || list[0];
        setPortInput(String(dashenInst ? dashenInst.port : st.port));
      }
    } catch (e: any) {
      setErr(e.message || "探测 MuMu 失败");
    } finally {
      setBusyAdb(false);
    }
  }, []);

  useEffect(() => {
    refreshAll();
    probeAdb();
  }, [refreshAll, probeAdb]);

  // Poll sync progress while running
  useEffect(() => {
    if (!syncStatus?.running && !avatarStatus?.running) return;
    const t = window.setInterval(refreshAll, 2000);
    return () => window.clearInterval(t);
  }, [syncStatus?.running, avatarStatus?.running, refreshAll]);

  const handleConnectAdb = async (targetPort?: number) => {
    const p = targetPort ?? Number(portInput);
    if (!p) return;
    setBusyAdb(true);
    setErr(null);
    setNotice(null);
    try {
      const res = await api.connectAdb(p);
      setAdb(res.status);
      setPortInput(String(p));
      if (!res.connected) {
        setErr(`连接未成功：${res.connect_message}`);
      }
    } catch (e: any) {
      setErr(e.message || "连接失败");
    } finally {
      setBusyAdb(false);
    }
  };

  const handleStartSync = async () => {
    setErr(null);
    setNotice(null);
    try {
      const res = await api.startSync({
        mode: "leaderboard",
        port: Number(portInput) || 16384,
        top_n: topN,
        days_window: daysWindow,
        auto_train: autoTrain,
      });
      setNotice(
        `同步已启动（${topN > 100 ? `多区轮询 ${topN} 人` : `全服前 ${topN}`} · 近 ${daysWindow} 天，任务 ${res.run_id}）`
      );
      refreshAll();
    } catch (e: any) {
      setErr(e.message || "无法启动同步");
    }
  };

  const handleTrainArena = async (forceAll = false) => {
    setBusyTrain(true);
    setErr(null);
    setNotice(null);
    try {
      const res = await api.trainModels(forceAll);
      setTrainResult(res);
      setNotice(res.gate_reason || "模型赛马已完成");
      refreshAll();
    } catch (e: any) {
      setErr(e.message || "训练失败");
    } finally {
      setBusyTrain(false);
    }
  };

  const handleRollback = async (versionId: string) => {
    setErr(null);
    try {
      const res: any = await api.rollbackModel(versionId);
      const delCount = Array.isArray(res?.deleted_ids) ? res.deleted_ids.length : 0;
      setNotice(
        delCount > 0
          ? `已回滚上线版本 ${versionId}，并删除已取消的训练记录（${delCount} 条）`
          : `已回滚上线版本 ${versionId}`
      );
      refreshAll();
    } catch (e: any) {
      setErr(e.message || "回滚失败");
    }
  };

  const loginBadge = () => {
    if (!adb?.connected) return null;
    if (adb.dashen_login_status === "logged_in") return <span className="tag tag-green">大神已登录</span>;
    if (adb.dashen_login_status === "not_logged_in") return <span className="tag tag-red">大神未登录</span>;
    return <span className="tag tag-amber">待进入大神</span>;
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
      {notice && <div className="alert alert-success" style={{ marginBottom: 0 }}>{notice}</div>}
      {err && <div className="alert alert-danger" style={{ marginBottom: 0 }}>{err}</div>}

      {syncStatus?.circuit_breaker && (
        <div
          className="alert alert-danger"
          style={{ justifyContent: "space-between", alignItems: "center", marginBottom: 0 }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <AlertTriangle size={16} />
            <span>
              <strong>熔断已触发：</strong>
              {syncStatus.circuit_breaker}
            </span>
          </div>
          <button
            className="btn btn-sm btn-danger"
            onClick={async () => {
              await api.clearCircuitBreaker();
              refreshAll();
            }}
          >
            解除熔断
          </button>
        </div>
      )}

      {/* Compact single-row MuMu connection bar */}
      <div
        className="card"
        style={{
          padding: "10px 14px",
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          flexWrap: "wrap",
          gap: 10,
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
          <Smartphone size={15} color="var(--gold)" />
          <strong style={{ fontSize: 13.5 }}>MuMu 连接</strong>
          {mumuInstances.length > 0 ? (
            <select
              value={portInput}
              onChange={(e) => {
                setPortInput(e.target.value);
                handleConnectAdb(Number(e.target.value));
              }}
              style={{ fontSize: 12.5, padding: "5px 8px" }}
            >
              {mumuInstances.map((inst) => (
                <option key={inst.port} value={String(inst.port)}>
                  {inst.name}
                  {inst.app_label ? ` · ${inst.app_label}` : ""} ({inst.port})
                </option>
              ))}
            </select>
          ) : (
            <input
              type="number"
              value={portInput}
              onChange={(e) => setPortInput(e.target.value)}
              style={{ width: 92, fontSize: 12.5, padding: "5px 8px" }}
              placeholder="端口"
            />
          )}
          <button className="btn btn-sm btn-accent" disabled={busyAdb} onClick={() => handleConnectAdb()}>
            <Plug size={12} /> 连接
          </button>
          <button className="btn btn-sm" disabled={busyAdb} onClick={() => probeAdb(Number(portInput) || undefined)}>
            <RefreshCw size={12} />
          </button>
        </div>

        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
          {adb?.connected ? (
            <span className="tag tag-green">
              <CheckCircle2 size={11} /> 已连接 ({adb.port})
            </span>
          ) : (
            <span className="tag tag-red">未连接</span>
          )}
          {loginBadge()}
          <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
            完整战报 <strong>{syncStatus?.real_dashen_matches_total ?? 0}</strong> 场 · 头像{" "}
            <strong>
              {avatarStatus?.total_avatars_saved ?? 0}
              {avatarStatus?.catalog_total ? `/${avatarStatus.catalog_total}` : ""}
            </strong>
          </span>
        </div>
      </div>

      {/* Compact Data & Avatar Collection Card (zero delete buttons; permanently keeps valid 5v5 >=10s matches & avatars) */}
      <div className="card">
        <div className="card-header" style={{ marginBottom: 10 }}>
          <div className="card-title">
            <RefreshCw size={15} color="var(--azure)" /> 网易大神数据抓取
          </div>
          {onViewSyncedMatches && (
            <button className="btn btn-sm" onClick={onViewSyncedMatches}>
              查看战报 ({syncStatus?.real_dashen_matches_total ?? 0}) →
            </button>
          )}
        </div>

        {!syncStatus?.risk_acknowledged && (
          <div className="alert alert-warn" style={{ justifyContent: "space-between", alignItems: "center" }}>
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <ShieldAlert size={15} style={{ flexShrink: 0 }} />
              <span>串行低频抓取网易大神战报（绝不操作游戏），首次使用请确认知晓风险。</span>
            </div>
            <button
              className="btn btn-sm btn-primary"
              onClick={async () => {
                await api.ackSyncRisk(true);
                refreshAll();
              }}
            >
              确认开启
            </button>
          </div>
        )}

        {syncStatus?.live_recognition_active && (
          <div className="alert alert-warn" style={{ marginBottom: 10 }}>
            当前「实时识别」运行中，自动抓取已锁禁（切离实时识别页或断开连接后自动解锁）。
          </div>
        )}

        <div className="control-bar" style={{ gap: 8 }}>
          <select
            value={topN}
            onChange={(e) => setTopN(Number(e.target.value))}
            style={{ fontSize: 12.5 }}
          >
            <option value={50}>全服前 50</option>
            <option value={100}>全服前 100</option>
            <option value={200}>多区轮询 200 人</option>
            <option value={500}>多区轮询 500 人</option>
            <option value={1000}>多区轮询 1000 人</option>
          </select>

          <select value={daysWindow} onChange={(e) => setDaysWindow(Number(e.target.value))} style={{ fontSize: 12.5 }}>
            <option value={1}>近 1 天</option>
            <option value={3}>近 3 天</option>
            <option value={7}>近 7 天</option>
            <option value={14}>近 14 天</option>
          </select>

          <label style={{ display: "inline-flex", alignItems: "center", gap: 5, fontSize: 12.5, color: "var(--text-secondary)" }}>
            <input type="checkbox" checked={autoTrain} onChange={(e) => setAutoTrain(e.target.checked)} />
            抓完自动训练
          </label>

          <button
            className="btn btn-primary btn-sm"
            disabled={!syncStatus?.risk_acknowledged || syncStatus?.running || syncStatus?.paused || syncStatus?.live_recognition_active}
            onClick={handleStartSync}
          >
            <Play size={13} />{" "}
            {syncStatus?.running ? "同步中..." : `同步并${autoTrain ? "训练" : "入库"}`}
          </button>

          {syncStatus?.running && !syncStatus?.paused && (
            <button
              className="btn btn-sm btn-danger"
              onClick={async () => {
                await api.pauseSync();
                refreshAll();
              }}
            >
              <Pause size={13} /> 暂停
            </button>
          )}
          {syncStatus?.paused && (
            <button
              className="btn btn-sm btn-success"
              onClick={async () => {
                await api.resumeSync();
                refreshAll();
              }}
            >
              <Play size={13} /> 恢复
            </button>
          )}
        </div>

        {(syncStatus?.running || avatarStatus?.running || (syncStatus?.progress_message && syncStatus.progress_message !== "空闲")) && (
          <div style={{ marginTop: 10, fontSize: 12, color: "var(--text-secondary)" }}>
            状态：{syncStatus?.running ? syncStatus.progress_message : avatarStatus?.running ? avatarStatus.progress : syncStatus?.progress_message}
          </div>
        )}
      </div>

      {/* Primary Focus: Model Training ("模型赛马") & Version Registry */}
      <div className="card">
        <div className="card-header">
          <div className="card-title">
            <Trophy size={16} color="var(--gold)" /> 模型训练与版本管理
          </div>
          <div style={{ display: "flex", gap: 8 }}>
            <button className="btn btn-primary" disabled={busyTrain} onClick={() => handleTrainArena(false)}>
              <Cpu size={14} /> {busyTrain ? "训练中..." : "立即训练"}
            </button>
            <button className="btn btn-sm" disabled={busyTrain} onClick={() => handleTrainArena(true)}>
              全候选对比
            </button>
          </div>
        </div>

        <div className="metrics-strip">
          <div className="metric-box">
            <div className="metric-label">训练可用对局 N_val</div>
            <div className="metric-val">{models?.n_val_current ?? 0}</div>
          </div>
          <div className="metric-box">
            <div className="metric-label">当前线上模型</div>
            <div className="metric-val" style={{ fontSize: 13 }}>
              {models?.champion ? models.champion.model_type : "未训练"}
            </div>
          </div>
          <div className="metric-box" style={{ gridColumn: "span 2" }}>
            <div className="metric-label">数据量阶梯</div>
            <div className="metric-val" style={{ fontSize: 13, color: "var(--gold)" }}>
              {models?.tier.label || "--"}
            </div>
          </div>
        </div>

        {trainResult?.candidates && (
          <div style={{ marginBottom: 14 }}>
            <div style={{ fontSize: 13, fontWeight: 600, marginBottom: 8 }}>
              本轮赛马对比（基线 Brier = {trainResult.baseline_val?.brier}）
            </div>
            <table className="data-table">
              <thead>
                <tr>
                  <th>候选模型</th>
                  <th>Val Brier</th>
                  <th>Val LogLoss</th>
                  <th>校准 ECE</th>
                  <th>Test 准确率</th>
                  <th>下一手 Top-1 / Top-3</th>
                  <th>学习曲线 (25% → 50% → 100%)</th>
                </tr>
              </thead>
              <tbody>
                {trainResult.candidates.map((c: any) => (
                  <tr key={c.model_type}>
                    <td>
                      <strong>{c.model_type}</strong>
                      {c.model_type === trainResult.model_type && (
                        <span className="tag tag-gold" style={{ marginLeft: 6 }}>胜出</span>
                      )}
                    </td>
                    <td>{c.val.brier}</td>
                    <td>{c.val.logloss}</td>
                    <td>{c.val.ece}</td>
                    <td>{(c.test.accuracy * 100).toFixed(1)}%</td>
                    <td>
                      {(c.next_pick.top1_hit * 100).toFixed(1)}% / {(c.next_pick.top3_hit * 100).toFixed(1)}%
                    </td>
                    <td style={{ fontSize: 12, color: "var(--text-secondary)" }}>
                      {(c.learning_curve || []).map((p: any) => `${Math.round(p.fraction * 100)}%:${p.brier}`).join(" → ")}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        <div style={{ fontSize: 13, fontWeight: 600, marginBottom: 6 }}>模型版本（支持一键回滚）</div>
        <div style={{ overflowX: "auto" }}>
          <table className="data-table">
            <thead>
              <tr>
                <th>版本 ID</th>
                <th>状态</th>
                <th>模型类型</th>
                <th>N_val / N_seq</th>
                <th>Val Brier</th>
                <th>训练时间</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {(models?.versions || []).length === 0 ? (
                <tr>
                  <td colSpan={7} style={{ textAlign: "center", color: "var(--text-muted)" }}>
                    暂无训练记录，点击上方「立即训练」即可开始训练。
                  </td>
                </tr>
              ) : (
                models!.versions.map((v) => (
                  <tr key={v.id}>
                    <td style={{ fontFamily: "monospace", fontSize: 12 }}>{v.id}</td>
                    <td>
                      <span
                        className={`tag ${
                          v.status === "champion" ? "tag-gold" : v.status === "challenger" ? "tag-blue" : ""
                        }`}
                      >
                        {v.status}
                      </span>
                    </td>
                    <td>{v.model_type}</td>
                    <td>
                      {v.n_val} / {v.n_seq}
                    </td>
                    <td>{v.metrics?.selected?.val?.brier ?? "--"}</td>
                    <td style={{ fontSize: 12, color: "var(--text-secondary)" }}>
                      {formatLocalTime(v.trained_at)}
                    </td>
                    <td>
                      {v.status !== "champion" && (
                        <button className="btn btn-sm" onClick={() => handleRollback(v.id)}>
                          <RotateCcw size={12} /> 回滚上线
                        </button>
                      )}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* Admin Release Bundle Publisher (GitHub Releases -> Windows Clients) */}
      <div className="card">
        <div className="card-header" style={{ marginBottom: 10 }}>
          <div className="card-title">
            <Package size={16} color="var(--gold)" /> 发布更新包（分发给 Windows 用户）
          </div>
          <button
            className="btn btn-primary btn-sm"
            disabled={exporting}
            onClick={async () => {
              setExporting(true);
              setErr(null);
              setNotice(null);
              try {
                const res = await api.exportReleaseBundle({
                  github_repo: githubRepo.trim() || undefined,
                  include_icons: true,
                  release_notes: releaseNotes.trim(),
                });
                setExportRes(res);
                setNotice(
                  `更新包导出成功（${res.version}，${res.size_mb} MB），上传到 GitHub Releases 后 Windows 用户即可一键更新！`
                );
              } catch (e: any) {
                setErr(e.message || "导出更新包失败");
              } finally {
                setExporting(false);
              }
            }}
          >
            <Package size={13} /> {exporting ? "打包导出中..." : "一键导出更新包"}
          </button>
        </div>

        <div className="grid-2" style={{ marginBottom: 8 }}>
          <div className="form-field" style={{ marginBottom: 0 }}>
            <label className="form-label">GitHub 仓库（owner/repo，用于生成下载地址）</label>
            <input
              placeholder="例如 yourname/yiner-duel-assistant"
              value={githubRepo}
              onChange={(e) => setGithubRepo(e.target.value)}
            />
          </div>
          <div className="form-field" style={{ marginBottom: 0 }}>
            <label className="form-label">本次更新说明（可选）</label>
            <input
              placeholder="例如 新增 500 场高星对局与最新热门阵容"
              value={releaseNotes}
              onChange={(e) => setReleaseNotes(e.target.value)}
            />
          </div>
        </div>

        <div style={{ fontSize: 12, color: "var(--text-muted)", lineHeight: 1.6 }}>
          导出包含跨平台无 pickle 模型权重、网易大神战报、热门阵容 Top-10 与式神头像（绝不含你的个人对局历史），保存在{" "}
          <code>data/releases/</code>。
        </div>

        {exportRes && (
          <div
            style={{
              marginTop: 10,
              padding: "10px 12px",
              borderRadius: 8,
              background: "var(--bg-elevated)",
              border: "1px solid var(--border)",
              fontSize: 12,
              lineHeight: 1.6,
            }}
          >
            <div>
              <strong>已生成版本：{exportRes.version}</strong>（{exportRes.size_mb} MB · {exportRes.match_count} 场战报 ·{" "}
              {exportRes.hot_lineup_count} 套热门阵容 · 模型 {exportRes.model_type || "无"}）
            </div>
            <div style={{ color: "var(--text-secondary)", wordBreak: "break-all" }}>
              文件：<code>{exportRes.bundle_path}</code> 与 <code>{exportRes.manifest_path}</code>
            </div>
            <div style={{ marginTop: 6, color: "var(--text-muted)" }}>
              上传到 GitHub Releases（网页上传上面两个文件，或终端执行）：
            </div>
            <pre
              style={{
                marginTop: 4,
                padding: 8,
                borderRadius: 6,
                background: "rgba(0,0,0,0.22)",
                fontSize: 11,
                overflowX: "auto",
                userSelect: "all",
              }}
            >
              {exportRes.gh_command}
            </pre>
          </div>
        )}
      </div>
    </div>
  );
};
