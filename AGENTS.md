# Trading Cockpit — Agent 协作与工程规范

本项目是本地只读交易驾驶舱（FastAPI + Python 3.12 后端，React 19 + TypeScript + Vite + Lightweight Charts 前端）。

## 1. 目录边界
- `backend/cockpit/api/app.py`：FastAPI 路由与静态资源入口。
- `backend/cockpit/ib/`：IBKR TWS / IB Gateway 只读客户端封装。
- `backend/cockpit/providers/`：外部行情数据源（如 Longbridge）。
- `backend/cockpit/services/`：核心业务（期权墙/期权链、持仓与止损单核对、止损监控、Gist 脱敏同步、通知）。
- `backend/cockpit/strategies/`：可插拔策略引擎（新策略优先在此扩展）。
- `backend/tests/test_cockpit.py`：只读安全守卫与核心回归单测。
- `frontend/src/`：单屏式前端（`api/client.ts`、`types/cockpit.ts`、`components/`）。
- `scripts/`：运维与工程门禁脚本（`cockpit.sh`、`verify.sh`、`setup_worktree.sh`、`remote_stop_guard.sh`）。

## 2. 系统不变量（红线，任何改动不可违背）
1. **100% 物理只读**：严禁在 `backend/cockpit/` 下引入或引用 `placeOrder`、`cancelOrder`、`reqGlobalCancel`、`exerciseOptions` 等写交易接口（由 `test_read_only_security_guard` AST 单测强制校验）。
2. **严禁泄漏凭据与本地状态**：禁止读取/提交 `.env`、`backend/.env`、`data/`、`.run/`，禁止在代码或日志中硬编码 API Key、Token 或账号信息。
3. **离线演示模式必可用**：未连接 TWS/IB Gateway 时，后端与前端必须能在离线演示模式下正常启动并通过全部单测。
4. **前端保持极简一屏**：遵循现有紧凑表格式交互，不擅自引入重型依赖或破坏现有布局结构。
5. **隔离开发**：所有功能改动在独立 Git Worktree 分支中进行，不直接在 `main` 上修改。

## 3. 必跑验证门禁（交差前强制执行）
- 在独立 Worktree 首次工作前，如缺少依赖先执行：
  ```bash
  ./scripts/setup_worktree.sh
  ```
- 任何代码改动完成后、向用户汇报前，必须执行一键门禁并确认**全部通过**：
  ```bash
  ./scripts/verify.sh
  ```
  包含：后端 `pytest`（含 AST 只读安全守卫）+ 前端 `tsc --noEmit` + 前端 `vite build`。未跑绿前禁止交差。

## 4. 独立上下文审查（按风险分级）
- **低风险小改动**（文案、局部样式、单点小修）：跑通 `./scripts/verify.sh` 后直接进入 Orca Diff 验收。
- **中高风险改动**（核心交易逻辑、止损监控、策略计算、IB/数据源交互、跨模块重构、安全边界）：执行 Agent 跑绿门禁后，另起一个**独立上下文审查 Agent**，仅读取 `AGENTS.md` 与 `git diff`，重点核查：
  1. 是否触碰只读安全红线或凭据边界；
  2. 边界条件（空持仓、延迟/过期行情、部分止损覆盖、空头方向等）是否遗漏；
  3. 是否存在未覆盖测试的新分支。

## 5. 极简记忆维护
- 项目踩坑与反直觉约定记录在 `.agent/MEMORY.md`（动手前先扫一眼）。
- `.agent/MEMORY.md` 硬上限 **80 行**：只记可复用的高价值教训；只要某条教训能固化进单测、Lint 或脚本，立刻转成代码并从文档删除。
