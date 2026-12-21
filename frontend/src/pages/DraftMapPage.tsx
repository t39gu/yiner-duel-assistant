import React, { useCallback, useEffect, useState } from "react";
import { GitBranch, RefreshCw } from "lucide-react";
import { api } from "../api/client";
import { ShikigamiAvatar } from "../components/ShikigamiAvatar";
import type { DraftMapNode, DraftMapResponse, Shikigami } from "../types";

interface Props {
  shikigamiList: Shikigami[];
}

const TreeBranch: React.FC<{ node: DraftMapNode; depth?: number }> = ({ node, depth = 0 }) => {
  const [open, setOpen] = useState(depth < 1);
  return (
    <div style={{ marginLeft: depth > 0 ? 18 : 0 }}>
      <div className="tree-node">
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          {node.children.length > 0 && (
            <button className="btn btn-sm" style={{ padding: "1px 6px" }} onClick={() => setOpen(!open)}>
              {open ? "−" : "+"}
            </button>
          )}
          <span className="tag tag-gold">{node.step}手</span>
          <ShikigamiAvatar
            shikigamiId={node.shikigami_id}
            name={node.name}
            colorHex={node.color_hex}
            hasAvatar
            size={24}
          />
          <strong>{node.name}</strong>
          <span style={{ fontSize: 12, color: "var(--text-muted)" }}>样本 {node.count}</span>
        </div>
        <div style={{ display: "flex", alignItems: "center", gap: 10, fontSize: 12.5 }}>
          <span style={{ color: node.smoothed_winrate >= 0.5 ? "var(--emerald)" : "var(--crimson)", fontWeight: 600 }}>
            平滑胜率 {(node.smoothed_winrate * 100).toFixed(1)}%
          </span>
          <span style={{ color: "var(--text-muted)" }}>
            原始 {(node.winrate * 100).toFixed(1)}% ({node.wins}/{node.count})
          </span>
        </div>
      </div>
      {open && node.children.length > 0 && (
        <div className="tree-branch">
          {node.children.map((ch) => (
            <TreeBranch key={`${node.step}-${ch.shikigami_id}`} node={ch} depth={depth + 1} />
          ))}
        </div>
      )}
    </div>
  );
};

export const DraftMapPage: React.FC<Props> = ({ shikigamiList }) => {
  const [data, setData] = useState<DraftMapResponse | null>(null);
  const [firstPick, setFirstPick] = useState("");
  const [banFilter, setBanFilter] = useState("");
  const [minCount, setMinCount] = useState(2);

  const load = useCallback(async () => {
    const res = await api.getDraftMap({
      first_pick_id: firstPick || undefined,
      ban_filter: banFilter || undefined,
      max_depth: 4,
      min_count: minCount,
    });
    setData(res);
  }, [firstPick, banFilter, minCount]);

  useEffect(() => {
    load();
  }, [load]);

  return (
    <div className="card">
      <div className="card-header">
        <div className="card-title">
          <GitBranch size={16} color="var(--gold)" /> 对局导图（翻牌演变树）
          <span className="tag">样本侧数：{data?.total_samples ?? 0}</span>
        </div>
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
          <select value={firstPick} onChange={(e) => setFirstPick(e.target.value)}>
            <option value="">全部 1 手起手式神</option>
            {shikigamiList
              .filter((s) => s.rarity !== "ONMYOJI")
              .map((s) => (
                <option key={s.id} value={s.id}>
                  1手：{s.name}
                </option>
              ))}
          </select>
          <input
            value={banFilter}
            onChange={(e) => setBanFilter(e.target.value)}
            placeholder="过滤 Ban 环境（如 sp_zen）"
            style={{ width: 170 }}
          />
          <select value={minCount} onChange={(e) => setMinCount(Number(e.target.value))}>
            <option value={1}>最小样本 ≥ 1</option>
            <option value={2}>最小样本 ≥ 2</option>
            <option value={5}>最小样本 ≥ 5</option>
          </select>
          <button className="btn btn-sm" onClick={load}>
            <RefreshCw size={13} /> 刷新导图
          </button>
        </div>
      </div>

      {(data?.roots || []).length === 0 ? (
        <div className="alert alert-info">
          当前筛选下暂无足够翻牌分支样本。请先导入或同步对局，或调低最小样本阈值。
        </div>
      ) : (
        <div>
          {data!.roots.map((root) => (
            <TreeBranch key={root.shikigami_id} node={root} />
          ))}
        </div>
      )}
    </div>
  );
};
