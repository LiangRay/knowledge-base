# 讲解版：AgentCore 怎么收费、怎么选——microVM / Instances / harness

> 资料来源：AWS 官方定价页与开发者指南（2026-12 抓取核实）。文中标 **「自估」** 的数字没有官方出处，只用来演示算法，报价前请重新核实。

---

## 0. 一句话结论

- **microVM**（Runtime 默认形态）：**按秒计费，CPU 按实际用掉的算**。Agent 等模型回复的时间基本只收内存费，所以对「大部分时间在等 LLM」的 Agent 很便宜。
- **Instances**（Runtime instances）：AgentCore 替你托管一台 **EC2**，**开着就按整机收费**，再加 12% 管理费（G 系列 GPU 为 7.8%）。适合重计算、GPU、长任务和大规格。
- **harness**：AgentCore **替你托管 Agent 循环本身**，你只写配置。**harness 本身不收费**，账单还是底层 Runtime、Token 和各工具的费用。
- 绝大多数 Agent 应用里，**大头是 Token，不是计算**；计算费里最容易浪费的是「空闲尾巴」。

---

## 1. 先建立心智模型：三层东西

| 层 | 是什么 | 类比 |
|---|---|---|
| **harness** | 托管的 Agent 循环（Strands 引擎）+ 配置化的模型、工具、记忆 | 厨房里配好的厨师，你只交菜单 |
| **Runtime** | 托管的运行环境，每个会话一个隔离环境 | 带水电的厨房 |
| ├ microVM | Firecracker 微虚机，按秒、按实际消耗计费 | 按分钟计费的共享厨房 |
| └ Instances | 一个会话独占一台 EC2 | 整间包下来的厨房，按小时算租金 |
| **周边能力** | Memory / Gateway / Browser / Code Interpreter / Web Search / Identity / 模型 Token | 水电煤和食材，按用量另算 |

harness 跑在 Runtime 的 microVM 上（CloudTrail 里也记成 `AWS::BedrockAgentCore::Runtime`），所以「harness 的成本」其实就是「Runtime 成本 + 周边能力成本」。

---

## 2. microVM 计费

### 2.1 规则

| 项 | 规则 |
|---|---|
| 计费粒度 | 按秒，最少 1 秒；内存最低按 128 MB 计 |
| **CPU** | 按**每秒实际消耗的 vCPU** 计费，不按配置规格。I/O 等待（比如等 LLM 返回）**不收 CPU 费**，前提是没有后台进程在空转。系统开销也计入 |
| **内存** | 按**截至当前这一秒的峰值**计费（只增不减）|
| 规格 | 默认 2 vCPU / 8 GB，最高 8 vCPU / 32 GB |
| **不支持 GPU** | 模型推理走 Bedrock，按 Token 收费 |

### 2.2 单价（按量 / 承诺基线，基线约便宜 22%）

| 架构 | vCPU-小时 | GB-小时 |
|---|---|---|
| ARM（Graviton） | $0.1276 / $0.0997 | $0.0169 / $0.0132 |
| x86 | $0.1505 / $0.1176 | $0.0199 / $0.0156 |

### 2.3 时长限制（都要设计进方案里）

| 参数 | 值 |
|---|---|
| `maxLifetime` | 最长 **8 小时**（28800 秒），默认 28800。从创建开始算，**有交互也不重置** |
| `idleRuntimeSessionTimeout` | 默认 **900 秒**，可调 60–28800 秒，必须 ≤ maxLifetime |
| 单次请求 | 同步 15 分钟；流式 / WebSocket 60 分钟；异步任务 8 小时（不可调） |
| 回收之后 | 会话变为 Stopped。用同一个 ID 再调用会拉起新的 microVM，**内存里的状态和本地文件都会丢**（session storage 可以保留）|
| 配额 | 并发会话 us-east-1 / us-west-2 各 5000，其他 Region 2500 |

### 2.4 官方算例

100 万个会话 × 每个 10 分钟（CPU 只在部分时间活跃，内存逐步涨到 2.5 GB）：

