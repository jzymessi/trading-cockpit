# 项目记忆（MEMORY）

> 维护规则：本文件硬上限 **80 行**。只记录高复发踩坑与反直觉环境约束；能固化成单测、AST 守卫或脚本的规则，固化后即从此文件移除。

## 环境与 Worktree
- `.venv/`、`backend/vendor/`、`frontend/node_modules/`、`data/` 和 `backend/.env` 均被 `.gitignore` 忽略。新建 Orca Worktree 后，先运行 `./scripts/setup_worktree.sh` 自动软链复用主仓库依赖。
- `scripts/setup_worktree.sh` **有意不复制/不链接** `backend/.env` 与 `data/`，防止并发 Worktree 触碰实盘凭据或写坏本地缓存数据库；测试一律走离线演示模式。

## 验证与安全
- 后端 `pytest` 完整运行约需 20～30 秒，包含 `test_read_only_security_guard`（AST 扫描禁止写交易接口），禁止跳过或放宽该测试。
- 提交前若新增环境变量模板，必须以 `.example` 结尾（如 `backend/.env.xxx.example`），避免被 `.gitignore` 误拦或误传真实 `.env`。
