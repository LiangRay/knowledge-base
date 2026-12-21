# Pipecat 语音 Agent 部署到 AgentCore Runtime（Part 1）：四种传输方式讲解版

> 来源：AWS Machine Learning Blog《Deploy voice agents with Pipecat and Amazon Bedrock AgentCore Runtime – Part 1》（2026-03-25，作者：Daniel Wirjo、Kosti Vasilakakis、Lana Zhang、Sundar Raghavan；与 Pipecat/Daily 合作）
> 原文：https://aws.amazon.com/blogs/machine-learning/deploy-voice-agents-with-pipecat-and-amazon-bedrock-agentcore-runtime-part-1/
> 整理时间：2026-12-21
> 说明：第 1–7 节是原文内容重组（架构图转成了 ASCII）；第 8 节「补充分析」是我们自己加的，标了「推断」的地方还没验证。

---

## TL;DR

- **一句话结论**：Pipecat 语音 Agent 打成 ARM64 容器就能跑在 AgentCore Runtime 上。Runtime 负责隔离（每个会话一个 microVM）、弹性和 8 小时长会话。真正要选的是**客户端到 Agent 这一跳用什么协议**。
- **选型路径**：原型阶段用 **WebSocket**（最简单）→ 生产用 **WebRTC + TURN**（Runtime 必须配 VPC）→ 规模化或全球化用 **托管 WebRTC（Daily）** → 呼叫中心场景走 **电话（PSTN/SIP）**。
- **最大的坑**：Runtime 没有公网 IP，AWS NAT Gateway 又是**对称 NAT**，所以 WebRTC 的直连和 STUN 打洞都走不通，**只能靠 TURN 中继**。
- Part 2 会讲 Agent→模型、工具调用、记忆、检索这几段的流式和延迟优化。

---

## 1. 为什么用 AgentCore Runtime 跑语音 Agent

| 痛点 | Runtime 怎么解决 |
|---|---|
| 要求低延迟流式 | 支持双向流（WebSocket `/ws`） |
| 安全隔离 | 每个会话独占一个隔离的 microVM |
| 流量不可预测 | Serverless 自动扩缩容 |
| 多轮长对话 | 单个会话最长持续 **8 小时** |
| 闲置成本 | 只按实际使用的资源计费 |
| 可观测性 | 内置 trace，能看到推理过程和 tool call |

**硬性要求**：容器必须是 **linux/arm64（Graviton）** 架构。

## 2. 延迟发生在哪几段

自然的对话需要端到端 **< 1 秒**。整条链路上有三段双向流：

```
 Client ──①── Agent(Runtime) ──②── Speech Model (Nova Sonic / 级联 STT→LLM→TTS)
                  │
                  └──③── Telephony（PSTN / SIP 转接）
```

| 段 | 要点 |
|---|---|
| ① Client → Agent | 端侧网络条件差异很大（浏览器、App、边缘设备）。**Part 1 只讲这一段** |
| ② Agent → Model | 大多数语音模型提供实时 WebSocket API。选 TTFT 低的模型：S2S 用 Nova Sonic，级联方案用 Nova Lite |
| ③ Telephony | 由呼叫中心或电话系统通过 handoff / SIP 把音频流转给 Agent |

## 3. 四种传输方式对比（原文表格）

| 方式 | 描述 | 性能一致性 | 实现难度 | 适用 |
|---|---|---|---|---|
| **WebSockets** | Web/App 直连 Agent | 好 | 简单 | 原型、轻量场景 |
| **WebRTC（TURN 辅助）** | Web/App 经 TURN 中继连 Agent | 优秀 | 中 | 生产 |
| **WebRTC（托管）** | 经 Daily 这类全球分布的 SFU/TURN 网络接入 | 优秀（全球） | 简单 | 规模化生产，自带观测和多人房间 |
| **Telephony** | 传统电话呼入呼出 | 优秀 | 中 | 呼叫中心、IVR 替换、外呼。延迟取决于电话服务商 |

