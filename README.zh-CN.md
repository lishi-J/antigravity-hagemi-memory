<div align="center">

<img src="assets/logo.png" width="96" height="96" alt="Hagemi Memory Logo" />

# 哈基米记忆 (Hagemi Memory)

**为 Google Antigravity 打造的五层持久记忆插件 —— 后台自动识别与总结、中英混合 Hybrid RRF 语义召回、技能全量巡检与零臃肿中英双语 Aux Pane 侧边栏 UI。**

[![Google Antigravity Plugin](https://img.shields.io/badge/Google%20Antigravity-Plugin-4285F4?style=flat-square&logo=google&logoColor=white)](https://antigravity.google/)
![AGY Hooks + MCP + Sidecar UI](https://img.shields.io/badge/AGY-Hooks%20%2B%20MCP%20%2B%20Sidecar%20UI-8B5CF6?style=flat-square)
![Python 3 Zero Dependencies](https://img.shields.io/badge/Python%203-Zero%20Dependencies-0EA5E9?style=flat-square&logo=python&logoColor=white)
![Version 1.0.0](https://img.shields.io/badge/Version-1.0.0-6366F1?style=flat-square)
[![License: MIT](https://img.shields.io/badge/License-MIT-34d399?style=flat-square)](LICENSE)

[English](README.md) · **简体中文**

</div>

## 简介

**哈基米记忆 (Hagemi Memory)** 是一款面向 **Google Antigravity** 的原生零依赖全局记忆插件，完整融合 **生命周期钩子（Hooks）**、**22 个 MCP 工具**、**后台自动记忆识别与总结**、**可选 5 Provider 语义向量与 Hybrid RRF 混合检索**、**中英双语 Aux Pane 侧边栏 UI**、**全局规则（Rules）** 与 **内置技能（Skills）**。

告别动辄膨胀的 Markdown 提示词，也告别切换会话后上下文「失忆」——哈基米记忆将长期知识清晰沉淀为 **五层协作架构**：

1. **第一层 · 精选冻结记忆（`user` / `memory` / `project`）**：严格字符上限（默认 `1,375 / 2,200 / 2,200` 字符，可通过侧边栏 UI 或 `memory_config` 实时调节），在 `SessionStart` 一次性冻结注入，保证 Prompt Cache 高度稳定。
2. **第二层 · 长期溢出保险库（Vault）**：带标签、支持 FTS5 全文与 Hybrid 语义混合检索的 SQLite 技术笔记库，当精选记忆接近上限或需沉淀架构/排障细节时无缝分流。
3. **第三层 · 情景对话历史（中英 FTS5 与可选 Hybrid RRF）**：每轮对话结束由 `Stop` 钩子按字节偏移增量索引，支持中文二元组 + 英文分词、BM25 相关性、可选余弦相似度加权 RRF 融合、时间衰减与工作区加权。
4. **第四层 · 过程性记忆与技能演进**：通过 `PostToolUse` 自动追踪 `SKILL.md` 读取频次，并同时扫描全局用户技能（`~/.gemini/config/skills/`）与已安装插件技能（`~/.gemini/config/plugins/*/skills/`）。
5. **第五层 · 安全护栏、版本回滚与后台自动整理**：内置密钥/提示词注入/不可见字符扫描器、SQLite 全量修订历史与一键回滚、非阻塞后台自动提取（`heuristic` / `llm_api` / `agy_cli`）与一键采纳/忽略候选队列。

> **设计灵感与 Hermes Agent 兼容性说明**：哈基米记忆的五层记忆理念深受 [Nous Research 的 Hermes Agent](https://github.com/NousResearch/hermes-agent) 启发，并通过 `memory_import` / `memory_export` 保持与 `$HERMES_HOME/memories`、`~/.hermes/memories`、Windows `%LOCALAPPDATA%/hermes/memories` 及项目 `.hermes.md` **100% 双向迁移兼容**。在此基础上，哈基米记忆针对 Google Antigravity 做了深度原生扩展：引入工作区严格隔离的 `PROJECT.md`、中英混合 Hybrid RRF 语义召回、非阻塞后台自动识别与总结、免重启实时容量上限调节、覆盖插件技能的巡检机制，以及零臃肿中英双语 Aux Pane 侧边栏 UI。

## 核心功能

- **五层结构化持久记忆**：严格区隔个人画像与红线（`USER.md`）、跨项目通用经验（`MEMORY.md`）、单仓库架构约定（`PROJECT.md`）、详尽技术文档（溢出保险库 Vault）与全量历史对话索引（SQLite FTS5 + 向量）。
- **超长对话不丢人设（`<user_rules>` 最高优先级置顶，`pin_user_to_rules`）**：默认自动将 `USER.md` 同步为本地自动 gitignore 的 `always_on` 规则文件（`rules/USER_PROFILE.local.md`，受 `.gitignore` 中 `rules/*.local.md` 严格保护，绝不提交泄露），让用户画像与人设指令在超长对话上下文压缩后依然保持最高系统规则优先级；同时 `SessionStart` 快照会自动去重避免重复消耗 Token，并可随时通过侧边栏或 `memory_config` 一键开关。
- **后台自动识别与总结**：`Stop` 钩子完成增量索引后以独立子进程后台触发（`<15ms` 非阻塞返回，内置冷却时间与锁文件防重入），支持零 API Key 的中英双语规则提取（`heuristic`）、副模型结构化总结（`llm_api`：`gemini` / `openai` / `ollama`）与 `agy_cli`，既可先进入安全待采纳队列一键审核，也可开启 `auto_apply` 静默落库。
- **轻量中英双语 Aux Pane 侧边栏 UI**：原生 Antigravity 侧边栏（`sidecars/panel/`，零 `node_modules`、零外部 CDN），默认简体中文并支持顶栏一键切换 `中 / EN`、`A-` / `A+` 四档字号调节（`13px`–`17px`）、实时容量预设、条目就地增删改、自动总结配置与候选一键采纳/忽略、Hybrid 检索、技能体检及版本一键回滚。
- **实时动态调整记忆容量上限**：随时通过侧边栏 UI 或 `memory_config` 修改 `user_char_limit`、`memory_char_limit`、`project_char_limit` 与 `nudge_interval_turns`，运行中的 MCP 服务与钩子实时重载 `config.json`，无需重启 Antigravity 立即生效。
- **可选 5 Provider 语义向量与 Hybrid RRF**：将紧凑的 IEEE-754 `float32` 向量 BLOB 存入现有 `state.db`，加权融合中英 FTS5 与余弦相似度，支持 `off` / `ollama` / `gemini` / `openai` / `local_hash`，离线或关闭时静默回退至 FTS5。
- **全量技能巡检（含插件技能）**：通过 `PostToolUse` 自动记录技能读取，`skill_audit` 同时覆盖用户技能目录与插件技能目录（`~/.gemini/config/plugins/*/skills/`），精准分级为 `active`、`stale >14天`、`archive_candidate >30天` 与 `never_used`。
- **纯标准库零外部依赖**：100% Python 3 标准库（`sqlite3` WAL + FTS5、`urllib.request`、`http.server`、`array`、`struct`）+ 原生 HTML/CSS/ES6，无需 `pip install`、无 `node_modules`、无需构建。
- **纵深安全防护与 Fail-Open 可靠性**：写入前自动拦截常见 API Key（`sk-...`、`ghp_...`、`AIza...`、`AKIA...`、私钥、Slack Token）、提示词注入与零宽/双向控制字符；配置输出对密钥自动脱敏；跨平台强制 UTF-8，`Stop` 钩子始终返回 `{"decision": "allow"}`。

## 架构对比（哈基米记忆 vs Hermes Agent）

| 核心维度 | Hermes Agent 原生机制 | 哈基米记忆 v1.0（Antigravity 插件） |
| :--- | :--- | :--- |
| **精选记忆存储** | `USER.md` (1,375) + `MEMORY.md` (2,200) | `USER.md` + `MEMORY.md` **+ 工作区严格隔离的 `PROJECT.md`，支持 `memory_config` 与侧边栏实时调上限** |
| **Prompt 缓存稳定** | 会话启动时冻结注入快照 | 通过 `SessionStart` 钩子（`injectSteps`）一次性冻结注入 |
| **条目写入规范** | `§` 分隔、唯一子串替换/删除、硬上限拦截 | `§` 分隔、原子写入、`CAPACITY_EXCEEDED` / `AMBIGUOUS_MATCH` / `NOT_FOUND` 显式保护 |
| **长期溢出沉淀** | 依赖人工精简 | **专属 SQLite FTS5 + Hybrid 语义向量保险库（`vault_save` / `vault_search` / `vault_delete`）与自动溢出分流** |
| **历史与语义召回** | SQLite FTS5 会话检索 | **O(delta) 增量 `Stop` 索引 + 原生中文二元组/英文 FTS5 + 可选 5 Provider 加权 RRF 融合** |
| **后台自动整理** | 后台整理循环 | **非阻塞后台 `Stop` 独立子进程（`heuristic` / `llm_api` / `agy_cli`）+ `review_candidates` 安全待采纳队列 / `auto_apply` + `/automation` 技能** |
| **可视化侧边栏** | 命令行 / 平面文件 | **零臃肿中英双语 Aux Pane UI（`sidecars/panel/`，`A-`/`A+` 字号、实时容量调节、候选一键采纳与回滚）** |
| **周期性记忆轻推** | 按轮次触发沉淀提醒 | 严格限定 `invocationNum == 0` 的防抖 `PreInvocation` 轻量提醒 |
| **技能生命周期** | 技能创建与迭代 | **自动 `PostToolUse` 追踪 + `skill_audit` 全量覆盖用户与插件技能（14 天陈旧 / 30 天建议归档）** |
| **安全与回滚恢复** | 注入过滤 / 平面文件 | **密钥/注入/隐藏字符扫描器 + 全量 SQLite `memory_revisions` + 非破坏性一键 `memory_rollback`** |
| **跨工具迁移兼容** | 原生 `~/.hermes/memories/` | **100% 双向 `memory_import`（自动探测 `$HERMES_HOME` / `~/.hermes` / `%LOCALAPPDATA%` / `.hermes.md` + 超限入 Vault）与 `memory_export`** |

## 后台自动记忆识别与总结

哈基米记忆在不拖慢对话响应的前提下，提供真正自动化的后台记忆识别与沉淀闭环：

1. **非阻塞 `Stop` 钩子触发**：每轮对话结束完成增量索引后，只要新增有效轮次达到 `min_new_turns`（默认 `2`），钩子会校验 `cooldown_sec`（默认 `120` 秒）与锁文件（`.auto_review.lock`），以完全分离的后台进程拉起 `scripts/auto_review.py`，主钩子毫秒级返回 `{"decision": "allow"}`。
2. **四种识别模式按需选择**：
   - `heuristic` *（默认，零 API Key）*：内置中英双语信号提取器，精准捕捉显式偏好、禁令与环境/项目事实（如「记住」「以后都」「不要用」「禁止」「偏好」「端口」「remember that」「always use」「never use」「prefer」），自动按边界路由至 `user` / `memory` / `project`。
   - `llm_api`：调用 **Gemini**（`gemini-2.5-flash`）、**OpenAI 兼容接口**（`gpt-4o-mini`）或本地 **Ollama**（`qwen2.5:7b`）执行结构化 JSON 提炼（带当前记忆快照、分流规范与零凭据防线）。
   - `agy_cli`：当系统 `PATH` 可用 `agy` 时，支持无头调用 `agy -p` 执行提取并优雅降级。
   - `off`：关闭后台自动拉起，仍可随时手动执行 `memory-review` 或 `/automation`。
3. **安全待采纳队列 vs 静默直写**：
   - 默认模式（`auto_apply: false`）：识别出的条目先写入 SQLite `review_candidates` 表，在侧边栏「复盘技能」页或通过 `review_queue(action="candidates"|"accept"|"dismiss")` **一键采纳或忽略**。
   - 静默落库（`auto_apply: true`，推荐搭配 `llm_api`）：高置信度条目经安全扫描与去重后直接写入对应记忆层（超限自动溢出至 Vault，且保留完整版本回滚记录）。

## 轻量中英双语 Aux Pane 侧边栏 UI

在 Antigravity 对话中点击 [Hagemi Memory](sidecar://hagemi-memory/panel/)，或在右侧 Aux Pane 打开 **Hagemi Memory** 面板。采用纯原生 HTML/CSS/ES6 实现（**零 `node_modules`**、**零外部 CDN 资源**），严格绑定 `127.0.0.1` 并通过 `ANTIGRAVITY_SIDECAR_UI_TOKEN` 鉴权，实时同步 Antigravity 亮/暗主题与当前工作区切换。

| 标签页 | 核心功能 |
| :--- | :--- |
| **核心记忆（Memory）** | `USER` / `MEMORY` / `PROJECT` 容量进度条、可折叠「调整容量上限」预设（`1375/2200/2200`、`2200/4500/6500`、`4000/8000/12000`）与自定义输入、`§` 条目就地增删改（含实时安全校验），以及可折叠修订历史抽屉与**一键回滚**。 |
| **历史检索（Recall）** | Vault 知识库与历史会话统一检索，支持 `混合检索` / `精准关键词` / `语义向量` 模式切换、完整会话轮次查看、删除 Vault 笔记及快速 **+ 存入知识库**。 |
| **复盘技能（Review）** | 顶部紧凑**「自动识别与总结」**卡片（状态徽章、可折叠模式/模型/`auto_apply` 配置与**「立即自动总结」**按钮）、**「智能提取待采纳」**候选卡片（一键**采纳存入** / **忽略**）、待复盘会话队列，以及全量**技能健康体检**（`活跃` / `陈旧 >14天` / `建议归档 >30天` / `从未触发`）。 |
| **语义向量（Vector）** | 切换向量 Provider（`off` / `ollama` / `gemini` / `openai` / `local_hash`）、配置端点/模型/`api_key_env` 与混合权重滑块，支持 **测试连通性** 与 **重建向量索引**（实时展示 Vault/会话覆盖率）。 |

顶栏内置 **`中 / EN`** 一键语言切换（默认简体中文）与 **`A-` / `A+`** 四档字号调节（`13px` / `14px` / `15.5px` / `17px`）。

## 可选语义向量与 Hybrid RRF 混合检索

语义检索默认关闭（`mode: "off"`），保持开箱零开销；开启后将紧凑的 IEEE-754 `float32` 向量直接存入现有 `state.db` 的 `embeddings` 表（按 `(item_type, item_id, model_key)` 隔离并结合 `content_hash` 自动去重）。`search_mode="hybrid"` 使用加权倒数排名融合（Weighted RRF，`rrf_k=60`，`min_similarity=0.18`）融合中英 FTS5 与余弦相似度，并在向量关闭或服务不可达时**静默优雅回退至 FTS5**。

| 模式 | 默认模型 | 默认端点 / 环境变量 | 适用场景 |
| :--- | :--- | :--- | :--- |
| `off` | — | — | 默认模式；零开销，纯中英 FTS5 检索 |
| `ollama` | `nomic-embed-text` | `http://127.0.0.1:11434`（支持 `/api/embed` 与 `/api/embeddings` 回退） | 本地私有化神经向量模型，无云端费用 |
| `gemini` | `gemini-embedding-001` | `https://generativelanguage.googleapis.com/v1beta` · `GEMINI_API_KEY` | 高质量多语言检索（自动区分 `RETRIEVAL_DOCUMENT` / `RETRIEVAL_QUERY`） |
| `openai` | `text-embedding-3-small` | `https://api.openai.com/v1` · `OPENAI_API_KEY` | OpenAI 或任意兼容 `/embeddings` 协议的服务 |
| `local_hash` | `char-ngram-256` | 纯离线（`dim: 256`，`<1ms`） | 零配置离线中英特征哈希模糊召回与测试 |

## MCP 工具（22 个）与生命周期钩子参考

### MCP 工具清单（`hagemi-memory` 服务 · 共 22 个工具）

| 分层 | 工具名 | 核心参数 | 功能说明 |
| :--- | :--- | :--- | :--- |
| **1 · 精选** | `memory_read` | `target` (`user\|memory\|project\|all`), `workspace_path?` | 读取实时精选记忆条目与字符占用 |
| **1 · 精选** | `memory_add` | `target`, `content`, `workspace_path?`, `reason?`, `conversation_id?` | 安全扫描、去重并按上限追加记忆条目 |
| **1 · 精选** | `memory_replace` | `target`, `old_text`, `new_text`, `workspace_path?`, `reason?` | 基于唯一子串原子替换条目 |
| **1 · 精选** | `memory_remove` | `target`, `old_text`, `workspace_path?`, `reason?` | 基于唯一子串原子删除条目 |
| **1 · 配置** | `memory_config` | `action?` (`get\|set`), `user_char_limit?`, `memory_char_limit?`, `project_char_limit?`, `nudge_interval_turns?`, `skill_stale_days?`, `skill_archive_days?`, `pin_user_to_rules?` | 查看或实时调整各层字符上限、轻推/技能阈值与 `<user_rules>` 置顶开关（免重启生效） |
| **2 · 保险库** | `vault_save` | `title`, `content`, `tags?`, `workspace_path?`, `confidence?` | 保存详细架构/排障笔记（含安全扫描与可选自动向量化） |
| **2 · 保险库** | `vault_search` | `query`, `tags?`, `workspace_path?`, `limit?`, `search_mode?` (`hybrid\|fts\|semantic`) | 中英 FTS5 / Hybrid RRF / 语义检索 Vault 长期笔记 |
| **2 · 保险库** | `vault_delete` | `note_id` | 按 ID 删除过期 Vault 笔记并同步清理其向量 |
| **3 · 会话** | `session_search` | `query`, `workspace_path?`, `limit?`, `days?`, `search_mode?` (`hybrid\|fts\|semantic`) | 检索历史对话（FTS5 / Hybrid RRF + 时间衰减 + 工作区加权） |
| **3 · 会话** | `session_get` | `conversation_id`, `max_turns?` | 读取指定历史会话的结构化对话轮次 |
| **4 · 技能** | `skill_audit` | `workspace_path?`, `stale_days?`, `archive_days?` | 巡检用户与插件技能健康度（`active` / `stale` / `archive_candidate` / `never_used`） |
| **4 · 技能** | `skill_record_use` | `skill_name`, `skill_path?` | 手动记录一次技能调用 |
| **5 · 安全** | `memory_history` | `target?`, `workspace_path?`, `limit?` | 查询 `memory_revisions` 修订历史 |
| **5 · 安全** | `memory_rollback` | `revision_id`, `conversation_id?` | 非破坏性一键恢复至历史版本并记录回滚修订 |
| **5 · 安全** | `memory_status` | `workspace_path?` | 渲染带容量进度条、自动总结与向量统计的 Markdown 仪表盘 |
| **5 · 安全** | `memory_import` | `source_dir?`, `workspace_path?` | 导入 Hermes 记忆（自动探测 `$HERMES_HOME` / `~/.hermes` / `%LOCALAPPDATA%` / `.hermes.md`，超限入 Vault） |
| **5 · 安全** | `memory_export` | `dest_dir`, `workspace_path?` | 导出为便携的 Hermes Markdown 文件 |
| **5 · 整理** | `review_queue` | `action` (`list\|mark\|candidates\|accept\|dismiss`), `status?`, `conversation_id?`, `candidate_id?`, `summary?`, `limit?` | 管理待整理会话队列，并查看、采纳或忽略自动提取候选 |
| **自动总结** | `auto_review_config` | `action` (`get\|set`), `enabled?`, `mode?`, `provider?`, `model?`, `base_url?`, `api_key_env?`, `api_key?`, `auto_apply?`, `min_new_turns?`, `cooldown_sec?` | 读取或更新后台自动识别与总结配置（密钥自动脱敏） |
| **自动总结** | `auto_review_run` | `conversation_id?`, `workspace_path?`, `dry_run?`, `force?` | 立即对指定会话或待处理队列执行自动识别与总结 |
| **向量层** | `semantic_config` | `action` (`get\|set\|test`), `mode?`, `model?`, `base_url?`, `api_key_env?`, `fts_weight?`, `semantic_weight?`, ... | 读取/更新脱敏后的语义向量配置或测试 Provider 连通性 |
| **向量层** | `semantic_reindex` | `scope?` (`all\|vault\|sessions`), `limit?`, `force?` | 为 Vault 笔记与历史会话轮次增量补建或重建语义向量 |

**MCP 资源（Resources）**：`memory://user`、`memory://global`、`memory://status`。

### 生命周期钩子（`hooks.json`）

| 钩子事件 | 匹配器 | 超时 | 执行行为 |
| :--- | :--- | :---: | :--- |
| `SessionStart` | — | 10s | 渲染并注入 `[Hagemi Memory — Frozen Session Snapshot]` 冻结记忆快照（含容量占比与待整理计数） |
| `PreInvocation` | — | 5s | 严格限定 `invocationNum == 0`；每隔 `nudge_interval_turns` 轮注入一次轻量沉淀提醒 |
| `PostToolUse` | `read_file` | 5s | 监测读取用户或插件目录的 `skills/<name>/SKILL.md` 时自动在 SQLite 记录技能使用次数与时间 |
| `Stop` | — | 15s | 增量索引新增对话轮次至 FTS5、入队复盘，并按阈值异步拉起后台自动总结（非阻塞）；始终返回 `{"decision": "allow"}` |

## 安装与快速上手

**前置要求**：系统 `PATH` 中已安装 Python 3.10+（`python` 命令可用，无需任何第三方 pip 或 npm 包）。

### macOS / Linux

```bash
git clone https://github.com/lishi-J/antigravity-hagemi-memory.git ~/.gemini/config/plugins/hagemi-memory
```

### Windows（PowerShell 一键安装）

```powershell
git clone https://github.com/lishi-J/antigravity-hagemi-memory.git "$env:USERPROFILE\.gemini\config\plugins\hagemi-memory"
```

克隆完成后，Antigravity 会在下一轮会话自动加载 `plugin.json`、`hooks.json`、`mcp_config.json`、`sidecars/panel/`、`rules/AGENTS.md` 以及内置技能（如需立即在桌面端 **Plugins -> Installed** 与 Aux Pane 查看 **Hagemi Memory**，重启一次 Antigravity 即可）。

### 快速体验

- **默认哈基米初始记忆**：全新安装首次启动时会自动从 [`templates/USER.default.md`](templates/USER.default.md) 一次性初始化干净通用的「哈基米」默认伙伴人设至 `USER.md`（零个人隐私数据，绝不覆盖已有 `USER.md`）。随时可在侧边栏或通过 MCP（`memory_replace` / `memory_remove`）自由修改或删除，删除后不会重复写入；如需关闭自动初始化，可设置环境变量 `HAGEMI_MEMORY_NO_SEED=1`。
- **无感自动运行**：正常对话即可 —— 启动自动注入冻结快照，每轮结束静默增量索引并按需触发后台识别，读取技能自动记次。
- **可视化侧边栏**：打开 [Hagemi Memory](sidecar://hagemi-memory/panel/) 可就地编辑精选条目、一键采纳/忽略自动识别候选、执行 Hybrid 检索、调节容量上限或回滚修订。
- **内置技能**：
  - `memory-review`：审核自动提取候选、触发 `auto_review_run`、梳理待整理会话、将超 85% 的精选记忆分流至 Vault、巡检技能并补建向量。
  - `memory-curator`：巡检用户与插件陈旧技能、迁移 `$HERMES_HOME` / `.hermes.md` 记忆，或查看修订历史并回滚。
- **独立命令行工具（`scripts/review_runner.py`）**：
  ```powershell
  python -X utf8 "$env:USERPROFILE\.gemini\config\plugins\hagemi-memory\scripts\review_runner.py" status
  python -X utf8 "$env:USERPROFILE\.gemini\config\plugins\hagemi-memory\scripts\review_runner.py" digest --limit 10
  python -X utf8 "$env:USERPROFILE\.gemini\config\plugins\hagemi-memory\scripts\review_runner.py" auto-review
  python -X utf8 "$env:USERPROFILE\.gemini\config\plugins\hagemi-memory\scripts\review_runner.py" reindex --scope all
  ```

### 使用 `/automation` 配置定时后台深度整理

将内置的 `memory-review` 技能配合 Antigravity 的 `/automation` 定时任务（例如每晚 `21:00`），即可实现无人值守的每日深度记忆整理：

```text
请加载并执行 `hagemi-memory` 插件的 `memory-review` 技能。
先检查待采纳候选（`review_queue(action="candidates")`），采纳准确且无凭据泄露的条目、忽略噪音；再通过 `review_queue(action="list", status="pending")` 与 `session_get()`（或执行 `auto_review_run()`）梳理待整理会话，提取用户偏好（`user`）、跨项目经验（`memory`）、工作区约定（`project`）及详尽技术笔记（`vault_save`）。若任一精选记忆使用率超过 85%，请去重压缩或分流至 Vault；运行 `skill_audit()` 给出技能维护建议，将已处理的会话标记为 `reviewed`；若语义向量模式已启用（非 `off`），再调用 `semantic_reindex(scope="all")` 补建向量，最后输出简明整理报告。
```

## 配置说明

### 环境变量与数据目录优先级

持久化文件（`USER.md`、`MEMORY.md`、`projects/<workspace_id>/MEMORY.md`）与 `state.db` 按以下优先级定位目录：

1. `HAGEMI_MEMORY_DATA_DIR`（最高优先级，适合隔离测试或自定义同步目录）
2. `HERMES_MEMORY_DATA_DIR`（向后兼容旧环境变量）
3. `PLUGIN_DATA`（由 Antigravity 插件宿主运行时自动传入）
4. 默认路径：`~/.gemini/memory/hagemi-memory`（Windows：`%USERPROFILE%\.gemini\memory\hagemi-memory`）

可选初始化、迁移与模型环境变量：`HAGEMI_MEMORY_NO_SEED=1`（禁用全新安装一次性默认初始记忆写入）、`HERMES_HOME`（`memory_import` 自动探测）、`GEMINI_API_KEY`、`OPENAI_API_KEY`。

### `<data_dir>/config.json`（免重启实时生效）

可通过侧边栏 UI、`memory_config`、`auto_review_config`、`semantic_config` 或直接编辑 `<data_dir>/config.json` 修改配置（强烈推荐使用 `api_key_env` 引用环境变量，所有接口返回均会自动脱敏）：

```json
{
  "user_char_limit": 1375,
  "memory_char_limit": 2200,
  "project_char_limit": 2200,
  "nudge_interval_turns": 8,
  "skill_stale_days": 14,
  "skill_archive_days": 30,
  "entry_delimiter": "\n§\n",
  "pin_user_to_rules": true,
  "semantic": {
    "mode": "off",
    "model": "",
    "base_url": "",
    "api_key_env": "",
    "dim": 256,
    "timeout_sec": 8.0,
    "rrf_k": 60,
    "fts_weight": 0.5,
    "semantic_weight": 0.5,
    "min_similarity": 0.18,
    "embed_on_save": true
  },
  "auto_review": {
    "enabled": true,
    "mode": "heuristic",
    "provider": "gemini",
    "model": "",
    "base_url": "",
    "api_key_env": "",
    "auto_apply": false,
    "min_new_turns": 2,
    "cooldown_sec": 120,
    "timeout_sec": 25.0,
    "max_messages": 24
  }
}
```

**示例 — 开启 Gemini 副模型静默后台总结 + 本地 Ollama 语义向量：**

```json
{
  "semantic": {
    "mode": "ollama",
    "model": "nomic-embed-text",
    "base_url": "http://127.0.0.1:11434"
  },
  "auto_review": {
    "enabled": true,
    "mode": "llm_api",
    "provider": "gemini",
    "model": "gemini-2.5-flash",
    "api_key_env": "GEMINI_API_KEY",
    "auto_apply": true,
    "min_new_turns": 2,
    "cooldown_sec": 120
  }
}
```

## 项目结构

```text
hagemi-memory/
├── plugin.json                     # Antigravity 插件清单（v1.0.0）
├── mcp_config.json                 # MCP 服务配置（hagemi-memory）
├── hooks.json                      # 生命周期钩子配置（SessionStart / PreInvocation / PostToolUse / Stop）
├── .gitignore                      # 忽略本地数据库、缓存、个人记忆文件与密钥
├── sidecars/
│   └── panel/
│       ├── sidecar.json            # Aux Pane 侧边栏 UI 清单
│       ├── server.py               # 零依赖本地 HTTP JSON API（含 /api/limits、/api/auto-review/* 等）
│       └── index.html              # 中英双语四标签侧边栏面板（零 node_modules、零 CDN）
├── rules/
│   └── AGENTS.md                   # 全局五层记忆、分流规则、自动总结与混合召回规则
├── templates/
│   └── USER.default.md             # 全新安装一次性写入的通用哈基米默认初始记忆（零个人隐私数据）
├── skills/
│   ├── memory-review/
│   │   └── SKILL.md                # 候选审核、自动总结与 /automation 整理技能
│   └── memory-curator/
│       └── SKILL.md                # 用户与插件技能巡检、Hermes 迁移与版本回滚技能
├── scripts/
│   ├── __init__.py                 # Python 包标记
│   ├── config.py                   # 数据目录解析、MemoryConfig / SemanticConfig / AutoReviewConfig
│   ├── security.py                 # 提示词注入、隐藏字符与密钥安全扫描器
│   ├── cjk.py                      # 中文 Bigram/Unigram + 英文 FTS5 分词与安全查询构造
│   ├── semantic.py                 # 零依赖向量 Provider（ollama / gemini / openai / local_hash）与 RRF 融合
│   ├── db.py                       # SQLite WAL + FTS5 + float32 向量 + review_candidates + 插件技能发现
│   ├── store.py                    # 实时重载 § 分隔存储、冻结快照渲染与 HERMES_HOME 自动导入
│   ├── auto_review.py              # 非阻塞后台自动识别与总结引擎（heuristic / llm_api / agy_cli）
│   ├── mcp_server.py               # 零依赖 stdio JSON-RPC 2.0 MCP 服务（22 工具 + 3 资源）
│   ├── hook_handler.py             # Fail-Open 生命周期钩子统一入口
│   └── review_runner.py            # 独立 CLI（status / digest / auto-review / import / export / index / reindex）
├── tests/
│   └── test_hagemi_memory.py       # 隔离单元测试、自动总结、钩子、MCP Stdio 与侧边栏端到端测试套件
├── assets/
│   ├── logo.png                    # 512x512 透明底高清插件图标
│   └── logo.svg                    # 深浅主题自适应矢量回退图标
├── LICENSE                         # MIT 开源协议
├── README.md                       # 英文说明文档
└── README.zh-CN.md                 # 简体中文说明文档
```

## 卸载方式

在 Antigravity 的 **Plugins -> Installed** 页面禁用或卸载，或直接删除插件目录：

```powershell
# Windows（PowerShell）
Remove-Item -Recurse -Force "$env:USERPROFILE\.gemini\config\plugins\hagemi-memory"
```

```bash
# macOS / Linux
rm -rf ~/.gemini/config/plugins/hagemi-memory
```

> 卸载插件默认不会删除 `~/.gemini/memory/hagemi-memory`（或 `plugin_data/hagemi-memory`）中的个人记忆与索引数据库；仅在确认不再需要历史记忆时手动清理该目录即可。

## 开源协议

本项目基于 [MIT](LICENSE) 协议开源 © 2026 lishi-J。
