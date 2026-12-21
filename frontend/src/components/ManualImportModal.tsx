import React, { useState } from "react";
import { Database, FileText, Sparkles, X } from "lucide-react";
import { api } from "../api/client";

interface Props {
  onClose: () => void;
  onImported: () => void;
}

const SAMPLE_TEXT = `鬼吞 禅镜 须佐 言灵 SP阎魔 vs 空面 因幡 天照 祸津神 龙珏 胜 Ban白藏主
神荒 白藏主 祸津神 驴妈 日和坊 vs 离 SP红叶 食灵 鬼吞 浪川 胜 Ban须佐
空面 因幡 天照 祸津神 龙珏 vs 鬼吞 禅镜 须佐 白藏主 泷 负 Ban禅镜`;

export const ManualImportModal: React.FC<Props> = ({ onClose, onImported }) => {
  const [tab, setTab] = useState<"text" | "json" | "demo">("text");
  const [textVal, setTextVal] = useState(SAMPLE_TEXT);
  const [jsonVal, setJsonVal] = useState(
    JSON.stringify(
      [
        {
          ally_lineup: ["鬼吞", "禅镜", "须佐", "言灵", "SP阎魔"],
          enemy_lineup: ["空面", "因幡", "天照", "祸津神", "龙珏"],
          ally_ban: "白藏主",
          enemy_ban: "神荒",
          result: "ally_win",
          rank: "名士",
          server: "手动导入",
        },
      ],
      null,
      2
    )
  );
  const [demoCount, setDemoCount] = useState(160);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const handleImport = async () => {
    setBusy(true);
    setMsg(null);
    setErr(null);
    try {
      if (tab === "text") {
        const res = await api.importText(textVal);
        setMsg(`导入完成：新增 ${res.added} 场，去重跳过 ${res.skipped} 场。`);
      } else if (tab === "json") {
        const parsed = JSON.parse(jsonVal);
        const arr = Array.isArray(parsed) ? parsed : [parsed];
        const res = await api.importJson(arr);
        setMsg(`JSON 导入完成：新增 ${res.added} 场，去重跳过 ${res.skipped} 场。`);
      } else {
        const res = await api.generateDemoMatches(demoCount);
        setMsg(`已生成练习示例对局：新增 ${res.added} 场（已标记为 seed_demo，可随时一键清空）。`);
      }
      onImported();
    } catch (e: any) {
      setErr(e.message || "导入失败");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-panel" onClick={(e) => e.stopPropagation()}>
        <div className="card-header">
          <div className="card-title">
            <Database size={16} /> 手动导入战报 / 练习数据
          </div>
          <button className="btn btn-sm" onClick={onClose}>
            <X size={15} />
          </button>
        </div>

        <div style={{ display: "flex", gap: 6, marginBottom: 14 }}>
          <button className={`btn btn-sm ${tab === "text" ? "btn-primary" : ""}`} onClick={() => setTab("text")}>
            <FileText size={13} /> 战报文本粘贴
          </button>
          <button className={`btn btn-sm ${tab === "json" ? "btn-primary" : ""}`} onClick={() => setTab("json")}>
            JSON 批量导入
          </button>
          <button className={`btn btn-sm ${tab === "demo" ? "btn-primary" : ""}`} onClick={() => setTab("demo")}>
            <Sparkles size={13} /> 生成练习示例集
          </button>
        </div>

        {tab === "text" && (
          <div className="form-field">
            <label className="form-label">
              每行一场，支持简称，格式：<code>我方5式神 vs 对方5式神 胜/负 Ban某式神</code>
            </label>
            <textarea rows={7} value={textVal} onChange={(e) => setTextVal(e.target.value)} />
          </div>
        )}

        {tab === "json" && (
          <div className="form-field">
            <label className="form-label">JSON 数组（式神名支持全称或简称自动匹配）：</label>
            <textarea rows={9} value={jsonVal} onChange={(e) => setJsonVal(e.target.value)} style={{ fontFamily: "monospace", fontSize: 12 }} />
          </div>
        )}

        {tab === "demo" && (
          <div className="alert alert-info" style={{ flexDirection: "column" }}>
            <div>
              用于尚未同步大量真实战报前，体验「模型赛马 / 对局导图 / 实时推荐 / 战报搜索」全链路。所有练习数据带有
              <code>seed_demo</code> 来源标签，可在对局历史页一键清除。
            </div>
            <div style={{ display: "flex", alignItems: "center", gap: 8, marginTop: 6 }}>
              <span>生成场次：</span>
              <input
                type="number"
                min={30}
                max={1000}
                value={demoCount}
                onChange={(e) => setDemoCount(Number(e.target.value))}
                style={{ width: 96 }}
              />
            </div>
          </div>
        )}

        {msg && <div className="alert alert-success">{msg}</div>}
        {err && <div className="alert alert-danger">{err}</div>}

        <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
          <button className="btn" onClick={onClose}>
            关闭
          </button>
          <button className="btn btn-primary" disabled={busy} onClick={handleImport}>
            {busy ? "处理中..." : "执行导入"}
          </button>
        </div>
      </div>
    </div>
  );
};
