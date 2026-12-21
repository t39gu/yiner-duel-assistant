import React, { useEffect, useRef, useState } from "react";
import { CheckCircle2, Download, RefreshCw, Upload, X } from "lucide-react";
import { api } from "../api/client";
import { formatLocalTime } from "../utils/format";
import type { AppSettings, LocalUpdateStatus, RemoteUpdateCheck } from "../types";

interface Props {
  settings: AppSettings;
  isAdmin?: boolean;
  onUpdated: (next: AppSettings) => void;
  onDataUpdated?: () => void;
  onClose: () => void;
}

export const SettingsDrawer: React.FC<Props> = ({
  settings,
  isAdmin = false,
  onUpdated,
  onDataUpdated,
  onClose,
}) => {
  const [form, setForm] = useState<AppSettings>(settings);
  const [saving, setSaving] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);

  const [updStatus, setUpdStatus] = useState<LocalUpdateStatus | null>(null);
  const [checkRes, setCheckRes] = useState<RemoteUpdateCheck | null>(null);
  const [checking, setChecking] = useState(false);
  const [applying, setApplying] = useState(false);
  const [updMsg, setUpdMsg] = useState<{ kind: "ok" | "err"; text: string } | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const loadUpdateStatus = async () => {
    try {
      setUpdStatus(await api.getUpdateStatus());
    } catch {
      /* ignore */
    }
  };

  useEffect(() => {
    loadUpdateStatus();
  }, []);

  const save = async () => {
    setSaving(true);
    setMsg(null);
    try {
      const next = await api.updateSettings(form);
      onUpdated(next);
      setMsg("偏好设置已保存。");
      loadUpdateStatus();
    } catch (e: any) {
      setMsg(e.message || "保存失败");
    } finally {
      setSaving(false);
    }
  };

  const handleCheckUpdate = async () => {
    setChecking(true);
    setUpdMsg(null);
    try {
      // Save source fields first so check uses what the user typed
      await api.updateSettings({
        update_github_repo: form.update_github_repo || "",
        update_manifest_url: form.update_manifest_url || "",
        update_mirror_prefix: form.update_mirror_prefix || "",
      });
      const res = await api.checkUpdate();
      setCheckRes(res);
      setUpdStatus(res.local);
      if (!res.ok) {
        setUpdMsg({ kind: "err", text: res.error || "检查更新失败" });
      } else if (res.has_update && res.remote) {
        setUpdMsg({
          kind: "ok",
          text: `发现新数据包 ${res.remote.version}（${res.remote.match_count} 场战报 · ${(res.remote.size_bytes / 1024 / 1024).toFixed(2)} MB），点击下方即可一键安全更新！`,
        });
      } else {
        setUpdMsg({ kind: "ok", text: "当前本地模型与对局数据已是最新版本。" });
      }
    } catch (e: any) {
      setUpdMsg({ kind: "err", text: e.message || "检查更新失败" });
    } finally {
      setChecking(false);
    }
  };

  const handleApplyRemote = async () => {
    setApplying(true);
    setUpdMsg(null);
    try {
      const res = await api.applyRemoteUpdate();
      setUpdMsg({
        kind: "ok",
        text: `已更新至 ${res.version}：新增 ${res.added_matches} 场战报、${res.hot_lineups_saved} 套热门阵容、模型 ${res.installed_model_type || "已更新"}（个人对局历史完好保留）。`,
      });
      setCheckRes(null);
      await loadUpdateStatus();
      onDataUpdated?.();
    } catch (e: any) {
      setUpdMsg({ kind: "err", text: e.message || "下载更新失败" });
    } finally {
      setApplying(false);
    }
  };

  const handleImportZip = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    setApplying(true);
    setUpdMsg(null);
    try {
      const res = await api.importBundleZip(file);
      setUpdMsg({
        kind: "ok",
        text: `离线导入成功（${res.version}）：新增 ${res.added_matches} 场战报、${res.hot_lineups_saved} 套热门阵容、模型 ${res.installed_model_type || "已更新"}（个人对局历史完好保留）。`,
      });
      await loadUpdateStatus();
      onDataUpdated?.();
    } catch (err: any) {
      setUpdMsg({ kind: "err", text: err.message || "导入更新包失败" });
    } finally {
      setApplying(false);
    }
  };

  return (
    <div className="drawer-backdrop" onClick={onClose}>
      <div className="drawer-panel" onClick={(e) => e.stopPropagation()}>
        <div className="card-header">
          <div className="card-title">偏好设置</div>
          <button className="btn btn-sm" onClick={onClose}>
            <X size={15} />
          </button>
        </div>

        {/* One-Click Model & Data Update (GitHub Releases / Offline ZIP) */}
        <h4 style={{ fontSize: 13, color: "var(--gold)", marginBottom: 8 }}>模型与对局数据更新</h4>
        <div
          style={{
            padding: "10px 12px",
            borderRadius: 10,
            background: "var(--bg-elevated)",
            border: "1px solid var(--border)",
            marginBottom: 10,
            fontSize: 12,
            color: "var(--text-secondary)",
            lineHeight: 1.6,
          }}
        >
          <div>
            当前数据包版本：<strong>{updStatus?.applied_version || "内置初始版本"}</strong>
            {updStatus?.applied_at ? `（${formatLocalTime(updStatus.applied_at)}）` : ""}
          </div>
          <div>
            本地模型：<strong>{updStatus?.local_model_type || "未加载"}</strong> · 战报{" "}
            <strong>{updStatus?.local_dashen_matches ?? 0}</strong> 场 · 热门阵容{" "}
            <strong>{updStatus?.local_hot_lineups ?? 0}</strong> 套
          </div>
          <div style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 2 }}>
            安全合并：仅更新模型、大神战报、热门阵容与新式神头像，绝不覆盖你的个人对局历史。
          </div>
        </div>

        <div className="form-field">
          <label className="form-label">GitHub 发布仓库（如 yourname/yiner-duel-assistant）</label>
          <input
            placeholder="owner/repo"
            value={form.update_github_repo || ""}
            onChange={(e) => setForm({ ...form, update_github_repo: e.target.value })}
          />
        </div>
        <div className="form-field">
          <label className="form-label">国内加速代理前缀（可选，直连失败自动切换）</label>
          <input
            placeholder="https://ghfast.top/"
            value={form.update_mirror_prefix || ""}
            onChange={(e) => setForm({ ...form, update_mirror_prefix: e.target.value })}
          />
        </div>

        <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginBottom: 10 }}>
          <button className="btn btn-sm" disabled={checking || applying} onClick={handleCheckUpdate}>
            <RefreshCw size={13} /> {checking ? "检查中..." : "检查更新"}
          </button>
          <button
            className="btn btn-primary btn-sm"
            disabled={applying || checking || !(form.update_github_repo || form.update_manifest_url || checkRes?.has_update)}
            onClick={handleApplyRemote}
          >
            <Download size={13} /> {applying ? "更新中..." : "一键下载并更新"}
          </button>
          <button
            className="btn btn-sm"
            disabled={applying}
            onClick={() => fileInputRef.current?.click()}
            title="从本地选择 bundle-*.zip 更新包离线导入"
          >
            <Upload size={13} /> 导入 .zip 包
          </button>
          <input
            ref={fileInputRef}
            type="file"
            accept=".zip"
            style={{ display: "none" }}
            onChange={handleImportZip}
          />
        </div>

        {updMsg && (
          <div
            className={`alert ${updMsg.kind === "ok" ? "alert-success" : "alert-danger"}`}
            style={{ marginBottom: 14, fontSize: 12 }}
          >
            {updMsg.kind === "ok" && <CheckCircle2 size={14} style={{ flexShrink: 0 }} />}
            <span>{updMsg.text}</span>
          </div>
        )}

        <h4 style={{ fontSize: 13, color: "var(--gold)", margin: "14px 0 8px" }}>实时识别</h4>
        <div className="form-field">
          <label className="form-label">截屏间隔</label>
          <select
            value={form.recognition_interval_ms}
            onChange={(e) => setForm({ ...form, recognition_interval_ms: Number(e.target.value) })}
          >
            <option value={500}>0.5 秒（推荐）</option>
            <option value={800}>0.8 秒</option>
            <option value={1000}>1.0 秒（省电）</option>
          </select>
        </div>

        {isAdmin && (
          <>
            <h4 style={{ fontSize: 13, color: "var(--gold)", margin: "16px 0 8px" }}>网易大神同步限速</h4>
            <div className="grid-2">
              <div className="form-field">
                <label className="form-label">每日操作上限</label>
                <input
                  type="number"
                  value={form.sync_daily_limit}
                  onChange={(e) => setForm({ ...form, sync_daily_limit: Number(e.target.value) })}
                />
              </div>
              <div className="form-field">
                <label className="form-label">当前赛季</label>
                <input
                  value={form.current_season}
                  onChange={(e) => setForm({ ...form, current_season: e.target.value })}
                />
              </div>
            </div>
            <div className="grid-2">
              <div className="form-field">
                <label className="form-label">最小延迟（秒）</label>
                <input
                  type="number"
                  step="0.5"
                  value={form.sync_delay_min}
                  onChange={(e) => setForm({ ...form, sync_delay_min: Number(e.target.value) })}
                />
              </div>
              <div className="form-field">
                <label className="form-label">最大延迟（秒）</label>
                <input
                  type="number"
                  step="0.5"
                  value={form.sync_delay_max}
                  onChange={(e) => setForm({ ...form, sync_delay_max: Number(e.target.value) })}
                />
              </div>
            </div>
          </>
        )}

        {msg && <div className="alert alert-success" style={{ marginTop: 12 }}>{msg}</div>}

        <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, marginTop: 16 }}>
          <button className="btn" onClick={onClose}>关闭</button>
          <button className="btn btn-primary" disabled={saving} onClick={save}>
            {saving ? "保存中..." : "保存偏好"}
          </button>
        </div>
      </div>
    </div>
  );
};
