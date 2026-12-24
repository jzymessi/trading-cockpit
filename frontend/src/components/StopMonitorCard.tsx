import { useState } from "react";
import type {
  GistSyncResult,
  MarketSessionKind,
  StopMonitorConfigUpdatePayload,
  StopMonitorRulePayload,
  StopMonitorSnapshot,
  StopRuleMode,
} from "../types/cockpit";

interface StopMonitorCardProps {
  currentSymbol: string;
  spotPrice: number | null;
  snapshot: StopMonitorSnapshot | null;
  onSelectSymbol: (sym: string) => void;
  onCheckNow: () => Promise<void>;
  onUpdateConfig: (payload: StopMonitorConfigUpdatePayload) => Promise<void>;
  onAddRule: (payload: StopMonitorRulePayload) => Promise<void>;
  onDeleteRule: (ruleId: string) => Promise<void>;
  onAckAlert: (ruleId?: string) => Promise<void>;
  onTestPush: () => Promise<{ ok: boolean; channels_sent: string[]; errors: string[] }>;
  onSyncGist: () => Promise<GistSyncResult>;
}

const SESSION_BADGE: Record<MarketSessionKind, { label: string; cls: string }> = {
  RTH: { label: "常规盘", cls: "bull" },
  PRE: { label: "盘前", cls: "warn" },
  POST: { label: "盘后", cls: "warn" },
  OVERNIGHT: { label: "夜盘", cls: "alert" },
  CLOSED: { label: "休市", cls: "neutral" },
};