- 每会话 CPU $0.002127 + 内存 $0.004576 = **$0.006703**
- 月费 **$6,703**

---

## 3. Instances 计费

### 3.1 公式

```
费用 = EC2 费（SP/RI/ODCR 可抵扣） + 管理费（按公开按需价 × 12%，不能抵扣） + EBS + 流量
```

- G 系列 GPU（含 Graviton 的 gr6）管理费为 **7.8%**。
- 支持 g4dn / g5 / g6 / g6e / gr6 / g6f / gr6f / g7 / g7e、inf2，**不支持 P 系列**。

### 3.2 行为要点

| 项 | 说明 |
|---|---|
| 计费区间 | 从开机到停止 / 终止，按实例小时计费（最少约 1 分钟）。**闲置也收全价** |
| 会话与机器 | 一个 `runtimeSessionId` = 一台独立 EC2。同一个 capacity provider、同一个 session ID 下的多个 Agent 共用一台机器和文件系统，不额外收费 |
| 超时 | 空闲超时 60 秒～14 天（默认 900 秒），maxLifetime 最长 14 天 |
| 停止后 | 实例终止，**EBS 保留并继续收费**。同 ID 再调用时开新实例挂回原卷。用 `DeleteCapacityProviderSession` 清理 |
| 坑 | 冷启动慢；只支持 VPC 模式（需要 NAT 或 VPC 端点）；**EC2 控制台默认看不到这些实例，但照样计费**；compute type 创建后不能改 |

### 3.3 官方算例

c7g.2xlarge（8 vCPU / 16 GB，$0.289/小时）× 3 小时：

- EC2 $0.867 + 管理费 $0.104 = **$0.971/次**，每月 1000 次为 $971
- 有 SP 折扣时（**自估**按 30%）：EC2 0.607 + 管理费 0.104 = $0.711/次（管理费不打折）

---

## 4. microVM 还是 Instances：盈亏点

以 8 vCPU / 16 GB（ARM）为例，比较每小时成本：

| | 每小时成本 |
|---|---|
| Instances | 0.289 × 1.12 ≈ **$0.324**（固定） |
| microVM | 内存 16 × 0.0169 = $0.270 + CPU 8 × 0.1276 × 利用率 = $1.021 × 利用率 |

令两者相等：0.270 + 1.021u = 0.324，得 **u ≈ 5%**。

- **CPU 平均利用率低于 5%**（大部分时间在等 LLM、等人）：microVM 更便宜。
- **利用率高于 5%**（编译、跑测试、数据处理）：Instances 更便宜。CPU 跑满 3 小时时，microVM 要 $3.87，大约是 Instances 的 4 倍。
- 注意这个盈亏点主要由内存决定：microVM 光内存一项就占了 Instances 价格的 83%。

**必须用 Instances 的情况**：要 GPU；超过 8 vCPU / 32 GB；超过 8 小时；多个 Agent 共享文件系统；需要嵌套虚拟化。

---

## 5. harness：托管的 Agent 循环

### 5.1 它解决什么

每个 Agent 都有一层编排循环：调模型 → 选工具 → 把结果喂回模型 → 管理上下文 → 处理失败。本地写一个很快，但到了生产环境，还要补上并发、隔离、身份、状态、扩缩容、观测。harness 把这些都变成了**配置**。

```bash
aws bedrock-agentcore-control create-harness \
  --harness-name research_agent \
  --execution-role-arn <ROLE_ARN> \
  --system-prompt '[{"text":"You are a research assistant."}]' \
  --tools '[{"type":"agentcore_browser","name":"browser"}]'
```

