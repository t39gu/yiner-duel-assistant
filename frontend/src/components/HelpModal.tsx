import React from "react";
import { ShieldAlert, X } from "lucide-react";

export const HelpModal: React.FC<{ onClose: () => void }> = ({ onClose }) => (
  <div className="modal-backdrop" onClick={onClose}>
    <div className="modal-panel" onClick={(e) => e.stopPropagation()}>
      <div className="card-header">
        <div className="card-title">银耳斗技小助手 · 使用说明</div>
        <button className="btn btn-sm" onClick={onClose}>
          <X size={15} />
        </button>
      </div>

      <div className="alert alert-warn">
        <ShieldAlert size={16} style={{ flexShrink: 0, marginTop: 2 }} />
        <div>
          <strong>安全边界声明：</strong>本工具仅读取屏幕画面与网易大神已登录页面，<strong>绝不对阴阳师游戏执行任何自动点击、内存读取或注入操作</strong>。ADB 翻页仅用于网易大神 App，且在实时识别运行时自动锁禁同步。
        </div>
      </div>

      <div style={{ display: "flex", flexDirection: "column", gap: 12, fontSize: 13, color: "var(--text-secondary)" }}>
        <div>
          <strong style={{ color: "var(--text-primary)" }}>1. 实时识别（直连 MuMu 自动监测）</strong>
          <p>在「实时识别」页连接 MuMu 模拟器（或共享窗口）后即自动开始监测：进入 Ban/翻牌 时自动通过竖排式神名牌文字与头像识别双方阵容与 Ban 位，对局结束自动读取结算胜负（未捕获胜负画面时记为未知）并保存到「对局历史」。点击任意方格可手动纠正并校准皮肤模板。</p>
        </div>
        <div>
          <strong style={{ color: "var(--text-primary)" }}>2. MuMu 网易大神 ADB 数据同步</strong>
          <p>先在 MuMu 的网易大神里手动登录（程序不保存密码），在「数据同步」页探测 MuMu 端口（默认 16384，多开 +32），确认风控提示后即可串行抓取排行榜/个人战绩。遇验证码、限流或未知页面将自动熔断停止。</p>
        </div>
        <div>
          <strong style={{ color: "var(--text-primary)" }}>3. 模型训练与版本管理</strong>
          <p>仅使用网易大神全服排行榜抓取的完整 5v5 且 ≥10 秒真实战报参与训练。点击「立即训练」即可重算统计表并对比候选模型，满足提升门槛后自动上线，支持随时一键回滚。</p>
        </div>
      </div>
    </div>
  </div>
);