**类比**：WebSocket 相当于打电话时走一条 TCP 专线，可靠，但一丢包就要等重传，声音会卡。WebRTC 相当于走 UDP 快递，丢一两个包不重发，声音更顺。TURN 是快递中转站：两边都没法直接收件时，统一寄到中转站转交。

## 4. 方式一：WebSocket

```
 Browser ──(1) POST /server──▶ 中间服务器（Pipecat 预置前端）
                                  │ 用 AWS SDK 生成 SigV4 预签名 URL
 Browser ◀──(2) wss://...?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Credential=...
 Browser ══(3) 直连 WebSocket（双向音频）══▶ AgentCore Runtime /ws （Pipecat FastAPI WebSocket transport）
```

- **为什么这样设计**：把凭证管理和 Agent 逻辑分开，浏览器里不放 AWS 凭证。中间服务器只负责签名，签完之后音频流不再经过它。
- Pipecat 用 `FastAPIWebsocketTransport` 暴露 `/ws` 路径，这是 AgentCore Runtime 要求的路径。
- **代价**：TCP 有队头阻塞。网络一抖，音频就会卡顿或积压，所以原文对它的性能评价是「Good」而不是「Excellent」。
- 示例代码：`pipecat-examples/deployment/aws-agentcore-websocket`

## 5. 方式二：WebRTC + TURN（SmallWebRTCTransport）

### 5.1 连接流程

```
 ┌─ Pipecat Client ───────────────┐
 │ Frontend   Intermediary Server │──① SDP offer──▶ Runtime /invoke ──▶ @app.entrypoint
 └────────────────────────────────┘◀── SDP answer（媒体能力 + ICE candidates）
        │
        ② ICE 选路：直连 ✗ → STUN ✗ → TURN ✓
        │
 Users ⇄ ③ WebRTC 媒体 ⇄ TURN Server ⇄ IGW ⇄ NAT GW ⇄ Runtime(VPC 私有子网)
                                                       └ SmallWebRTC → Model Orchestration
                                                                      → Nova Sonic / STT→LLM→TTS
```

`SmallWebRTCTransport` 是轻量的点对点 WebRTC 实现，**直接跑在 Runtime 里面**，不需要单独部署 SFU 媒体服务器。

### 5.2 为什么只能走 TURN（这一节是重点）

| ICE 候选路径 | 在 Runtime 上能不能用 | 原因 |
|---|---|---|
| 直连（本地地址） | ❌ | Runtime 分不到公网 IP |
| STUN 打洞 | ❌ | 需要 UDP 双向进出，而 **AWS NAT Gateway 是对称 NAT**：每个目的地映射不同的端口，打洞会失败 |
| **TURN 中继** | ✅ 推荐 | Runtime 只需要**主动向外**连 TURN，NAT 天然放行 |

### 5.3 VPC 配置

```
                      Public Internet
 Users/Devices ⇄  [ TURN Servers ]  ⇄ ┌ AWS Cloud / VPC ─────────────────────┐
   (公网连接)                          │ Internet GW                           │
                                      │   ⇅                                   │
                                      │ Public subnet:  NAT Gateway           │
                                      │   ⇅                                   │
                                      │ Private subnet: AgentCore Runtime     │
                                      │                 └ Pipecat (WebRTC)    │
                                      └───────────────────────────────────────┘
```

- Runtime 必须用 **VPC 模式**部署（`agentcore-vpc`），放在私有子网里，经 NAT 出网，这样才能用 UDP 连 TURN。
- 中间服务器（`/server`）和 Agent（`/agent`）**都要配置** `ICE_SERVER_URLS`。
- Cloudflare 托管 TURN 的配置示例：

```bash
# agent/.env 和 server/.env
ICE_SERVER_URLS=stun:stun.cloudflare.com,turn:turn.cloudflare.com:53,turn:turn.cloudflare.com:3478,turn:turn.cloudflare.com:5349
```

可选的 TURN：Cloudflare、Twilio、**Amazon KVS**，或者在 VPC 里自建 coturn。

