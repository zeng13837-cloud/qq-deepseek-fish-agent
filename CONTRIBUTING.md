# 贡献指南（Contributing to Dafeiyu）

感谢关注与参与 **大肥鱼智能体系统（Dafeiyu Agent System）** 的开源共建！在提交 Issue 或 Pull Request 前，请花 1 分钟了解以下工程约定。

---

## 1. 开发环境准备

* **后端**：Python 3.12+
  ```bash
  cd backend
  python -m venv .venv
  # Windows: .venv\Scripts\pip install -e ".[dev]"
  # Linux/macOS: .venv/bin/pip install -e ".[dev]"
  ```
* **前端**：Node.js 22+
  ```bash
  cd frontend
  npm ci
  ```

---

## 2. 提交前必检清单（与 CI 保持一致）

所有 PR 必须同时通过以下检查：

1. **后端代码规范（Ruff）**：
   ```bash
   cd backend
   ruff check app tests alembic ../launcher
   ```
2. **后端全量测试与 AST 铁律审计（Pytest）**：
   ```bash
   cd backend
   pytest -v tests
   ```
3. **前端类型检查与打包（TypeScript + Vite）**：
   ```bash
   cd frontend
   npm run build
   ```

---

## 3. 核心架构红线（不可突破）

1. **物理双库隔离**：群聊链路与 `PublicRetriever` 严禁引用 `PrivateVectorStore`。
2. **0-Token 模块隔离**：`onebot_v11.py`、`command_parser.py`、`ops_parser.py`、`sanitizer.py`、`noise_filter.py`、`preflight.py`、`account_shield.py`、`vpn_guard.py` 严禁导入 LLM Client；`preflight.py` 额外禁止直接导入 `httpx` / `requests`。
3. **26 张表零 DDL 约束**：除明确规划的新里程碑迁移外，禁止随意破坏 `docs/schema.sql` 既有表结构与 `doc_kind` 枚举。
4. **严禁提交任何敏感信息**：请勿在测试、文档或代码中包含真实 QQ 号、真实密钥、真实 Webhook 或个人本地绝对路径。

---

## 4. Commit 规范建议

建议遵循 [Conventional Commits](https://www.conventionalcommits.org/)：
* `feat(scope): ...` 新功能
* `fix(scope): ...` Bug 修复
* `docs(scope): ...` 文档更新
* `test(scope): ...` 测试补充
* `chore(scope): ...` 构建或工程配置调整
