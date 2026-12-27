# hua-seed（花种）· 本地 AI 伙伴空心骨架

**中文** | [English](README_EN.md)

`hua-seed` 是一个**只保留空壳与工程护栏**的本地 AI 伙伴种子：
有记忆、会思考、会主动开口、会轻量冲浪，但默认克制、可审计、可替换。
它不是一个聊天壳，也不是一只没有边界的自动代理——先有规矩，再长出性格。

## 核心卖点：4 道工程护栏

1. **结构化回执 + 事实核查防吹牛**：`core/tool_result.py` 统一产出 `ToolResult` 回执；
   `core/factcheck.py` 消费结构化 `status` / `effect` / `target_id` / `facts`，在出口完成 9 道核对
   （凭据、日期、看板、写盘、开工、提醒、链接、外发冲突、阅读章节），并提供今日网页相对时间口误检测
   `_bad_today_web_time_claims`；`core/schedule_time.py` 为纯函数时间解析器（显式传 `now`，零 I/O）。
2. **只降不升的权限闸 + 显式出口防 SSRF**：`core/restrict.py` 严格校验配置结构、`deny` 优先于 `normal`、
   四档模式（`normal` / `read_only` / `restricted` / `paused`）坏配置默认收紧，`apply_edit` 严格锁定提案路径；
   `core/netguard.py` 支持显式 `egress_mode`（`direct` 请求级数字 IP 连接器 / `proxy` 强制可信代理），
   拦截 IPv4-mapped 回环、CGNAT、字面量 fake-IP 与非法端口，重定向跨源自动剥离敏感头。
3. **记忆分域 + 周度再巩固 + 防旧账幻觉**：`core/memdomain.py` 自动分域并支持 `query_relation_texts`
   带日期前缀与过滤过期相对时间承诺；`companion/memory.py` 支持偏好冲突记录与玩笑/假设降权；
   `companion/memory_reconsolidate.py`（`app.py reconsolidate`）提供只读预演、零召回冷碎片归档/恢复、
   链式合并展平与 `span:` 时间跨度；`companion/statuscheck.py` 用通用 2-gram + 只读 SQLite 兜底拦住旧账催促。
4. **原子写 + Backup API 沙箱 + 静默体检**：`core/state_io.py` 真实校验 SQLite `WAL`/`busy_timeout`
   PRAGMA 生效状态；`core/memdb.py` 用 Backup API 一致复制结构并逐表验空后再原子发布沙箱库；
   `companion/surf.py` 支持瞬时 TLS/连接 1 次重试与并发锁配额预占；`companion/proactive.py`
   发送前重核 `statuscheck` 并持锁更新状态；`companion/health.py` 一键体检全核心模块。

## 5 分钟启动

要求：Python 3.9+。核心运行只用标准库；`PyYAML` 是可选增强。

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env                 # 填入 OpenAI-compatible 服务密钥（chat/think/surf 需要）
cp config.example.yaml config.yaml   # 按需修改称呼、路径、预算
cp persona.example.yaml persona.yaml # 按需写你想要的伙伴人格
cp restrict.example.json data/restrict.json

# 本地命令无需模型密钥：
python3 app.py health
python3 app.py remember "用户喜欢简洁直接的表达" --kind preference
python3 app.py search "简洁"
python3 app.py remind --at "20:00" --text "休息一下"
python3 app.py remind --list
python3 app.py find_surf --keyword "agent"

