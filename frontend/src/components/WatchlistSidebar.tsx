import { useState, type FormEvent } from "react";
import type { PortfolioSnapshot, WatchlistResponse } from "../types/cockpit";

type EditableGroup = "intraday" | "swing";

export type WatchGroupKind = "positions" | "intraday" | "swing" | "longterm";

interface WatchlistSidebarProps {
  activeSymbol: string;
  watchlist: WatchlistResponse | null;
  portfolio: PortfolioSnapshot | null;
  onSelect: (symbol: string, group?: WatchGroupKind) => void;
  onUpdateWatchlist: (intraday: string[], swing: string[]) => Promise<void>;
}

export function WatchlistSidebar({
  activeSymbol,
  watchlist,
  portfolio,
  onSelect,
  onUpdateWatchlist,
}: WatchlistSidebarProps) {
  const [editingGroup, setEditingGroup] = useState<EditableGroup | null>(null);
  const [newSymbol, setNewSymbol] = useState("");
  const [replacingIndex, setReplacingIndex] = useState<number | null>(null);
  const [replaceText, setReplaceText] = useState("");

  const intradayList = watchlist?.intraday ?? ["SPY", "QQQ"];
  const swingList = watchlist?.swing ?? [];

  const missingStopSymbols = new Set(
    (portfolio?.positions ?? [])
      .filter((p) => p.sec_type === "STK" && !p.has_stop_order && p.symbol !== "SGOV")
      .map((p) => p.symbol),
  );

  const saveGroup = async (group: EditableGroup, nextList: string[]) => {
    const clean = Array.from(
      new Set(nextList.map((s) => s.trim().toUpperCase()).filter(Boolean)),
    );
    if (group === "intraday") {
      await onUpdateWatchlist(clean, swingList);
    } else {
      await onUpdateWatchlist(intradayList, clean);
    }
  };

  const handleAdd = async (e: FormEvent, group: EditableGroup) => {
    e.preventDefault();
    const sym = newSymbol.trim().toUpperCase();
    if (!sym) return;
    const base = group === "intraday" ? intradayList : swingList;
    await saveGroup(group, [...base, sym]);
    setNewSymbol("");
  };

  const handleDelete = async (group: EditableGroup, idx: number) => {
    const base = group === "intraday" ? intradayList : swingList;
    await saveGroup(
      group,
      base.filter((_, i) => i !== idx),
    );
    if (replacingIndex === idx) {
      setReplacingIndex(null);
      setReplaceText("");
    }
  };

  const handleCommitReplace = async (group: EditableGroup, idx: number) => {
    const sym = replaceText.trim().toUpperCase();
    setReplacingIndex(null);
    setReplaceText("");
    if (!sym) return;
    const base = [...(group === "intraday" ? intradayList : swingList)];
    base[idx] = sym;
    await saveGroup(group, base);
  };

  const renderEditableGroup = (group: EditableGroup, title: string, symbols: string[]) => {
    const isEditing = editingGroup === group;
    return (
      <div key={group}>
        <div className="watch-group-header">
          <span>{title}</span>
          <button
            type="button"
            className="watch-edit-btn"
            onClick={() => {
              setEditingGroup(isEditing ? null : group);
              setReplacingIndex(null);
              setNewSymbol("");
            }}
          >
            {isEditing ? "完成" : "编辑"}
          </button>
        </div>

        {symbols.map((sym, idx) =>
          isEditing ? (
            <div key={`${group}-${sym}-${idx}`} className="watch-edit-row">
              {replacingIndex === idx ? (
                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    void handleCommitReplace(group, idx);
                  }}
                  style={{ flex: 1 }}
                >
                  <input
                    className="watch-inline-input"
                    value={replaceText}
                    autoFocus
                    onChange={(e) => setReplaceText(e.target.value)}
                    onBlur={() => void handleCommitReplace(group, idx)}
                  />
                </form>
              ) : (
                <button
                  type="button"
                  className="watch-replace-btn"
                  title="点击替换此股票代码"
                  onClick={() => {
                    setReplacingIndex(idx);
                    setReplaceText(sym);
                  }}
                >
                  {sym}
                </button>
              )}
              <button
                type="button"
                className="watch-del-btn"
                title="删除"
                onClick={() => void handleDelete(group, idx)}
              >
                ×
              </button>
            </div>
          ) : (
            <button
              key={`${group}-${sym}`}
              type="button"
              className={`watch-item ${activeSymbol === sym ? "active" : ""}`}
              onClick={() => onSelect(sym, group)}
            >
              <span>{sym}</span>
              {missingStopSymbols.has(sym) && (
                <span className="dot-warn" title="该持仓未检测到 STP 止损挂单" />
              )}
            </button>
          ),
        )}

        {isEditing && (
          <form className="watch-add-form" onSubmit={(e) => void handleAdd(e, group)}>
            <input
              className="watch-inline-input"
              value={newSymbol}
              onChange={(e) => setNewSymbol(e.target.value)}
              placeholder="+ 新增代码"
            />
          </form>
        )}
      </div>
    );
  };

  const longtermSymbols = watchlist?.longterm ?? [];

  return (
    <aside className="watchlist-sidebar">
      {renderEditableGroup("intraday", "日内 / 0DTE", intradayList)}
      {renderEditableGroup("swing", "波段关注", swingList)}

      {longtermSymbols.length > 0 && (
        <div>
          <div className="watch-group-title">长线 8+1</div>
          {longtermSymbols.map((sym) => (
            <button
              key={`lt-${sym}`}
              type="button"
              className={`watch-item ${activeSymbol === sym ? "active" : ""}`}
              onClick={() => onSelect(sym, "longterm")}
            >
              <span>{sym}</span>
              {missingStopSymbols.has(sym) && (
                <span className="dot-warn" title="该持仓未检测到 STP 止损挂单" />
              )}
            </button>
          ))}
        </div>
      )}
    </aside>
  );
}