### 5.4 AWS 原生 TURN：Kinesis Video Streams

流程：
1. **一次性准备**：创建一个 KVS signaling channel。这个 channel **只用来拿 TURN 凭证**，信令和媒体仍然走 Pipecat 自己的 WebRTC。
2. **每次建连时**：先调 `GetSignalingChannelEndpoint` 拿到 HTTPS 端点，再调 `GetIceServerConfig` 拿到临时 TURN 凭证（URI、用户名、密码）。
3. 把凭证作为 ICE servers 传给 `RTCPeerConnection`。

| 维度 | KVS 托管 TURN | 第三方 TURN |
|---|---|---|
| AWS 原生 | 是，不依赖外部服务 | 否，要开外部账号 |
| 凭证 | 自动轮换的临时凭证 | 手动管理或由服务商管理 |
| 配置 | 建 channel + 调 API | 配环境变量 |
| 适合 | 以 AWS 为中心的部署 | 图省事，或已经有供应商关系 |

注意事项：

| 项 | 说明 |
|---|---|
| 成本 | 每个活跃 channel **$0.03/月**，可以忽略 |
| 限流 | `GetIceServerConfig` 每个 channel **5 TPS**。月会话量超过 10 万时要做 channel 池：`channels = ceil(峰值每秒新会话数 / 5)` |
| 没有 PrivateLink | VPC 仍然要经 NAT Gateway 访问公网上的 KVS TURN 端点 |
| 凭证生命周期 | 临时凭证，自动轮换 |

示例代码：`pipecat-examples/deployment/aws-agentcore-webrtc-kvs`

## 6. 方式三：托管 WebRTC（Daily，AWS Marketplace）

托管方会提供 TURN 和**全球分布的 SFU**，还自带分析、可观测性和多人房间（不限于 1 对 1 的 Agent 对话）。Daily 本身跑在 AWS 上，有三种部署模式：

| 模式 | 网络 | Runtime 配置 | 适合 |
|---|---|---|---|
| 全托管 SaaS | 走公网连 Daily 的 API 和媒体 | 默认网络就行 | 快速上线 |
| 部署到客户 VPC | Daily 媒体服务器装在你的 VPC 里 | VPC 模式 | 强合规、数据驻留要求 |
| SaaS + PrivateLink | 经 VPC Endpoint 连 Daily，流量不出 AWS 骨干网 | VPC 模式 | 需要隔离，同时要低延迟 |

示例代码：`pipecat-examples/deployment/aws-agentcore-daily`（需要 `DAILY_API_KEY`）

## 7. 方式四：电话（Telephony）

```
 User Phone ⇄ PSTN ⇄ Telephony Services ⇄ AgentCore Runtime ⇄ AI Services
                     ├ Amazon Connect     └ Pipecat Voice Pipeline   ├ Nova Sonic (S2S)
                     └ Twilio / Vonage /    Transport In             └ STT→LLM→TTS
                       Genesys / Daily PSTN Model Orchestration
                                            Transport Out
```

- 根据电话服务商的能力，接入方式可以是 **SIP**，也可以是 **WebSocket / WebRTC 媒体流**。Pipecat 为这些场景提供了对应的 transports 和 serializers（例如 Twilio 的 μ-law 8 kHz 帧格式）。
- 参考：Pipecat Telephony Guide，以及 AWS 博客《Building AI-Powered Voice Applications: Telephony Integration Guide》。

---

## 8. 补充分析（我们加的）

### 8.1 选型决策速查

| 问题 | 选 |
|---|---|
| 先做 PoC 或 Demo | WebSocket（Runtime 默认网络，不用配 VPC） |
| 移动网络或弱网用户多，要稳 | WebRTC + TURN（Runtime 用 VPC 模式 + NAT） |
| 全 AWS、不想引入第三方 | WebRTC + KVS TURN |
| 用户分布全球、需要多人房间、需要通话质量分析 | Daily 托管 WebRTC |
| 呼叫中心或热线 | Amazon Connect / Twilio 等 → Runtime |
| 想要更多基础设施控制权 | 不用 Runtime，改用 ECS 方案（`aws-samples/sample-voice-agent`） |

