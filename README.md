# Trading Cockpit（本地只读交易驾驶舱）

面向个人实盘的极简一屏式交易工作台：**纯净 TradingView 内核 K 线 + 表格化期权墙/0DTE 期权链 + IBKR 只读持仓止损核对 + 可插拔策略引擎**。

## 核心特点
1. **100% 只读安全**：后端物理禁用任何 `placeOrder` / `cancelOrder` / `exerciseOptions` 接口（内置 AST 自动化安全单测），并建议在 TWS 中同时开启 **Read-Only API**。
2. **极简一屏锁定（无瀑布流、无杂乱图表/结构图标）**：
   - 左侧：IB 持仓（漏挂止损带红点提示）、日内 0DTE 池、波段池、长线 8+1 池一键秒切。
   - 中央：纯净 `Lightweight Charts` K 线，顶部可按需开关 `VWAP`、`9/21 EMA`、`50/200 SMA`、`IB 持仓/止损线`、`期权墙参考虚线`（默认关）。
   - 右侧三舱专业表格：
     - **日内 / 0DTE**：策略信号槽 + 期权墙关键点位表（Call Wall / Put Wall / Max Pain / Gamma 环境 / ATM IV）+ ATM 核心期权链实时点差与流动性表格。
     - **持仓 & 波段**：IB 实时持仓与 `STP` 止损挂单自动核对表 + 波段 `1R` 以损定仓器 + 未成交挂单表。
     - **长线 8+1**：`QQQ 200 SMA` 牛熊总闸 + 8+1 巨头 `120D` 动量排名与波动率倒数配权差额表。
3. **策略扩展口**：后续研究新的 0DTE 末日期权或波段策略时，只需在 `backend/cockpit/strategies/` 中新增或修改策略实现即可接入前端表格。

## 快速启动
- **方式一（推荐）**：双击项目根目录下的 `启动交易驾驶舱.command`，自动拉起后端（`8788`）与前端（`5173`）并打开浏览器。
- **方式二（命令行）**：
  ```bash
  ./scripts/cockpit.sh start
  ./scripts/cockpit.sh status
  ./scripts/cockpit.sh stop
  ```
- **连接 TWS / IB Gateway**：在界面右上角填入端口（TWS 模拟 `7497` / 实盘 `7496` / IB Gateway `4001`）点击 **连接 TWS** 即可切换为实盘数据；未连接时自动进入离线演示模式，方便周末调试界面和策略。