export function StopMonitorCard({
  currentSymbol,
  spotPrice,
  snapshot,
  onSelectSymbol,
  onCheckNow,
  onUpdateConfig,
  onAddRule,
  onDeleteRule,
  onAckAlert,
  onTestPush,
  onSyncGist,
}: StopMonitorCardProps) {
  const [showSettings, setShowSettings] = useState(false);
  const [showAddForm, setShowAddForm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);

  // Bark & 远端 Gist 设置表单
  const [barkUrlInput, setBarkUrlInput] = useState("");
  const [gistTokenInput, setGistTokenInput] = useState("");
  const [gistIdInput, setGistIdInput] = useState("");
  const [barkLevel, setBarkLevel] = useState<"active" | "timeSensitive" | "critical">(
    snapshot?.config.bark_level ?? "critical",
  );
  const [confirmTicksInput, setConfirmTicksInput] = useState(
    String(snapshot?.config.default_confirm_ticks ?? 2),
  );

  // 新增手动监控规则表单
  const [ruleSymbol, setRuleSymbol] = useState(currentSymbol);
  const [ruleSide, setRuleSide] = useState<"LONG" | "SHORT">("LONG");
  const [ruleMode, setRuleMode] = useState<StopRuleMode>("TRAILING_PCT");
  const [ruleValue, setRuleValue] = useState("5.0");
  const [ruleHwm, setRuleHwm] = useState("");
  const [ruleConfirm, setRuleConfirm] = useState("2");

  const cfg = snapshot?.config;
  const sessionInfo = SESSION_BADGE[snapshot?.session_now ?? "RTH"];

  const handleTest = async () => {
    setBusy(true);
    setStatusMsg(null);
    try {
      const res = await onTestPush();
      if (res.ok) {
        setStatusMsg(`已发送测试通知: ${res.channels_sent.join(" + ")}`);
      } else {
        setStatusMsg(res.errors.join("; ") || "未启用有效推送通道");
      }
    } catch (err) {
      setStatusMsg(`测试失败: ${String(err)}`);
    } finally {
      setBusy(false);
    }
  };

  const handleSaveConfig = async () => {
    setBusy(true);
    setStatusMsg(null);
    try {
      const payload: StopMonitorConfigUpdatePayload = {
        bark_level: barkLevel,
        default_confirm_ticks: Math.max(1, Math.min(10, Number(confirmTicksInput) || 2)),
      };
      if (barkUrlInput.trim()) {
        payload.bark_url = barkUrlInput.trim();
      }
      if (gistTokenInput.trim()) {
        payload.gist_token = gistTokenInput.trim();
      }
      if (gistIdInput.trim()) {
        payload.gist_id = gistIdInput.trim();
      }
      await onUpdateConfig(payload);
      setBarkUrlInput("");
      setGistTokenInput("");
      setGistIdInput("");
      setStatusMsg("通知与远端同步配置已保存");
    } catch (err) {
      setStatusMsg(`保存失败: ${String(err)}`);
    } finally {
      setBusy(false);
    }
  };

  const handleSyncGist = async () => {
    setBusy(true);
    setStatusMsg(null);
    try {
      const res = await onSyncGist();
      setStatusMsg(res.message || (res.ok ? "同步成功" : "同步失败"));
    } catch (err) {
      setStatusMsg(`同步失败: ${String(err)}`);
    } finally {
      setBusy(false);
    }
  };

  const handleCreateRule = async () => {
    const sym = ruleSymbol.trim().toUpperCase();
    const numVal = Number(ruleValue);
    if (!sym || !Number.isFinite(numVal) || numVal <= 0) {
      setStatusMsg("请填写有效标的与数值");
      return;
    }
    setBusy(true);
    setStatusMsg(null);
    try {
      const hwmNum = Number(ruleHwm);
      const payload: StopMonitorRulePayload = {
        symbol: sym,
        side: ruleSide,
        mode: ruleMode,
        trail_value: ruleMode === "FIXED" ? null : numVal,
        fixed_stop_price: ruleMode === "FIXED" ? numVal : null,
        high_water_mark: Number.isFinite(hwmNum) && hwmNum > 0 ? hwmNum : null,
        confirm_ticks: Math.max(1, Math.min(10, Number(ruleConfirm) || 2)),
      };
      await onAddRule(payload);
      setShowAddForm(false);
      setStatusMsg(`已添加 ${sym} 24h 止损监护`);
    } catch (err) {
      setStatusMsg(`添加失败: ${String(err)}`);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="card">
      <div className="card-title">
        <span>
          24h 移动止损监护
          <span className={`tag ${sessionInfo.cls}`} style={{ marginLeft: 6 }}>
            {sessionInfo.label}
          </span>
        </span>
        <div className="inline-controls">
          <button
            type="button"
            className="action-btn"
            disabled={busy}
            onClick={() => {
              setRuleSymbol(currentSymbol);
              setRuleHwm(spotPrice ? spotPrice.toFixed(2) : "");
              setShowAddForm((v) => !v);
            }}
          >
            + 规则
          </button>
          <button
            type="button"
            className="action-btn"
            disabled={busy}
            onClick={() => setShowSettings((v) => !v)}
          >
            Bark设置
          </button>
          <button
            type="button"
            className="action-btn"
            disabled={busy}
            onClick={() => void onCheckNow()}
          >
            巡检
          </button>
        </div>
      </div>

      {/* 运行状态栏 */}
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          fontSize: 11,
          color: "var(--muted)",
          marginBottom: 6,
          gap: 6,
          flexWrap: "wrap",
        }}
      >
        <span>
          Bark:{" "}
          <strong className={cfg?.bark_url_configured ? "pos-text" : "warn-text"}>
            {cfg?.bark_url_configured ? cfg.bark_url_masked : "未配置"}
          </strong>
          {snapshot?.last_check_at ? ` · 上次 ${snapshot.last_check_at}` : ""}
        </span>
        <div className="inline-controls">
          <button
            type="button"
            className="action-btn"
            disabled={busy}
            onClick={() => void onUpdateConfig({ alert_24h: !(cfg?.alert_24h ?? true) })}
            title="切换全天候 24h 报警或仅盘前/盘后/夜盘报警"
          >
            {cfg?.alert_24h ?? true ? "24h全时" : "仅盘外"}
          </button>
          <button type="button" className="action-btn" disabled={busy} onClick={() => void handleTest()}>
            测试推送
          </button>
          <button
            type="button"
            className="action-btn"
            disabled={busy}
            onClick={() => void handleSyncGist()}
            title="将当前 IB 托管止损 + 手动规则脱敏推送到 GitHub 私有 Gist，供朋友 Mac 24h 自动拉取盯盘"
          >
            ☁️ 同步远端
          </button>
        </div>
      </div>

      {cfg?.gist_id && (
        <div style={{ fontSize: 10.5, color: "var(--subtle)", marginBottom: 4 }}>
          远端 Gist: <code>{cfg.gist_id}</code>
          {cfg.gist_last_sync_at ? ` · 上次同步 ${cfg.gist_last_sync_at}` : ""}
        </div>
      )}

      {statusMsg && (
        <div style={{ fontSize: 11, color: "var(--accent)", marginBottom: 6 }}>{statusMsg}</div>
      )}

      {/* Bark 配置折叠区 */}
      {showSettings && (
        <div
          style={{
            padding: 8,
            borderRadius: 6,
            background: "var(--input-bg)",
            border: "1px solid var(--border)",
            marginBottom: 8,
          }}
        >
          <div className="calc-grid" style={{ gridTemplateColumns: "1fr" }}>
            <div className="calc-field">
              <label>Bark 推送链接（如 https://api.day.app/你的Key）</label>
              <input
                type="password"
                placeholder={cfg?.bark_url_configured ? "已配置（留空则保持不变）" : "粘贴 Bark App 中的设备链接"}
                value={barkUrlInput}
                onChange={(e) => setBarkUrlInput(e.target.value)}
              />
            </div>
          </div>
          <div className="calc-grid" style={{ gridTemplateColumns: "1fr 1fr", marginTop: 6 }}>
            <div className="calc-field">
              <label>Bark 提醒级别</label>
              <select
                value={barkLevel}
                onChange={(e) =>
                  setBarkLevel(e.target.value as "active" | "timeSensitive" | "critical")
                }
                style={{
                  background: "var(--input-bg)",
                  color: "var(--text)",
                  border: "1px solid var(--border-strong)",
                  borderRadius: 4,
                  padding: "4px 6px",
                  fontSize: 11.5,
                }}
              >
                <option value="critical">重要警告 (穿透静音响铃)</option>
                <option value="timeSensitive">时效性通知</option>
                <option value="active">普通亮屏</option>
              </select>
            </div>
            <div className="calc-field">
              <label>防插针确认次数</label>
              <input
                value={confirmTicksInput}
                onChange={(e) => setConfirmTicksInput(e.target.value)}
              />
            </div>
          </div>
          <div className="calc-grid" style={{ gridTemplateColumns: "1fr 1fr", marginTop: 6 }}>
            <div className="calc-field">
              <label>GitHub Token（仅需 gist 权限）</label>
              <input
                type="password"
                placeholder={cfg?.gist_configured ? `已配置 ${cfg.gist_token_masked}` : "用于同步规则给远端 Mac"}
                value={gistTokenInput}
                onChange={(e) => setGistTokenInput(e.target.value)}
              />
            </div>
            <div className="calc-field">
              <label>私有 Gist ID（首次留空自动创建）</label>
              <input
                placeholder={cfg?.gist_id || "留空首次同步自动生成"}
                value={gistIdInput}
                onChange={(e) => setGistIdInput(e.target.value)}
              />
            </div>
          </div>
          <div style={{ display: "flex", justifyContent: "flex-end", gap: 6, marginTop: 6 }}>
            <button
              type="button"
              className="action-btn"
              disabled={busy}
              onClick={() => void handleSaveConfig()}
            >
              保存设置
            </button>
          </div>
        </div>
      )}

      {/* 新增手动规则折叠区 */}
      {showAddForm && (
        <div
          style={{
            padding: 8,
            borderRadius: 6,
            background: "var(--input-bg)",
            border: "1px solid var(--border)",
            marginBottom: 8,
          }}
        >
          <div className="calc-grid" style={{ gridTemplateColumns: "1fr 1fr 1fr" }}>
            <div className="calc-field">
              <label>标的</label>
              <input
                value={ruleSymbol}
                onChange={(e) => setRuleSymbol(e.target.value.toUpperCase())}
              />
            </div>
            <div className="calc-field">
              <label>方向</label>
              <select
                value={ruleSide}
                onChange={(e) => setRuleSide(e.target.value as "LONG" | "SHORT")}
                style={{
                  background: "var(--input-bg)",
                  color: "var(--text)",
                  border: "1px solid var(--border-strong)",
                  borderRadius: 4,
                  padding: "4px 6px",
                  fontSize: 11.5,
                }}
              >
                <option value="LONG">多单</option>
                <option value="SHORT">空单</option>
              </select>
            </div>
            <div className="calc-field">
              <label>类型</label>
              <select
                value={ruleMode}
                onChange={(e) => setRuleMode(e.target.value as StopRuleMode)}
                style={{
                  background: "var(--input-bg)",
                  color: "var(--text)",
                  border: "1px solid var(--border-strong)",
                  borderRadius: 4,
                  padding: "4px 6px",
                  fontSize: 11.5,
                }}
              >
                <option value="TRAILING_PCT">移动 %</option>
                <option value="TRAILING_AMT">移动 $</option>
                <option value="FIXED">固定价</option>
              </select>
            </div>
          </div>
          <div className="calc-grid" style={{ gridTemplateColumns: "1fr 1fr 1fr", marginTop: 6 }}>
            <div className="calc-field">
              <label>
                {ruleMode === "TRAILING_PCT"
                  ? "回撤 %"
                  : ruleMode === "TRAILING_AMT"
                    ? "回撤 $"
                    : "止损价 $"}
              </label>
              <input value={ruleValue} onChange={(e) => setRuleValue(e.target.value)} />
            </div>
            <div className="calc-field">
              <label>基准高点(可选)</label>
              <input
                value={ruleHwm}
                placeholder="自动取现价"
                onChange={(e) => setRuleHwm(e.target.value)}
              />
            </div>
            <div className="calc-field">
              <label>确认次数</label>
              <input value={ruleConfirm} onChange={(e) => setRuleConfirm(e.target.value)} />
            </div>
          </div>
          <div style={{ display: "flex", justifyContent: "flex-end", gap: 6, marginTop: 6 }}>
            <button
              type="button"
              className="action-btn"
              disabled={busy}
              onClick={() => void handleCreateRule()}
            >
              添加监护
            </button>
          </div>
        </div>
      )}

      {/* 监护列表 */}
      {(snapshot?.items.length ?? 0) > 0 ? (
        <table className="data-table">
          <thead>
            <tr>
              <th>标的</th>
              <th>现价</th>
              <th>动态止损</th>
              <th>距离</th>
              <th>状态</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            {snapshot!.items.map((it) => (
              <tr
                key={it.id}
                className="clickable-row"
                title={it.note || `${it.source} · HWM=${it.high_water_mark ?? "—"}`}
                onClick={() => onSelectSymbol(it.symbol)}
              >
                <td>
                  <strong>{it.symbol}</strong>
                  <div style={{ fontSize: 10, color: "var(--subtle)" }}>
                    {it.source === "ib_auto" ? "IB托管" : "手动"}
                    {it.mode === "TRAILING_PCT" && it.trail_value ? ` -${it.trail_value}%` : ""}
                    {it.mode === "TRAILING_AMT" && it.trail_value ? ` -$${it.trail_value}` : ""}
                  </div>
                </td>
                <td>{it.current_price != null ? it.current_price.toFixed(2) : "—"}</td>
                <td className={it.triggered ? "neg-text" : ""}>
                  {it.stop_price != null ? it.stop_price.toFixed(2) : "—"}
                </td>
                <td
                  className={
                    it.distance_pct == null
                      ? ""
                      : it.distance_pct <= 0
                        ? "neg-text"
                        : it.distance_pct <= 1.2
                          ? "warn-text"
                          : "pos-text"
                  }
                >
                  {it.distance_pct != null ? `${it.distance_pct.toFixed(1)}%` : "—"}
                </td>
                <td>
                  {it.triggered ? (
                    <span className="tag alert">已触发</span>
                  ) : it.ib_protected_now ? (
                    <span className="tag grade-a">IB+监护</span>
                  ) : (
                    <span className="tag warn" title="当前时段 IB 不自动触发，已由驾驶舱接管盯盘">
                      盘外接管
                    </span>
                  )}
                </td>
                <td
                  onClick={(e) => {
                    e.stopPropagation();
                  }}
                >
                  {it.triggered && !it.acknowledged ? (
                    <button
                      type="button"
                      className="action-btn"
                      onClick={() => void onAckAlert(it.id)}
                    >
                      静默
                    </button>
                  ) : it.source === "manual" ? (
                    <button
                      type="button"
                      className="action-btn"
                      onClick={() => void onDeleteRule(it.id)}
                    >
                      删
                    </button>
                  ) : null}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <div style={{ color: "var(--subtle)", fontSize: 11.5 }}>
          连接 TWS 后自动接管 IB 移动止损挂单；未连 TWS 时点右上角「+ 规则」即可 24h 盯盘发 Bark。
        </div>
      )}
    </div>
  );
}
