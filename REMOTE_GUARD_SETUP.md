# 远端 Mac 24 小时移动止损监护部署指南（零 TWS 登录、纯只读安全）

本方案用于解决“自己电脑上下班合盖/关机无法盯盘”的问题：
- **你的电脑（驾驶舱）**：连你自己的 TWS，买完股票后点击 **IB 持仓 ➔ ☁️ 同步远端**，将脱敏后的止损参数（仅标的、方向、移动止损%、止损价，**绝不含任何密钥或账号**）推到你的 GitHub 私有 Gist。
- **朋友的 Mac（24h 守护机）**：**不需要登录 TWS / IB 账号，也不需要开浏览器**，后台轻量进程每 30 秒自动拉取你的最新止损清单，每 5 秒通过长桥实时盘前/盘后/夜盘报价盯盘，跌破直接推 **Bark 穿透静音响铃**到你的手机。

---

## 第一步：在你自己的电脑上配置一次（2 分钟）

1. 打开 GitHub ➔ Settings ➔ Developer settings ➔ Personal access tokens (Tokens classic) ➔ Generate new token，**只勾选 `gist` 权限**，复制生成的 Token。
2. 在你电脑的驾驶舱里，点 **IB 持仓 ➔ Bark设置**：
   - 填入你的 **Bark 推送链接**（如 `https://api.day.app/你的Key`）；
   - 填入刚刚生成的 **GitHub Token**（私有 Gist ID 留空即可）；
   - 点 **保存设置**。
3. 点一次 **☁️ 同步远端**，系统会自动创建一个**私有 Gist**，并在下方显示 `远端 Gist: <一串ID>`，把这个 `Gist ID` 复制下来。

---

## 第二步：在朋友的 Mac 上部署（3 分钟）

1. 把本项目复制到朋友的 Mac 上（无需拷贝 `data/` 和你的个人 `.env`），在 `backend/` 下建好虚拟环境：
   ```bash
   cd trading-cockpit/backend
   python3 -m venv .venv
   .venv/bin/pip install -e . python-dotenv
   ```
2. 在朋友 Mac 的 `trading-cockpit/backend/.env` 中填入以下 **6 行配置**（长桥建议使用仅勾选“行情只读”权限的密钥，绝无交易权限）：
   ```env
   LONGBRIDGE_APP_KEY=你的长桥只读AppKey
   LONGBRIDGE_APP_SECRET=你的长桥只读AppSecret
   LONGBRIDGE_ACCESS_TOKEN=你的长桥只读AccessToken

   COCKPIT_BARK_URL=https://api.day.app/你的BarkKey
   COCKPIT_GIST_TOKEN=你的GitHub_Gist_Token
   COCKPIT_GIST_ID=第一步生成的私有Gist_ID
   ```
3. 启动 24 小时防休眠守护进程：
   ```bash
   cd trading-cockpit
   chmod +x scripts/remote_stop_guard.sh
   ./scripts/remote_stop_guard.sh start
   ```
4. 查看运行状态与实时日志：
   ```bash
   ./scripts/remote_stop_guard.sh status
   ./scripts/remote_stop_guard.sh logs
   ```

---

## 日常使用体验
- 以后你每次在自己电脑买完票/改完 IB 移动止损单，在驾驶舱点一下 **☁️ 同步远端**，合盖下班即可。
- 朋友的 Mac 会在 **30 秒内**自动热更新你的最新持仓止损清单，全天候盯盘前/盘后/夜盘，触发立刻给你手机发 Bark 强响铃。