# 需要 LLM_API_KEY / 兼容接口的模型：
python3 app.py chat "你好，先介绍一下你自己"
python3 app.py think
python3 app.py surf
```

没有 `.env` 时，`remember`、`search`、`health`、`remind`、`find_surf`、`proactive`
仍可完整运行；`chat` / `think` / `surf` 会明确提示缺模型配置。
所有真实配置、密钥、数据库、笔记与队列都在 `data/` 或 `.env`，已被 `.gitignore` 忽略。

## 它现在会什么

- `companion/memory.py`：SQLite WAL 记忆库，自动分域，关键词 + 2-gram 检索；
- `companion/thinker.py`：读最近对话与当天冲浪笔记，生成 0–2 条值得主动说的念头；
- `companion/proactive.py`：安静时段、每日上限、冷却间隔；系统域念头过滤并留痕；
- `companion/surf.py`：轻量 HTTP（`core.netguard.fetch`）抓 GitHub Trending，每次选 1 个仓库，
  README 多路径回退清洗（约 3000–4000 字）+ 外部资料防注入包装；`find_surf` 只读检索；
  GitHub 每天最多 1 次，笔记带真实 URL，**不写入 inbox**；
- `companion/guardian.py`：SQLite 任务调度（`remind` / `think` / `surf`），失败记
  `failed` / `last_fail`，不会静默标完成；通知统一走 `core/adapters/notifier.py`；
- `companion/health.py`：通用体检，不绑任何特定宿主或通讯插件。

**刻意没做**：没有 shell 自动执行、没有浏览器自动化、没有内置任何即时通讯私有协议、
没有默认联网或自动写入真实记忆的后台进程。你需要时自己接适配器。

## 命令一览

| 命令 | 用途 | 是否需要模型密钥 |
|---|---|---|
| `app.py chat "..."` | 记忆检索 + 受权限保护的冲浪检索 + 事实核查后的对话 | 是 |
| `app.py remember "..." [--kind --importance]` | 写入记忆（自动分域） | 否 |
| `app.py search "..."` | 检索关系记忆 | 否 |
| `app.py find_surf [--date --keyword]` | 只读查冲浪笔记/链接 | 否 |
| `app.py think` | 生成自主念头 | 是 |
| `app.py proactive` | 按门槛投递一条念头到 notifier | 否 |
| `app.py surf` | GitHub Trending 轻量冲浪（每日一次） | 是 |
| `app.py remind --at ... --text ...` / `--list` / `--cancel ID` | 本地提醒任务 | 否 |
| `app.py reconsolidate [--apply] [--days 30] [--restore ID]` | 周度记忆再巩固（默认只读预演，零 Token） | 否 |
| `app.py health [--json]` | 通用健康检查 | 否 |

## 目录

```text
app.py                 极简入口
core/                  配置、模型出口、ToolResult 契约、纯函数时间解析、状态原子写、Backup API 沙箱、显式出口防 SSRF、严格权限闸、9 道事实核查、分域
core/adapters/         通知适配器（默认 CLI + data/outbox.jsonl，可配 webhook）
companion/             记忆、周度再巩固、通用旧账核对、思考、主动发言、冲浪、调度、体检与轻量看板等
extras/                可选向量检索扩展（需要额外依赖）
scripts/privacy_scan.py 发布前密钥/隐私扫描硬门禁
tests/                 全隔离沙箱单测
data/                  运行时私有数据（不入库，仅保留 .gitkeep）
```

`data/` 是私有区：记忆、对话、冲浪笔记、提醒队列、outbox 都在这里。发布或分享前请运行：

```bash
python3 scripts/privacy_scan.py
```

本地可创建被 `.gitignore` 忽略的 `.privacy_blocklist`（每行一个私有专名或业务词），
扫描器会一并检查；**不要把私有词表提交进仓库**。

## 协议

本项目采用 **MIT + NO CLAUDE License（`MITNC-1.0` / `LicenseRef-MITNC-1.0`）**，
版权署名：`2026 Chaixiansheng`。

这是一份 **Source-available** 许可：源代码可查看、学习与非 Claude 场景下复用，
但包含 NO CLAUDE 限制，**不是 OSI 意义上的无限制开源许可**。完整条款以根目录
[`LICENSE`](LICENSE) 为准；使用、分发或二次开发前请先阅读它。

---

*它是一颗种子，不是成品。先让它守规矩，再让它慢慢长成你的伙伴。*