- **模型**：Bedrock / OpenAI / Gemini / 任何 LiteLLM 兼容的供应商；**会话中途可以换模型，上下文不丢**；单次调用可以临时覆盖模型、提示词、工具和限制，不改 harness 本身。
- **工具（6 类）**：MCP Server、Gateway、Connections（预览：GitHub / Atlassian / Linear 等）、Browser、Code Interpreter、Inline 函数（在客户端执行，harness 暂停等结果，适合人工审批）。
- **内置工具**：`shell`、`read/write/edit`、`todo_write`、`subagent`（子 Agent）、`retrieve_context`（把大的工具结果移出上下文）、`web_fetch` 等。**`allowedTools: ["*"]` 会放开 shell 和写文件**，生产环境建议逐个列出。
- **环境**：每个会话一个 microVM，自带文件系统和 shell；可以用自己的容器镜像；可以挂载 EFS / S3 Files。`InvokeAgentRuntimeCommand` 能直接在 VM 里执行命令（克隆仓库、装依赖、跑测试），**不经过模型，不耗 Token**。
- **运维**：自带观测；不可变版本 + 命名端点，回滚只需改端点指向；能接评估和 A/B 测试；能作为 Step Functions 的 `InvokeHarness` 状态。
- **逃生通道**：配置不够用时，可以**导出成 Strands 代码**，部署到 Runtime 上自己改。

### 5.2 harness vs Runtime

| 能力 | harness | Runtime |
|---|---|---|
| Agent 循环 | 托管（Strands） | 自己写，框架任选 |
| 换模型 / 中途换供应商 | 配置 | 自己实现 |
| Memory / Gateway / Browser / Code Interpreter / MCP | 配置 | 用 SDK 写代码 |
| Skills、shell/文件工具、观测、流式输出 | 自带 | 自己实现 |
| 隔离、VPC、版本和端点、EFS/S3 挂载、执行 shell 命令、IAM/OAuth 入站认证 | ✅ | ✅（两边一样） |
| **自选框架、双向流（语音）、graph/workflow 式编排** | ❌ | ✅ |

### 5.3 收费

官方原话："**There is no separate harness charge.**"

账单里只有 Runtime microVM（CPU + 内存）+ Token + 用到的 Memory / Gateway / 工具费用。harness 省的是**开发和运维人力**，不是云账单。

### 5.4 安全上的一个坑

调用方用 **SigV4（IAM）** 认证时，harness **不会把终端用户身份传到下游工具**，Token Vault 那套按用户隔离的 OAuth 凭证就用不上。如果要「以具体用户的身份调后端 API」，入站认证得用 **OAuth / JWT**。

---

## 6. 周边能力单价

| 能力 | 价格 |
|---|---|
| Browser / Code Interpreter | $0.0895 / vCPU-小时，$0.00945 / GB-小时（比 Runtime 便宜约 30–45%） |
| Web Search | 每月前 5000 次免费，之后 $7 / 1000 次；Web Answer $10 / 1000 次 |
| Gateway | 调用 $0.005 / 1000 次；语义搜索 $0.025 / 1000 次；建索引 $0.02 / 100 个工具 / 月 |
| Memory 短期 | 写入 $1/GB，读取 $0.20/GB，**每个事件最少按 12 KB、最多按 64 KB 计**；存储按 GB-月、按 TTL 分摊 |
| Identity | 免费 |
| 其他 | ECR / S3 存储、网络流量另计。Free Tier 最多抵扣 $200 |

---

## 7. 三个场景算账

### 7.1 Strands 智能客服 → **microVM 或 harness**

单个会话的假设（**自估**）：5 分钟，10 轮对话；CPU 真正活跃 10 秒，其余时间在等 LLM；1 vCPU / 1 GB；模型每轮输入 3000、输出 300 token，单价按 $3 / $15 每百万 token（**自估**，以实际模型为准）。

| 项 | 计算 | 每会话 |
|---|---|---|
| CPU | 10 s × 1 × 0.1276 / 3600 | $0.00035 |
| 内存 | 300 s × 1 GB × 0.0169 / 3600 | $0.0014 |
| Memory 短期 | 20 个事件 × 12 KB，写入 + 读取 | ≈ $0.0003 |
| **Token** | 30k × $3/M + 3k × $15/M | **$0.135** |
| 合计 | | ≈ $0.137，**Runtime 只占约 1–3%** |

**空闲尾巴**：用户走了，但会话一直挂到默认 900 秒的空闲超时才回收，这段时间按 1 GB 计的内存费是 900 × 0.0169 / 3600 ≈ $0.0042，**是有效计算费的 2 倍多**。处理办法：

