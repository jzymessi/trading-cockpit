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
- 任何代码改动完成后、向用户汇报前，必须执行一键门禁并确认**全部通过**，随后重启预览服务供用户验收：
  ```bash
  ./scripts/verify.sh
  ./scripts/cockpit.sh preview
  ```
  - `verify.sh` 包含：后端 `pytest`（含 AST 只读安全守卫）+ 前端 `tsc --noEmit` + 前端 `vite build`。未跑绿前禁止交差。
  - `cockpit.sh preview` 会在隔离的预览端口 `http://127.0.0.1:8789` 重启当前 Worktree 服务（不干扰主仓库 `8788` 正式服务）；向用户汇报时附上预览地址，并**明确请用户确认是否无误**。
  - **确认后全自动收尾闭环**：一旦用户回复确认（如“没问题”“确认”“可以”），Agent 必须**一次性自动完成**以下动作，无需再分步请示：
    1. 在当前 Worktree 仅暂存并提交本次业务改动文件（严禁提交 `backend/.venv`、`backend/vendor`、`frontend/node_modules` 等软链及 `.env` / `data/`）；
    2. 在主仓库将分支合并回 `main`（优先 `git merge --ff-only`，若遇冲突立即停止并汇报，绝不强行覆盖），自动触发 `.git/hooks/post-merge` 执行 `./scripts/cockpit.sh rebuild` 重建前端并重启 `8788` 正式服务；
    3. 执行普通 `git push origin main` 推送至远端（严禁 `--force`）；
    4. 向用户简明回报：commit hash、`8788` 正式服务状态与远端推送结果。
  - 未收到用户明确确认前，禁止自动合并或推送。

## 4. 总控分级调度与模型分工（动态工作流）
收到需求时，**总控 Agent 先评估风险等级并简短说明调度计划**，再动态决定执行方式（不维护静态子 Agent 模板）：

### 默认模型分工
- **执行开发（写代码 + 自测门禁）**：`Gemini Neon (Medium)`
- **独立代码审查（只提问题，不直接改代码）**：`GPT-6.3 Astra`（通过 Orca 启动独立上下文的 `codex` 会话，与执行上下文完全隔离）

### 风险分级与执行路径
- **L1 低风险**（改样式/配色、改文案、局部 UI 微调、单点小修、补单测）：
  - **调度方式**：1 个执行 Agent（`Gemini Neon (Medium)`）。
  - **闭环流程**：拉独立 Worktree → 修改代码 → 跑绿 `./scripts/verify.sh` → 启动/重启预览服务 `./scripts/cockpit.sh preview`（`http://127.0.0.1:8789`）→ 发消息请用户预览验收 → 用户确认无误后自动提交、合并 `main`（自动重建重启 `8788`）并推送 `origin/main`。
- **L2 中高风险**（止损监控/告警、策略算法、IB/长桥行情解析、后端 API、跨文件改动）：
  - **调度方式**：2 个 Agent 接力（`Gemini Neon (Medium)` 执行 → `GPT-6.3 Astra` 独立审查）。
  - **闭环流程**：
    1. 执行 Agent 在独立 Worktree 完成实现并跑绿 `./scripts/verify.sh`；
    2. 动态唤起独立上下文审查 Agent（`GPT-6.3 Astra`），仅读取 `AGENTS.md` 与 `git diff main`，重点核查：
       - 是否触碰只读安全红线或凭据边界；
       - 边界条件（空持仓、延迟/过期行情、部分止损覆盖、空头方向等）是否遗漏；
       - 是否存在未覆盖测试的新分支。
    3. 审查意见打回执行 Agent 修复并重跑 `./scripts/verify.sh` → 启动/重启预览服务 `./scripts/cockpit.sh preview`（`http://127.0.0.1:8789`）→ 发消息请用户预览验收 → 用户确认无误后自动提交、合并 `main`（自动重建重启 `8788`）并推送 `origin/main`。
- **L3 高风险 / 架构级**（跨模块重构、新增策略体系、安全边界或外部同步机制变更）：
  - **调度方式**：先方案确认 + 多角色动态协作（总控出方案 → 执行实现 → `GPT-6.3 Astra` 独立审查安全与边界）。
  - **闭环流程**：总控先输出简洁修改计划与涉及文件清单，经用户确认后再按 L2 闭环执行与审查。

## 5. 极简记忆维护
- 项目踩坑与反直觉约定记录在 `.agent/MEMORY.md`（动手前先扫一眼）。
- `.agent/MEMORY.md` 硬上限 **80 行**：只记可复用的高价值教训；只要某条教训能固化进单测、Lint 或脚本，立刻转成代码并从文档删除。
