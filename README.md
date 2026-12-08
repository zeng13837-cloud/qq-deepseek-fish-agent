# 大肥鱼智能体系统（Dafeiyu Agent System）

> **Local-First · 双轨物理隔离 · 白盒可视化 RAG · FinOps 成本可控 · QQ 账号安全护盾**

[![Python 3.12+](https://img.shields.io/badge/Python-3.12+-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![React 19](https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=black)](https://react.dev/)
[![SQLite WAL + sqlite-vec](https://img.shields.io/badge/SQLite-WAL%20%2B%20FTS5%20%2B%20sqlite--vec-003B57)](https://github.com/asg017/sqlite-vec)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![CI](https://github.com/zeng13837-cloud/qq-deepseek-fish-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/zeng13837-cloud/qq-deepseek-fish-agent/actions/workflows/ci.yml)

**大肥鱼（Dafeiyu）** 是一套面向个人与小型协作团队的 **Local-First 本地优先智能体与白盒知识库系统**。它仅需极轻量的 **双 Docker 容器（总常驻内存 $\le 900\text{MB}$，零 Redis/Neo4j/Qdrant 等重型中间件）** 与本地 `SQLite WAL + FTS5 + sqlite-vec`，即可打通 QQ 群/私聊静默录制、多模态入库、同源公开/私密物理双轨隔离、白盒 RAG 调试教学、FinOps 四级路由与外部飞书双 Wiki 单向同步。

---

## 核心特性

### V1.0 全量能力（已稳定交付）
* **0-Token 静默采集与断点补拉**：接入 OneBot v11（NapCatQQ），本地正则降噪、防裂图流式落盘（`64KB` 分块 + `SHA-256` 去重 + `50MB` 防爆）、重启断连补拉及飞书/SMTP 掉线备用告警。
* **四层物理隐私隔离**：`core.db` + `kb_public_vec.db` + `kb_private_vec.db` 物理分离；同源文档公开正文与私密批注自动拆分为独立 `PRIVATE_NOTE` 行，配合只读安全视图 `v_public_published_docs` 与出口脱敏哨兵 `group_response_sanitizer`。
* **FinOps 成本可控网关**：四级模型路由（经济/免费层 $\rightarrow$ 高智商按需层 $\rightarrow$ 嵌入层 $\rightarrow$ 视觉层）、自动 Failover、三道日预算熔断保险丝，原生支持本地 **Ollama** 热接入（自动绕过系统代理）。
* **教学型白盒管理台（React 19 + Tailwind v4）**：覆盖仪表盘、待审箱、同源双轨清洗编辑器、RAG 调试实验室、黄金题回测、L0/L1 核心记忆版本回滚、灵感多卡组合创作、自知双模架构顾问、飞书双 Wiki 单向同步与按需 QQ 空间图文说说台账。

### V2.0 全量能力（当前已交付 Phase 10 ~ Phase 16，对应 `v2.0.0-p16-persona-asr-e2e`）
* **独立容器外图形化控制面板（`launcher/`）**：基于原生 `tkinter` 构建（零 Electron 内存开销），支持一键安全启停/重建、并发健康红绿灯、C/D 盘空间监控与 Docker 悬空缓存清理、本地 `.env` 脱敏直写（自动生成 `.env.bak`）、**命名卷 `dafeiyu_db_vol` 四步防呆原子备份还原**与一键复制 NapCat 登录密钥。
* **QQ 账号安全护盾与 0-Token VPN/TUN 强拦截**：启动 NapCat 前先对比检测系统代理与直连出口归属，拦截 TUN 全局代理引发的异地风控；支持「静默养号观察开关」、全账号级每分钟/每小时跨渠道发送总阀、风控掉线停机锁与 QQ 空间 `-3000/-4001` 自动降档。
* **多模态入库、长图本地切图与 GitHub 开源军火库（Phase 11）**：支持六平台转发卡片解包与安全分级解析（严禁登录墙绕过）、Pillow 本地重叠切图、Office 全格式解析（含 PPTX）及 GitHub 仓库清单/`.md` 零遗漏递归摄取（`/arsenal`）。
* **Reranker 精排、实体共现图谱与全站悬浮诊断（Phase 12~13）**：支持 0-Token RRF / 远程 Rerank 精排热切换与零 DDL 实体共现关联；提供双主题工作台（日常驾驶舱 & 流光白盒实验室 + 护眼开关）、`4 合 1` Zero Mock 原生 SVG 白盒实验台与跨页悬浮智能体（正式退役旧局部抽屉 `CopilotDrawer`）。
* **多群物理隔离、群文件三态对账与公众群防线（Phase 14）**：支持孵化群 / 文件管理群 / 百人公众群三类预设与 `agent_kb_mount` 跨群只读挂载（物理拒绝 `PRIVATE_OWNER`）、单群预算硬墙、群文件新增/新版/外部删档标黄确认转 `DEPRECATED`、公众群六道防线（双向敏感词默认静默丢弃 + `/静默` 总闸）与三阶 0-Token 硬风控解冻（`#Mxx`）。
* **每周三层商情洞察、6 维商业盈利库与按需 QQ 空间（Phase 15）**：含本周群内/库内内生复盘 + 合规 RSS/外链混源降级、`50%/30%/20%` 四道反茧房配额锁、`A/B/C` 商业案例分级与 180 天时效衰减、`C 级` 拦截禁入老板汇报、自然语言调权高危权限 `403` 守卫、三套老板汇报模板/JSON 导出与防误发私密源的 QQ 空间多源选材台。
* **主人私聊精细性格、定时主动私聊与双路线 ASR（Phase 16）**：支持 $\le 250\text{ Tokens}$ 独立配额的私聊精细性格（群聊 100% 物理零泄露）、`ProactiveTriggerProtocol` 定时提醒与预约主动开话题（关机 24h 补发提醒 / 超 2h 跳过约聊 / 熔断自动降级 0-Token 模板 / 养号护盾转 Web 提示）及轻量 `ffmpeg` 预处理 + 云端/宿主机本地绕代理双路线语音 ASR。
* **全链路中文异常转译与 `GLOBAL_OWNER` 零 DDL 兼容**：严格守住 26 张业务表零 DDL 变动，注册全局异常中文拦截器，绝不向前端暴露裸英文 `Traceback`。

---

## 六条架构与安全铁律（AST 静态审计护航）

1. **物理连接级隔离**：群聊链路与 `PublicRetriever` 严禁引用 `PrivateVectorStore`。
2. **0-Token 通道隔离**：采集、降噪、指令解析、出口脱敏、`PreflightService`（严守 0-`httpx` AST 门禁）、`vpn_guard.py` 与 `account_shield.py` 严禁导入任何 LLM Client。
3. **同源双轨硬拆分**：公开文档绝不混入私密批注，混选创作自动锁定私密输出。
4. **群出口强脱敏**：严禁向群内泄露系统预算余额、密钥或任何私密记忆片段。
5. **五段管线契约解耦**：解析、清洗、切片、向量化、检索与外部导出均通过 `Protocol` + 注册表装配。
6. **密钥零泄漏**：凭据独占 `deploy/.env`，所有接口、日志、排障包与备份包强制脱敏过滤。

---

## 快速开始

### 1. 获取源码与环境准备
* **推荐环境**：Docker Desktop（Linux 容器 / WSL2）或 Python 3.12（`uv`）+ Node.js 22+
* **克隆仓库并复制配置模板**：
  ```bash
  git clone https://github.com/zeng13837-cloud/qq-deepseek-fish-agent.git
  cd qq-deepseek-fish-agent
  cp deploy/.env.example deploy/.env
  ```
  编辑 `deploy/.env`，填入 `WEB_ADMIN_PASSWORD`、`JWT_SECRET_KEY`（64 位随机十六进制串）、`ONEBOT_WS_TOKEN` 以及至少一个大模型或本地 Ollama 配置。

### 2. 使用 Docker Compose 启动（推荐）
```bash
cd deploy
docker compose up -d --build
```
* Web 管理控制台：`http://127.0.0.1:8000`
* NapCatQQ 扫码与协议面板：`http://127.0.0.1:6099/webui`

> **Windows 桌面一键控制面板**：在准备本地 Python `.venv` 环境后，可直接双击项目根目录下的 `启动大肥鱼控制面板.cmd` 启动独立图形化运维面板（支持一键启动前 VPN 冲突拦截、热备还原与 `.env` 脱敏编辑）。

### 3. 本地开发与全量测试
```bash
# 后端依赖装配与静态检查 / 单元测试
cd backend
python -m venv .venv
# Windows: .venv\Scripts\pip install -e ".[dev]"
# Linux/macOS: .venv/bin/pip install -e ".[dev]"
ruff check app tests alembic ../launcher
pytest -v tests

# 前端开发与构建
cd ../frontend
npm install
npm run build
```

---

## 目录结构

```text
.
├── 启动大肥鱼控制面板.cmd          # Windows 一键启动桌面控制面板入口
├── launcher/                       # 容器外独立轻量运维面板与 0-Token VPN 门禁
├── deploy/                         # Dockerfile, docker-compose.yml, .env.example 与装机脚本
├── docs/                           # 核心 26 张业务表全量 Schema DDL (`schema.sql`)
├── backend/                        # FastAPI 后端（adapters/api/db/gateway/memory/pipeline/services/tests）
├── frontend/                       # React 19 + TypeScript + Tailwind v4 SPA 前端
└── data/                           # 本地挂载数据目录（已被 .gitignore 忽略）
```

---

## 演进路线（V2.0 Roadmap）

* [x] **V1.0 (`v1.0.1-deploy`)**：双容器底座、双轨隔离、白盒控制台、FinOps 网关、飞书双 Wiki、QQ 空间说说
* [x] **V2.0 Phase 10 (`v2.0.0-p10-console-shield`)**：独立控制面板、VPN/TUN 强拦截、命名卷原子还原与账号护盾
* [x] **V2.0 Phase 11 (`v2.0.0-p11-multimodal-arsenal`)**：六平台卡片解包与分级解析、长截图本地分段拼合、GitHub 开源清单 MD 零遗漏引擎
* [x] **V2.0 Phase 12~13 (`v2.0.0-p12-rag-lab-backend` / `v2.0.0-p13-dual-ui`)**：Reranker 精排与实体图谱激活、全站悬浮智能体小窗、双模式艺术化前端与 4 合 1 白盒实验室
* [x] **V2.0 Phase 14~16 (`v2.0.0-p14` ~ `v2.0.0-p16` / `v2.0.0`)**：多群物理隔离与公众群六道防线、每周三层商业情报洞察与按需 QQ 空间、主人私聊精细人格、定时主动私聊与轻量 `ffmpeg` 双路线 ASR

---

## 开源协议、贡献与免责声明

* **贡献指南**：欢迎提交 Issue 或 Pull Request，详情请阅读 [CONTRIBUTING.md](CONTRIBUTING.md)。
* **安全规范**：关于物理双轨隔离、密钥防泄漏及平台风控说明，请参阅 [SECURITY.md](SECURITY.md)。
* **开源协议**：本项目基于 [MIT License](LICENSE) 开源。请仅在合法合规及平台规则允许的范围内使用。