- 对话结束时显式调用 `StopRuntimeSession`；
- 空闲超时调到 60–120 秒。

**真正省钱的地方在 Token**：Prompt Caching、选小模型、控制上下文长度（用 `retrieve_context` 或截断）。harness 换模型做 A/B 只需改配置，最适合做这类优化。

### 7.2 RL 环境沙箱 → **Runtime microVM + Command API**（不推荐 harness）

在 RL 里，循环由训练框架和 policy 模型驱动，沙箱只负责执行命令，用不上 harness 的托管循环。

单个 episode 的假设（**自估**）：3 分钟，真正执行 20 秒，1 vCPU / 1 GB：

- CPU 20 × 0.1276 / 3600 = $0.00071，内存 180 × 0.0169 / 3600 = $0.00085，合计 **约 $0.0016**
- GRPO 每 step 256 prompt × 8 rollout = 2048 个 episode，**约 $3.2/step**；1000 step 约 **$3,200**
- ⚠️ 如果每个 episode 调 5 次 Web Search：10240 次 × $7/1000 ≈ **$72/step**，是沙箱费的 20 多倍。训练时应该 mock 或缓存搜索，奖励用规则判分
- 注意并发配额（5000 / 2500）。GPU 训练集群的钱另算，不在 AgentCore 账单里

### 7.3 Claude Code 类常驻编码 Agent → **连接层和执行层分离**

- microVM 最长 8 小时，到点强制回收，**不适合常驻**。
- Instances 能跑 14 天，但闲置也收全价：c7g.large（**自估** $0.0725/小时）× 1.12 × 720 小时 ≈ **$58/人/月**。
- 推荐做法：
  - 会话状态（仓库、上下文、记忆）放在 session storage / EFS / Memory 里持久化；
  - 有任务时才拉起执行环境：轻任务用 microVM（或 harness，自带 shell 和文件工具、subagent、todo），重编译或大规格用 Instances；
  - 空闲就回收。

---

## 8. 选型速查

| 你的情况 | 选 |
|---|---|
| 标准对话或工具型 Agent，不想写循环代码 | **harness** |
| 已经有 LangGraph / CrewAI / 自研框架，或需要 graph 编排、语音双向流 | **Runtime microVM** |
| 大部分时间在等 LLM，CPU 利用率 < 5% | **microVM** |
| 重计算（编译、测试、数据处理），利用率 > 5% | **Instances** |
| 要 GPU、> 8 vCPU / 32 GB、> 8 小时、多 Agent 共享文件系统、嵌套虚拟化 | **Instances** |
| 只需要一个跑代码的沙箱 | 先看 **Code Interpreter**（更便宜），不够用再上 Runtime |

## 9. 控账单清单

1. 会话结束时显式调用 `StopRuntimeSession`；空闲超时按场景调小（60–120 秒）。
2. microVM 里不要留后台空转进程，否则「等 LLM 不收 CPU 费」就不成立了。
3. 内存按峰值计，规格按实际需要给，不要一上来就 8 GB。
4. Instances：在 EC2 控制台默认看不到这些实例，要用 Cost Explorer 或 AgentCore API 盯着；停止后记得清理 EBS（`DeleteCapacityProviderSession`）。
5. 托管工具（Web Search 等）按次收费，高频场景先算一笔账，必要时 mock 或缓存。
6. 稳定用量可以用承诺基线（约便宜 22%）；Instances 的 EC2 部分可以用 SP / RI 抵扣。

## 参考

- [AgentCore 定价](https://aws.amazon.com/bedrock/agentcore/pricing/)
- [AgentCore harness](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/harness.html) / [Harness vs. Runtime](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/harness-vs-runtime.html) / [Tools](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/harness-tools.html) / [Environment](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/harness-environment.html) / [Security](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/harness-security.html)
- [Runtime 生命周期设置](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-lifecycle-settings.html) / [配额](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/bedrock-agentcore-limits.html)
- [Runtime instances 工作原理](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-instances-how-it-works.html) / [计算类型对比](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-compare-compute-types.html)
