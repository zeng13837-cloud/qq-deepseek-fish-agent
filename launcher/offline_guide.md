# 大肥鱼智能体系统 V2.0 — 脱离 AI 离线使用与排障速查手册

> 本手册内置于本地工作区控制面板，即使大肥鱼后端、Docker 容器或大模型 API 全部断线，也可随时打开按步骤自助恢复。

---

## 1. 日常一键启停步骤
1. 双击外层工作区目录 `<project-root>\启动大肥鱼控制面板.cmd`（无需打开命令行或 AI 工具）。
2. 在启动大肥鱼前，确认 **Docker Desktop** 已在系统托盘启动就绪（红绿灯第 1 项为绿色）。
3. 点击 **「一键安全启动」**：
   - 控制面板会先运行 **0-Token VPN/代理冲突检测**；
   - 通过后自动执行 `docker compose up -d` 拉起 `dafeiyu-app`（Web 与核心服务）与 `dafeiyu-napcat`（QQ 协议端）；
   - 点击 **「打开 Web 管理台」**（`http://127.0.0.1:8000`），如需扫码登录 QQ 点击 **「打开 NapCat 扫码页」**（`http://127.0.0.1:6099/webui`）。
4. 下班或需要释放内存时，点击 **「安全停止容器」** 即可（数据保存在命名卷 `dafeiyu_db_vol` 中不会丢失）。

---

## 2. 遇到 VPN / TUN 代理冲突拦截怎么办？（重要防封号红线）
* **为什么会拦截？** 当电脑开启 VPN 的 **TUN（虚拟网卡/全局接管）** 或把 QQ/NapCat 流量代理到境外节点时，腾讯会判定实名 QQ 小号“异地登录异常”并强制踢下线甚至要求重置密码。
* **解决步骤**：
  1. 打开你的代理软件（如 Clash Verge / Mihomo），**关闭「TUN 模式 / 虚拟网卡模式」**，仅保留「系统代理」供浏览器或 Docker 拉镜像使用；
  2. 在控制面板点击 **「复检网络出口」**，确认提示“直连网络正常”后，再点「一键安全启动」；
  3. **若刚经历过改密码或风控提示**：进 Web 后台或控制面板开启 **「静默养号观察模式」** 观察 1~3 天（此期间 0-Token 录制和 Web 后台全功能可用，大肥鱼对外零发言，最安全）。

---

## 3. 扫码掉线与防二次封号处理
* **现象**：飞书 Webhook 收到 `[大肥鱼掉线告警]`，或面板显示 NapCat 离线/风控停机锁。
* **正确处理**：
  1. **切勿连续强行重启**：系统已自动开启掉线防高频重连保护；
  2. 先核实网络处于国内直连、没有 TUN 代理；
  3. 打开 NapCat WebUI（`http://127.0.0.1:6099/webui`）检查是否需要重新扫码或手机 QQ 确认登录；
  4. 确认恢复在线后，观察 10 分钟再解除「静默养号模式」。

---

## 4. 防呆备份与一键还原三物理库
* **数据库位置说明**：核心业务库（`core.db`）和公开/私密双向量库（`kb_public_vec.db`、`kb_private_vec.db`）存放在 WSL2 ext4 命名卷 **`dafeiyu_db_vol`** 内，**切勿直接向宿主机文件覆盖拷贝**。
* **安全热备**：点击控制面板 **「立即热备三库」**，会调用 SQLite 在线热备接口将完整快照保存至 `dafeiyu/data/backups/dafeiyu_backup_*.zip`（已物理过滤 `.env` 密钥）。
* **防呆分步还原**：点击 **「从备份 ZIP 还原」** 选择备份文件，控制面板会自动严格按 4 步执行：
  1. 先为当前库打一份 `pre_restore_guard_*.zip` 防呆快照；
  2. 自动停止 `dafeiyu-app` 释放 SQLite WAL 句柄；
  3. 借助临时容器原子替换三库并清理残留 `-wal/-shm` 文件，逐库校验 `PRAGMA integrity_check`（任一失败自动回滚）；
  4. 自动重启服务并等待 `/api/v1/system/health` 恢复绿灯。

---

## 5. C 盘爆满防护与 D 盘 `docker_data.vhdx` 瘦身指引
* **日常清理**：定期在控制面板点击 **「清理悬空 Docker 缓存」**（安全清除无用构建缓存与悬空镜像，绝不删除 `dafeiyu_db_vol` 数据卷）。
* **压缩 `docker_data.vhdx` 释放 D 盘空间（需停止 Docker 后执行）**：
  1. 先在控制面板点击 **「安全停止容器」**，并完全退出桌面右下角的 **Docker Desktop**；
  2. 以管理员身份打开 PowerShell，依次运行：
     ```powershell
     wsl --shutdown
     diskpart
     ```
  3. 在 `diskpart` 提示符内依次输入：
     ```text
     select vdisk file="D:\dafeiyu-workspace\docker\wsl\disk\docker_data.vhdx"
     attach vdisk readonly
     compact vdisk
     detach vdisk
     exit
     ```
  4. 重新打开 Docker Desktop 并启动大肥鱼即可。

---

## 6. 零公网安全远程访问（Tailscale / ZeroTier 指引）
* 出于安全考虑，大肥鱼默认仅绑定 `127.0.0.1:8000` 与 `127.0.0.1:6099`，绝不向公网裸露端口。
* 如需外出用手机/笔记本安全访问家中电脑上的大肥鱼后台：
  1. 在宿主机与手机安装同一账号的 **Tailscale**（或 ZeroTier）；
  2. 组网后在命令行使用 `tailscale serve --bg http://127.0.0.1:8000`（仅对本人 Tailnet 设备可见）；
  3. 切勿将 `6099`（NapCat）暴露到任何公网端口！