### 8.2 两个「8」不要混

| 限制 | 值 | 影响 |
|---|---|---|
| AgentCore Runtime 单会话 | **8 小时** | 一通长电话或长对话基本够用 |
| Nova Sonic 单个双向流 | 约 **8 分钟** | Agent 内部要自己做续连和上下文传递（session-continuation 模式）。Runtime 会话不断，但模型连接要重建 |

所以「Runtime 能撑 8 小时」不等于「Nova Sonic 能一直聊 8 小时」。Pipecat 的 Nova Sonic service 是否已经内置了自动续连，**需要验证（推断）**。

### 8.3 与 Nova Sonic 自建 relay 方案的关系

- 之前讨论 Nova Sonic 语音助手时，推荐的是 App ⇄ WebSocket ⇄ relay ⇄ Bedrock 架构。Pipecat on Runtime 本质上就是 **一个 relay 加上一套编排框架**：VAD、打断、级联/S2S 切换、tool call 都由 Pipecat 的 pipeline 处理。
- 官方的 `sample-nova-sonic-websocket-agentcore` 用 **Strands BidiAgent** 实现同样的分层。Pipecat 的优势是**传输层选择多**（WebRTC、Daily、电话 serializer），并且**模型可以随便换**（Nova Sonic、OpenAI Realtime、级联方案等）。
- 两者的鉴权思路一样：中间服务器（或 Cognito Identity Pool）签 SigV4 预签名 URL，前端不放长期凭证。

### 8.4 网络层面的提醒（推断，结合本账号经验）

- NAT Gateway 是对称 NAT，这一点同样影响「**自建 coturn 放在私有子网**」：coturn 本身必须有公网可达的地址（EIP 或 NLB-UDP），不能放在 NAT 后面。
- WebRTC 媒体流量会经过 NAT Gateway，产生 **NAT 数据处理费**（约 $0.045/GB，us-east-1）。语音带宽很小（Opus 约 32–64 kbps，一路一小时约 15–30 MB），量大时才需要算。
- 对国内客户来说，Cloudflare 或 Daily 的全球 TURN 节点在大陆的可达性和延迟需要实测。KVS 在中国区（cn-north-1/cn-northwest-1）是否支持 WebRTC TURN，以及 AgentCore 是否在中国区上线，都要**单独确认**。

### 8.5 实测补充

- WebRTC + KVS 方案已在 us-west-2 用 Nova Sonic 跑通，过程和踩坑见 [实测记录](pipecat-webrtc-kvs-agentcore-hands-on.md)。实测结论：PUBLIC 模式拿不到 relay 候选，必须用 VPC 模式经 NAT 出网；已有的 VPCE 私有 DNS 会改变 Bedrock 的访问路径；自写客户端需要发送 RTVI client-ready。

---

## 参考

- 原文 Part 1：https://aws.amazon.com/blogs/machine-learning/deploy-voice-agents-with-pipecat-and-amazon-bedrock-agentcore-runtime-part-1/
- 示例代码：https://github.com/pipecat-ai/pipecat-examples/tree/main/deployment （aws-agentcore-websocket / -webrtc / -webrtc-kvs / -daily）
- Workshop：https://catalog.workshops.aws/voice-ai-agents/en-US
- ECS 方案：https://github.com/aws-samples/sample-voice-agent
- AgentCore Runtime VPC：https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agentcore-vpc.html
- KVS GetIceServerConfig：https://docs.aws.amazon.com/kinesisvideostreams/latest/dg/API_signaling_GetIceServerConfig.html
- Pipecat SmallWebRTCTransport：https://docs.pipecat.ai/server/services/transport/small-webrtc
- 级联 vs S2S：https://aws.amazon.com/blogs/machine-learning/building-real-time-voice-assistants-with-amazon-nova-sonic-compared-to-cascading-architectures/
