import React, { useCallback, useEffect, useState } from "react";
import { Plus, Search, Star, X } from "lucide-react";
import { api } from "../api/client";
import { BanAvatars, LineupAvatars, ShikigamiAvatar } from "../components/ShikigamiAvatar";
import { ShikigamiPickerModal } from "../components/ShikigamiPickerModal";
import { formatLocalTime } from "../utils/format";
import type { MatchSearchResponse, Shikigami } from "../types";

interface Props {
  shikigamiList: Shikigami[];
  initialSourceFilter?: string;
}

type FilterPickerTarget = "ally" | "enemy" | "ban" | null;

export const BattleSearchPage: React.FC<Props> = ({
  shikigamiList,
}) => {
  const [allyIds, setAllyIds] = useState<string[]>([]);
  const [enemyIds, setEnemyIds] = useState<string[]>([]);
  const [banId, setBanId] = useState<string | null>(null);
  const [pickerTarget, setPickerTarget] = useState<FilterPickerTarget>(null);
  const [rank, setRank] = useState("全部");
  const [result, setResult] = useState("全部");
  const [res, setRes] = useState<MatchSearchResponse | null>(null);

  const nameMap = Object.fromEntries(shikigamiList.map((s) => [s.id, s]));

  const runSearch = useCallback(async () => {
    const data = await api.searchMatches({
      ally: allyIds.join(","),
      enemy: enemyIds.join(","),
      ban: banId ? nameMap[banId]?.name || banId : undefined,
      source: "dashen_adb",
      rank,
      result,
      limit: 100,
    });
    setRes(data);
  }, [allyIds, enemyIds, banId, rank, result]);

  useEffect(() => {
    runSearch();
  }, [runSearch]);

  const handleSelectAvatar = (sid: string | null) => {
    if (!pickerTarget) return;
    if (pickerTarget === "ally") {
      if (sid) {
        setAllyIds((prev) => (prev.includes(sid) ? prev.filter((x) => x !== sid) : [...prev, sid]));
      }
    } else if (pickerTarget === "enemy") {
      if (sid) {
        setEnemyIds((prev) => (prev.includes(sid) ? prev.filter((x) => x !== sid) : [...prev, sid]));
      }
    } else if (pickerTarget === "ban") {
      setBanId(sid);
    }
    setPickerTarget(null);
  };

  const renderAvatarChip = (id: string, onRemove: () => void, borderColor: string) => {
    const sh = nameMap[id];
    return (
      <div
        key={id}
        title={`${sh?.name || id}（点击移除）`}
        onClick={onRemove}
        style={{
          position: "relative",
          display: "inline-flex",
          cursor: "pointer",
          borderRadius: "50%",
          padding: 2,
          border: `2px solid ${borderColor}`,
        }}
      >
        <ShikigamiAvatar
          shikigamiId={id}
          name={sh?.name || id}
          colorHex={sh?.color_hex || borderColor}
          hasAvatar={Boolean(sh?.has_icon_template)}
          size={36}
        />
        <span
          style={{
            position: "absolute",
            top: -4,
            right: -4,
            width: 16,
            height: 16,
            borderRadius: "50%",
            background: "#0f172a",
            border: "1px solid var(--border)",
            color: "#e2e8f0",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
          }}
        >
          <X size={10} />
        </span>
      </div>
    );
  };

  const renderAddAvatarBtn = (title: string, onClick: () => void, accent: string) => (
    <button
      onClick={onClick}
      title={title}
      style={{
        width: 40,
        height: 40,
        borderRadius: "50%",
        border: `1.5px dashed ${accent}`,
        background: "rgba(148, 163, 184, 0.08)",
        color: accent,
        display: "inline-flex",
        alignItems: "center",
        justifyContent: "center",
        cursor: "pointer",
      }}
    >
      <Plus size={18} />
    </button>
  );

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
      <div className="card">
        <div className="card-header">
          <div className="card-title">
            <Search size={16} color="var(--gold)" /> 战报条件检索（仅网易大神）
          </div>
          <button
            className="btn btn-sm"
            onClick={() => {
              setAllyIds([]);
              setEnemyIds([]);
              setBanId(null);
              setRank("全部");
              setResult("全部");
            }}
          >
            重置条件
          </button>
        </div>

        <div
          style={{
            display: "grid",
            gridTemplateColumns: "1fr 1fr auto",
            gap: 16,
            marginBottom: 14,
            alignItems: "start",
          }}
        >
          <div>
            <label className="form-label">我方包含式神（点击头像添加 / 点击已选头像移除）</label>
            <div style={{ display: "flex", alignItems: "center", flexWrap: "wrap", gap: 8, marginTop: 6 }}>
              {allyIds.map((id) =>
                renderAvatarChip(id, () => setAllyIds((prev) => prev.filter((x) => x !== id)), "#38bdf8")
              )}
              {renderAddAvatarBtn("添加我方式神", () => setPickerTarget("ally"), "#38bdf8")}
            </div>
          </div>

          <div>
            <label className="form-label">对方包含式神</label>
            <div style={{ display: "flex", alignItems: "center", flexWrap: "wrap", gap: 8, marginTop: 6 }}>
              {enemyIds.map((id) =>
                renderAvatarChip(id, () => setEnemyIds((prev) => prev.filter((x) => x !== id)), "#fb7185")
              )}
              {renderAddAvatarBtn("添加对方式神", () => setPickerTarget("enemy"), "#fb7185")}
            </div>
          </div>

          <div>
            <label className="form-label">Ban 位筛选</label>
            <div style={{ display: "flex", alignItems: "center", gap: 8, marginTop: 6 }}>
              {banId
                ? renderAvatarChip(banId, () => setBanId(null), "var(--gold)")
                : renderAddAvatarBtn("选择 Ban 式神", () => setPickerTarget("ban"), "var(--gold)")}
            </div>
          </div>
        </div>

        <div className="control-bar">
          <select value={rank} onChange={(e) => setRank(e.target.value)}>
            <option value="全部">全部星级</option>
            <option value="100星+">100★ 以上</option>
            <option value="50星+">50★ 以上</option>
            <option value="名士+">名士（有星）</option>
            <option value="九段">九段</option>
            <option value="八段">八段</option>
          </select>
          <select value={result} onChange={(e) => setResult(e.target.value)}>
            <option value="全部">全部胜负</option>
            <option value="ally_win">我方胜</option>
            <option value="enemy_win">我方负</option>
          </select>
          <button className="btn btn-primary btn-sm" onClick={runSearch}>
            查询战报
          </button>
          <span style={{ marginLeft: "auto", fontSize: 13 }}>
            命中 <strong>{res?.total ?? 0}</strong> 场 · 该对阵胜率{" "}
            <strong style={{ color: "var(--gold)" }}>
              {res ? `${(res.winrate * 100).toFixed(1)}%` : "--"}
            </strong>
          </span>
        </div>
      </div>

      <div className="card">
        <div style={{ overflowX: "auto" }}>
          <table className="data-table">
            <thead>
              <tr>
                <th>时间</th>
                <th>胜负</th>
                <th>我方阵容</th>
                <th>对方阵容</th>
                <th>Ban 位</th>
                <th>星级</th>
              </tr>
            </thead>
            <tbody>
              {(res?.items || []).length === 0 ? (
                <tr>
                  <td colSpan={6} style={{ textAlign: "center", color: "var(--text-muted)", padding: 24 }}>
                    没有匹配的战报记录
                  </td>
                </tr>
              ) : (
                res!.items.map((m) => (
                  <tr key={m.id}>
                    <td style={{ fontSize: 12 }}>{formatLocalTime(m.started_at)}</td>
                    <td>
                      <span
                        className={`tag ${
                          m.result === "ally_win" ? "tag-green" : m.result === "enemy_win" ? "tag-red" : ""
                        }`}
                      >
                        {m.result === "ally_win" ? "胜" : m.result === "enemy_win" ? "负" : "未知"}
                      </span>
                    </td>
                    <td>
                      <LineupAvatars items={m.ally_lineup} onmyoji={m.ally_onmyoji_ref} size={34} />
                    </td>
                    <td>
                      <LineupAvatars items={m.enemy_lineup} onmyoji={m.enemy_onmyoji_ref} size={34} />
                    </td>
                    <td>
                      <BanAvatars allyBans={m.ally_bans} enemyBans={m.enemy_bans} size={30} />
                    </td>
                    <td style={{ fontSize: 12.5, whiteSpace: "nowrap" }}>
                      {(() => {
                        const rk = (m.rank || "").trim();
                        const starMatch = rk.match(/^(\d+)\s*[星★]$/);
                        if (starMatch) {
                          return (
                            <span style={{ display: "inline-flex", alignItems: "center", gap: 3, fontWeight: 600, color: "var(--gold)" }}>
                              {starMatch[1]}
                              <Star size={13} fill="var(--gold)" color="var(--gold)" />
                            </span>
                          );
                        }
                        const scoreMatch = rk.match(/^(\d+)\s*分$/);
                        if (scoreMatch) {
                          return (
                            <span style={{ fontWeight: 600, color: "var(--text-secondary)" }}>
                              {scoreMatch[1]}分
                            </span>
                          );
                        }
                        if (rk === "名士" || rk === "大名士") {
                          return (
                            <span style={{ display: "inline-flex", alignItems: "center", gap: 3, fontWeight: 600, color: "var(--gold)" }}>
                              <Star size={13} fill="var(--gold)" color="var(--gold)" />
                            </span>
                          );
                        }
                        return <span>{rk || "—"}</span>;
                      })()}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>

      {pickerTarget && (
        <ShikigamiPickerModal
          title={
            pickerTarget === "ally"
              ? "选择我方包含式神（头像）"
              : pickerTarget === "enemy"
              ? "选择对方包含式神（头像）"
              : "选择 Ban 位式神（头像）"
          }
          shikigamiList={shikigamiList}
          hideClear={pickerTarget !== "ban"}
          selectedIds={
            pickerTarget === "ally" ? allyIds : pickerTarget === "enemy" ? enemyIds : banId ? [banId] : []
          }
          onSelect={handleSelectAvatar}
          onClose={() => setPickerTarget(null)}
        />
      )}
    </div>
  );
};
