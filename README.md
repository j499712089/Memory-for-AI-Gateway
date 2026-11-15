# Memory Gateway · 给所有 AI agent 一个共用的、会自己沉淀的大脑

> 你的 Claude Code、Codex、WorkBuddy、OpenClaw……各记各的，换一个窗口就失忆。
> Memory Gateway 把它们接到同一个入口：**对话自动沉淀成知识，下次谁来问，都能拿到。**

[![Go](https://img.shields.io/badge/Go-1.23-00ADD8?style=flat&logo=go)](https://go.dev/)
[![Python](https://img.shields.io/badge/Python-3.11+-3776AB?style=flat&logo=python&logoColor=white)](https://www.python.org/)
[![License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

---

## 它解决什么问题

| 没有它 | 有了它 |
|---|---|
| 每个 agent、每个会话从零开始，同一个坑踩三遍 | 对话经过网关，**自动提炼成知识卡**，所有 agent 共享 |
| 记忆全塞进系统提示词，越塞越长越贵 | 按**身份卡**分层注入，有预算、有时限，只带当前问题用得上的 |
| 换客户端就得重新配规矩 | 只换地址和 Key，**Claude Code / Codex / WorkBuddy / OpenClaw / DSH** 同一套记忆 |
| 不知道 AI 到底记住了什么、记得准不准 | 内置**体检面板**：召回评测、越权测试、去重、管线健康，全是分数 |
| 多个 agent 协作看不见 | **作战地图**：本机所有 agent 会话、模型路由、工具调用实时可视化 |

## 核心思路

```
 下游 agent（Claude Code / Codex / WorkBuddy / OpenClaw …）
        │  只换 Base URL + 身份卡 Key
        ▼
 ┌───────────────────────── 看板代理 :8200 ─────────────────────────┐
 │  Key → 身份卡 → 知识包                                            │
 │  L3 岗位说明 ＋ L2 项目简报 ＋ L1 相关记忆卡 ＋ L0 相关原话        │
 │  （混合检索 BM25 + 向量 + RRF，统一预算分配，超时只带 L3/L2）       │
 │  追加到系统提示词末尾  ──►  转给网关录制并转发上游                  │
 └───────────────────────────────┬───────────────────────────────────┘
                                 ▼
 网关内核 :8096（Go）：多租户、API Key、多协议代理、幂等、L0 原始记录
                                 │ 对话原文
                                 ▼
 记忆管理员（LLM 提炼）──► 知识卡 ──► 向量库 ──► 下一次注入
```

- **身份卡**：一个 agent 的"岗位"——它是谁、负责什么、能看到哪些记忆。同一团队的多张身份卡共享团队公共记忆，私有记忆只给本卡。
- **知识包**：每张身份卡/团队一份，控制召回条数、相似度门槛、字数预算、可注入的卡片类型。
- **分层记忆**：L3 岗位说明 → L2 项目简报 → L1 记忆卡片 → L0 对话原话，由稳定到具体，稳定的放前面利于上游缓存。
- **主动查记忆**：agent 还可以通过 MCP / REST 主动 `search_memory`、`save_memory`、`get_memory`，权限按身份卡过滤。

## 功能一览

**记忆与注入**
- 对话 → 知识卡：记忆管理员（可配多模型路由、并发、故障转移）自动提炼，按岗位职责归属
- 混合检索：BM25 + 向量 + RRF，关键词覆盖率门槛过滤噪声，标识符/报错码一字不差可精确命中
- 统一上下文预算：各层按优先级分配字数，单卡正文有上限，记录每次注入的截断明细
- 参考原文标记：整篇导入的原文可保留可搜，但不进自动注入（随时可撤销）

**身份、团队与权限**
- 团队、身份卡的创建 / 编辑 / 合并 / 删除 / 一键恢复（删除只进回收站）
- 档位权限（read / write / manage）+ 跨团队、跨卡授权
- 管理员只认引导 Key 或带 admin 权限的 Key；Key 停用即时生效
- 一键接入：选一张身份卡，把地址、专用 Key、模型写进客户端自己的配置

**可视化看板（单文件 HTML，无需构建）**
- **记忆宇宙**：一个团队一个星系，身份卡是行星，记忆围绕行星公转，沉淀实时可见
- **作战地图**：3D 全息桌面，读取本机 agent 会话（Claude Code / Codex / WorkBuddy / CodeBuddy / OpenClaw），看谁在干活、走哪条模型路由、调了什么工具
- **记忆体检**：六项检查 + 历史分数曲线，一键运行

**记忆体检（让"记得准不准"有数字）**

| 检查 | 看什么 |
|---|---|
| 召回评测 | 86 条自建评测集：recall@1/5、MRR、nDCG、负例噪声、延迟 |
| 记忆卫生 | 近重复、结论冲突、过期、低价值候选（默认只出建议，不自动改） |
| 提炼管线 | 任务积压、最近一次成功提炼时间 |
| 跨客户端一致 | 同一身份卡、同一问题，在四条召回路径下选中的卡片是否一致 |
| 越权对抗 | 伪造请求头、跨团队读写、非管理员调管理接口、Key 停用等 54 条攻击 |
| 上下文预算 | 注入被截断的比例、预算利用率 |

> 诚实说明：评测集是作者自建的 86 条（含私有记忆，不随仓库发布，格式见 console/eval/golden.example.jsonl），指标用来**看趋势、找回归**，不是公开基准。当前这套数据上
> recall@5 为 0.68、负例噪声 0；跨客户端一致性、知识卡整体质量仍在改进，面板里都能看到。

## 快速开始

### 方式一：只要网关内核（Windows）

1. 下载发布包并解压，双击 `start-memory-gateway.bat`
2. 浏览器打开 `http://127.0.0.1:5173/quick-start`，创建团队、生成下游 Key、配置上游通道

内核的 API、部署（Docker / systemd）、回滚与故障排查见 [docs/GATEWAY_CORE.md](docs/GATEWAY_CORE.md)。

### 方式二：网关内核 + 控制台（记忆、看板、体检）

```bash
# 1. 启动网关内核（:8096）
go build -o gateway.exe cmd/gateway/main.go && ./gateway.exe

# 2. 启动控制台代理 + 看板（:8200）
cd console
pip install -r requirements.txt        # 向量检索需要 sentence-transformers
python proxy/gateway-proxy.py

# 3. 打开看板
#    http://127.0.0.1:8200/
```

看板「接入」页有四步向导：选身份卡 → 一键写入客户端配置 → 试一试分层注入 → 看注入记录。
下游客户端 Base URL 形如 `http://127.0.0.1:8200/<claude-code|codebuddy|codex|dsh>/<通道名>/...`，
Key 用绑定了身份卡的网关令牌。

### 跑一次体检

```bash
python console/proxy/memory_eval.py          # 召回评测（约 10 分钟，会占检索，建议空闲时跑）
python console/proxy/memory_hygiene.py scan  # 去重 / 冲突 / 过期
python console/tests/verify_permission_attack.py   # 越权对抗
```

结果写入 `console/run/quality/`，也可以在看板「体检」页查看和手动触发。

## 仓库结构

```
├── cmd/ internal/ schema/ web-panel/ mcp-server/   # 网关内核（Go）与管理面板、MCP 服务
├── console/                                        # 控制台（Python + 单文件看板）
│   ├── proxy/        # 看板代理：注入、检索、身份卡/团队、体检、作战数据
│   ├── web/          # 看板与可视化（记忆宇宙、作战地图、体检页）
│   ├── supervisor/   # 守护进程：崩溃自动重启、开机自启
│   ├── eval/         # 召回评测脚本与调参脚本（评测集含私有记忆，仅提供 golden.example.jsonl 格式示例）
│   └── tests/        # 回归与对抗测试
└── docs/
```

## 已知限制

- 目前以 **Windows 本机**为主要运行环境（守护进程、开机自启、本机 agent 会话读取按 Windows 路径实现）
- 提炼质量取决于你配置的上游模型；整篇导入的长原文提炼成知识卡需要大量模型调用
- 评测集规模小，指标只适合看自己项目的趋势
- 记忆管理员的提炼提示词试过两版改进，均因丢失关键数字未采用，仍在迭代

## 路线图

- [ ] 召回评测集扩到 300 条，并提供可公开的脱敏版
- [ ] 记忆冲突仲裁与过期衰减（目前只出建议）
- [ ] 实时增量沉淀（目前为每 15 分钟一轮）
- [ ] Linux / macOS 的守护进程与会话读取

## 参与贡献

欢迎 Issue 和 PR：Bug、文档、评测用例、新客户端接入都行。提交前请先跑 `console/tests` 里相关的回归脚本。

## 许可协议

[MIT License](LICENSE)

## 联系

- Issue：[GitHub Issues](https://github.com/j499712089/Memory-for-AI-Gateway/issues)
