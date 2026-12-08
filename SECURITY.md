# 安全规范与风控免责声明（Security Policy）

## 1. 密钥与隐私隔离底线
本项目在架构层内置了以下强制安全门禁，贡献或二次开发时请务必共同维护：

1. **物理双库硬隔离**：公开群知识库（`kb_public_vec.db`）与主人私密知识库（`kb_private_vec.db`）物理分库存储，群聊链路与 `PublicRetriever` 在代码及 AST 静态审计层面严禁引用私密库。
2. **凭据零入库与零明文传输**：
   - 所有 API Key、Web 密码、JWT 密钥、OneBot Token、飞书密钥均独占存放在本地 `deploy/.env` 中（已被 `.gitignore` 严格排除）。
   - 控制面板的本地配置表单仅通过宿主机本地文件 I/O 读写 `deploy/.env`（写入前自动生成 `.env.bak` 备份），绝不经 Web API 传输明文密钥。
3. **0-Token 模块隔离**：`onebot_v11.py`、`command_parser.py`、`ops_parser.py`、`sanitizer.py`、`noise_filter.py`、`preflight.py`、`account_shield.py`、`vpn_guard.py` 等模块在 AST 层面严禁导入任何 LLM Client。
4. **群出口隐私脱敏**：所有群聊主动回复前强制经过 `group_response_sanitizer` 拦截系统预算、API Key 与私密记忆片段。

## 2. 第三方账号与风控声明
* 本项目仅作为本地知识库治理、白盒 RAG 学习与辅助运维工具框架，**不内置任何绕过平台验证码、滑块或反爬封锁的功能**。
* 使用 QQ / OneBot v11 或 QQ 空间能力时，请严格遵守所在平台用户协议，建议配合控制面板自带的 **启动前 VPN/TUN 强拦截门禁**、**静默养号观察模式** 与 **全账号级频率总阀** 控制交互频率。

## 3. 安全漏洞反馈
如果您在代码中发现潜在的隐私越权、路径穿越、SSRF 或密钥泄漏隐患，请**勿直接在公开 Issue 中贴出可复现的真实密钥或敏感数据**，建议通过 GitHub Private Security Advisory 提交报告。
