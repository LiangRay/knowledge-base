# Pipecat WebRTC + KVS TURN 部署到 AgentCore Runtime：实测记录（Nova Sonic 版）

> 配套理论篇：[四种传输方式讲解版](pipecat-voice-agent-transports-on-agentcore.md)
> 实测时间：2026-12，us-west-2；示例 `pipecat-examples/deployment/aws-agentcore-webrtc-kvs`；pipecat-ai 1.19.0
> 本文的资源 ID 全部用占位符（`<SUBNET_ID>`、`<SG_ID>` 等）。

---

## TL;DR

**一句话结论**：WebRTC 版要在 AgentCore 上跑通，Runtime **必须用 VPC 模式，并让流量经 NAT 出公网**。PUBLIC 模式下拿不到 TURN relay 候选，ICE 会一直卡在 connecting。跑通后热启动约 2 秒建立连接，从问题说完到听到回答约 1.3 秒。

实测踩了 3 个坑，按排查顺序：

| # | 现象 | 根因 | 解决 |
|---|---|---|---|
| 1 | ICE 卡在 `connecting`，Agent 侧 SDP 只有 `169.254.x` 的 host 候选 | **PUBLIC 模式封了出站 UDP**，连 KVS TURN 都分配不到。改用 `turns:`（TLS/443）也不行 | 改为 **VPC 模式**，放进有 NAT 的私有子网 |
| 2 | 连接成功（connected），但 Agent 不说话，CloudWatch 日志报 `Error disconnecting: A timeout error` | VPC 里已有 bedrock-runtime VPCE，且开了私有 DNS。Nova Sonic 流量走 VPCE，但 Runtime 的 SG 不在 VPCE SG 的入站放行范围内 | Runtime **加挂 VPCE 所用的 SG**（未单独验证，见 §5） |
| 3 | 上面两点都修好后仍无声 | Pipecat **RTVI 协议**要求客户端通过 DataChannel 发送 `client-ready`，否则 bot 不会开始对话 | 客户端建 DataChannel，并发送 `client-ready` |

---

## 1. 架构与数据路径（实测版）

```
 测试客户端 (aiortc, 本机 EC2)
   │ ① POST /start、/sessions/{id}/api/offer  (HTTP, SDP 信令)
   ▼
 server.py (localhost:7860)  ──② InvokeAgentRuntime (HTTPS, SigV4)──►  AgentCore Runtime (VPC 模式)
                                                                    │  Pipecat + Nova Sonic
                                                                    │  ③ GetIceServerConfig → KVS
                                                                    │  ④ 媒体: UDP → NAT GW(EIP) → KVS TURN
 客户端 ⑤ 媒体: UDP ─────────────────────► KVS TURN (公网) ◄───────────┘
                                                                    │  ⑥ Nova Sonic 双向流
                                                                    └─► bedrock-runtime VPCE（私有 DNS）
```

- **信令**（SDP offer/answer）走 Runtime 的 HTTP 调用，这条路 PUBLIC 模式也能通。
- **媒体**（RTP/UDP）必须经过 TURN 中继。Runtime 没有公网可达地址，只能主动连出去，向 TURN 申请 relay 地址。
- 实测 Agent 侧的候选长这样：`typ relay raddr <NAT_EIP>`。`raddr` 是 NAT 的 EIP，说明 UDP 确实从 NAT 出去了。
- KVS TURN **不支持 PrivateLink**，所以即便用 VPC 模式也得经 NAT。

> 类比：Runtime 就像一间没有门牌号的会议室，外面的人打不进来。TURN 是公网上的一个「转接台」：会议室先主动打给转接台占一个分机号（relay 候选），客户端再拨这个分机。PUBLIC 模式相当于会议室连往外打电话（出站 UDP）都被禁了。

### 1.1 本地 7860（server.py）做什么

**一句话**：`server/server.py` 是一个 FastAPI 小服务，只做两件事：**替客户端向 KVS 领一份 TURN 账号**，以及**把 SDP 转交给 AgentCore Runtime**。音频不经过它。

| 接口 | 做什么 | 调用的后端 |
|---|---|---|
| `POST /start` | 分配 sessionId；调用 `get_kvs_ice_servers()` 领取 TURN 地址和临时用户名、密码 | KVS |
| `POST /sessions/{id}/api/offer` | 把客户端的 SDP offer 转交给 Agent，再把 Agent 的 answer 带回 | `bedrock-agentcore:InvokeAgentRuntime` |
| `PATCH /sessions/{id}/api/offer` | 把补发的 ICE candidate（trickle）转交给 Agent | `InvokeAgentRuntime` |

`get_kvs_ice_servers()` 和 KVS 的交互分 3 步：

1. `kinesisvideo.describe_signaling_channel`：拿到信令通道的 ARN；通道不存在时调用 `create_signaling_channel` 新建。
2. `kinesisvideo.get_signaling_channel_endpoint(Protocols=["HTTPS"])`：查出这个通道的 HTTPS 接入点地址。
3. 用这个地址创建 `kinesis-video-signaling` 客户端，调用 `get_ice_server_config(Service="TURN")`，返回几个 TURN 地址和一组临时用户名、密码，有效期几分钟。

几点说明：

- **KVS 信令通道在这里只是个「凭证壳」**。KVS 有自己的一套 WebRTC 信令协议（Master/Viewer 模式，基于 WebSocket），这个示例完全没用。之所以要建通道，只是因为 `GetIceServerConfig` 必须传一个通道 ARN。
- **两端各领各的 TURN 账号**。7860 为客户端领一份，Runtime 里的 `pipecat-agent.py` 自己再领一份，所以 Runtime 的执行角色也需要 KVS 权限。坑 1 卡在 Agent 这一侧：它领到了账号，但连不上 TURN。
- **7860 调用 KVS 和 Runtime 时用的是服务端的 IAM 身份**，客户端拿到的只有临时 TURN 账号和 SDP answer，不接触 AWS 凭证。生产环境里，这一层就是普通的业务后端（可以跑在 Lambda、ECS 或已有服务上），鉴权和限流也放在这里做。

> 类比：7860 像前台接待。前台先去 KVS 领一张临时门禁卡（TURN 账号）交给客户，再把客户的名片（SDP offer）递进会议室（Runtime），把会议室回的名片（answer）带出来。之后双方在转接台（TURN）上直接通话，前台不再参与。

### 1.2 「转交 SDP」就是在交换信令

在 WebRTC 里，「信令」指的是正式传媒体之前，双方要先互相告知的信息：

| 信令内容 | 作用 | 本方案走哪个接口 |
|---|---|---|
| **SDP offer / answer** | 协商编码（如 Opus）、媒体路数（音频、视频、DataChannel）、DTLS 加密指纹、ICE 用户名和密码 | `POST /sessions/{id}/api/offer` |
| **ICE candidate** | 告诉对方「可以在这些地址找到我」，类型有 host、srflx（STUN 探测到的公网地址）、relay（TURN 分配的地址） | 写在 SDP 里一次带上，或用 `PATCH` 补发（trickle） |
| 会话控制 | 开始、结束，以及区分不同会话 | `POST /start` 分配 sessionId |

**为什么要自己转交？** WebRTC 标准只规定了信令的内容格式（SDP），**没规定用什么通道传**，各家做法不同：

- 自建方案常用 WebSocket；
- KVS 自带一套信令（Master/Viewer）；
- Daily 用自家的 API；
- 这个示例用的是 **HTTP → 7860 → InvokeAgentRuntime（HTTPS）**，因为 AgentCore Runtime 对外只有 `InvokeAgentRuntime` 这一个入口，信令只能借这条路走。

两个容易混淆的点：

1. **领 TURN 账号不算信令**，它属于 ICE 配置（相当于先拿到转接台的密码）。只是通常放在信令开始前一起做，这里放在 `/start` 里。
2. **本次测试没有用到 trickle**。aiortc 会先把所有 candidate 收集完，再生成 SDP，所以一次 offer/answer 往返就够了，Agent 回的 answer 里直接带有 `typ relay`。浏览器默认用 trickle：边收集边用 PATCH 补发，连接建得更快。

**一句话区分**：

| | 职责 | 协议 | 路径 |
|---|---|---|---|
| 信令 | 约定**怎么通话** | HTTP | 经过 7860 → Runtime |
| 媒体 | **真正通话** | UDP | 经过 TURN，不经过 7860 |

---

## 2. 部署步骤（含对示例的修改）

### 2.1 依赖与代码修改

原示例使用 Deepgram STT + Bedrock LLM + Cartesia TTS 的级联方案。为免引入第三方 API Key，改成 **Nova Sonic 语音到语音**：

| 文件 | 修改 |
|---|---|
| `pyproject.toml`、`agent/pyproject.toml` | 依赖改为 `pipecat-ai[aws,aws-nova-sonic,webrtc,silero,runner]` |
| `agent/pipecat-agent.py` | 去掉 STT/TTS，改用 `AWSNovaSonicLLMService`，pipeline 变为 `input → user_agg → llm → output → assistant_agg` |
| `agent/pipecat-agent.py`、`server/server.py` | TURN URL 过滤由 `startswith("turn:")` 改为 `startswith(("turn:", "turns:"))`，保留 TLS 备用 |
| `scripts/setup-iam-role.sh` | 执行角色权限加 **`bedrock:InvokeModelWithBidirectionalStream`**（Nova Sonic 必需，原脚本没有） |
| `scripts/launch.sh` | 去掉 `PRIVATE_SUBNET_2`，只用一个子网 |

Nova Sonic 的关键代码：

```python
from pipecat.services.aws.nova_sonic.llm import AWSNovaSonicLLMService

creds = boto3.Session().get_credentials().get_frozen_credentials()   # 取 Runtime 执行角色的临时凭证
llm = AWSNovaSonicLLMService(
    access_key_id=creds.access_key,
    secret_access_key=creds.secret_key,
    session_token=creds.token,
    region=os.getenv("SONIC_REGION", AWS_REGION),
    settings=AWSNovaSonicLLMService.Settings(
        model=os.getenv("SONIC_MODEL", "amazon.nova-2-sonic-v1:0"),
        voice=os.getenv("SONIC_VOICE", "matthew"),
        system_instruction="You are a friendly voice assistant ... Keep answers short.",
    ),
)
pipeline = Pipeline([transport.input(), user_aggregator, llm, transport.output(), assistant_aggregator])
```

> 注意：临时凭证在 Runtime 里会过期。长会话需要刷新凭证，或者确认 SDK 能否直接用 credential provider。这一点**未验证**。

### 2.2 部署命令

示例代码在 Pipecat 官方示例仓库：https://github.com/pipecat-ai/pipecat-examples/tree/main/deployment/aws-agentcore-webrtc-kvs

整个仓库比较大，可以只拉这一个目录：

```bash
git clone --depth 1 --filter=blob:none --sparse https://github.com/pipecat-ai/pipecat-examples.git
cd pipecat-examples
git sparse-checkout set deployment/aws-agentcore-webrtc-kvs
# 先按 §2.1 改好依赖和代码，再执行下面的部署步骤
```

```bash
cd deployment/aws-agentcore-webrtc-kvs
unset VIRTUAL_ENV; export AWS_REGION=us-west-2 AWS_DEFAULT_REGION=us-west-2
UV_PYTHON=3.12 uv sync

# 1) KVS 信令通道（只用于 GetIceServerConfig 取 TURN 凭证）
#    + IAM 执行角色 + 生成 .bedrock_agentcore.yaml / Dockerfile
yes "" | ./scripts/configure.sh

# 2) VPC 模式：写 vpc-config.env（launch.sh 会读取并改写 yaml）
cat > vpc-config.env <<EOF
VPC_ID=<VPC_ID>
PRIVATE_SUBNET_1=<PRIVATE_SUBNET_WITH_NAT>
SG_ID=<RUNTIME_SG_ID>          # 新建，只放行出站即可
EOF

# 3) 部署（CodeBuild 构建 ARM64 镜像 → ECR → Runtime）
./scripts/launch.sh

# 4) launch.sh 会把 server/.env 的 AGENT_RUNTIME_ARN 清空，需要手动写回（见 §4 坑 4）
# 5) 起本地信令服务
cd server && ../.venv/bin/python server.py --port 7860
```

最终生成的 `.bedrock_agentcore.yaml` 网络段：

```yaml
network_configuration:
  network_mode: VPC
  network_mode_config:
    subnets:
      - <PRIVATE_SUBNET_WITH_NAT>
    security_groups:
      - <RUNTIME_SG_ID>        # 新建，仅出站
      - <BEDROCK_VPCE_SG_ID>   # 已有 bedrock-runtime VPCE 的 SG（坑 2）
```

- 首次用 VPC 模式时，会自动创建服务关联角色 `AWSServiceRoleForBedrockAgentCoreNetwork`。
- 日志里出现 `VPC configuration validated` 即表示网络配置通过校验。

---

## 3. 无浏览器的自动化测试客户端

脚本：[`scripts/pipecat-webrtc-e2e/e2e_client.py`](scripts/pipecat-webrtc-e2e/e2e_client.py)

思路：
1. 用 Polly 合成英文问题，格式为 16k 单声道 wav：前面 6s 静音（等 bot 问候说完）+ 问题 + 12s 静音。
2. 走示例 server 的两个接口：`POST /start` 拿到 sessionId 和 KVS TURN 凭证，再 `POST /sessions/{id}/api/offer` 交换 SDP。
3. 用 aiortc 发起 offer：audio sendrecv + video recvonly + **DataChannel**。
4. DataChannel 打开时，**发送 RTVI `client-ready`**：

```json
{"label":"rtvi-ai","type":"client-ready","id":"c1",
 "data":{"version":"1.0.0","about":{"library":"aiortc"}}}
```

5. 打印 RTVI 事件（`bot-ready` / `user-transcription` / `bot-transcription` / `bot-started|stopped-speaking`），同时把 bot 音频录到 `/tmp/agent-reply.wav`。
6. 检查 answer SDP 里有没有 `typ relay`。**这是判断网络是否通的第一信号**。

### 实测时间线（热启动）

| t | 事件 |
|---|---|
| 2.1s | offer → answer 200（SDP 约 4.8 KB，含 `typ relay raddr <NAT_EIP>`） |
| 2.2s | `pc state: connected` |
| 2.3s | DataChannel 打开，发送 client-ready，收到 `bot-ready` |
| 3.6s | bot 问候：*"Hello! I'm your friendly voice assistant here to help with your WebRTC call."* |
| 13.5s | user-transcription：*"hi what is the capital of france answer in one sentence"* |
| 13.5s | bot：*"The capital of France is Paris."* |
| 15.7s | bot-stopped-speaking |

- **从问题说完到 bot 开口约 1.3s**。这是按音频时间轴推算的，没有精确打点，包含 Nova Sonic 的 VAD 端点检测时间。
- 冷启动（Runtime 新 session 拉起容器）没有单独测量。此前 VPC 模式第一次测试从握手到 connected 用了约 7.7s，其中包含冷启动。

---

## 4. 坑位详解（排查过程）

### 坑 1：PUBLIC 模式拿不到 relay 候选

- **现象**：ICE 一直 `connecting`。Agent 返回的 SDP 里只有 `169.254.x.x` 的 host 候选，**没有 relay**。
- **排查**：
  - 只保留 `turn:`（UDP 3478）→ 没有 relay；
  - 加上 `turns:`（TLS 443）→ 仍然没有。
  - 说明 PUBLIC 模式不只是封了 UDP，连 TURN 分配都没完成。**推断**：PUBLIC 模式的出口限制了非 HTTP(S) 流量，或者 aiortc/aioice 对 `turns:` 的支持不完整。两种可能都没有单独验证。
- **结论**：按原文要求用 VPC 模式 + NAT。原文写的「只能走 TURN」指的就是这个场景。

### 坑 2：VPCE 私有 DNS 截走了 Nova Sonic 流量

- **现象**：VPC 模式下连接已经 connected，但没有声音。CloudWatch 日志出现 `Error disconnecting: A timeout error`。
- **根因**：
  - 同一个 VPC 里已经有 `bedrock-runtime` 接口端点，并开启了**私有 DNS**；
  - `bedrock-runtime.us-west-2.amazonaws.com` 在 VPC 内会解析到 VPCE 的私网 IP，不会走 NAT；
  - VPCE 的 SG 只放行特定来源，新建的 Runtime SG 不在放行范围内，所以连接超时。
- **解决**：Runtime 加挂 VPCE 所用的 SG。这个 SG 的入站规则很可能是「放行同 SG 来源」。规则本身没有改。
  - 更规范的做法：在 VPCE 的 SG 上加一条入站规则，放行 Runtime SG 的 443。
- **教训**：VPC 模式下，Runtime 访问 AWS 服务的路径由 **VPC 现有的 VPCE + 私有 DNS** 决定，不一定走 NAT。上线前要检查：
  - 列出 VPC 内的接口端点：`aws ec2 describe-vpc-endpoints --filters Name=vpc-id,Values=<VPC_ID>`
  - 逐个核对它们的 SG 是否放行 Runtime。
  - 重点关注：bedrock-runtime、ECR（api/dkr）、logs、kinesisvideo。

### 坑 3：RTVI client-ready

- **现象**：网络和模型都通了，但 bot 一句话都不说。
- **根因**：示例 agent 用的是 Pipecat 的 RTVI 处理器，bot 要等客户端在 DataChannel 上发出 `client-ready` 才会触发 `on_client_ready`，然后开始问候并启动 pipeline。官方 JS/React 客户端 SDK（`@pipecat-ai/client-js`）会自动发送这条消息，自己写的客户端就得手动发。
- **适用范围**：凡是自写客户端（原生 iOS/Android、aiortc、压测脚本）对接 Pipecat RTVI，都要实现这一步。

### 坑 4：launch.sh 清空 ARN

- `launch.sh` 末尾调用了 `agentcore describe` 来取 ARN，而新版 starter toolkit CLI 已经没有这个子命令，结果写进 `server/.env` 的是空值。
- 临时办法：从 `agentcore status` 的输出或 `aws bedrock-agentcore-control list-agent-runtimes` 取 ARN，手动写回 `AGENT_RUNTIME_ARN=`。

---

## 5. 未验证 / 待办

- [ ] **坑 2 是否单独成立**：加挂 VPCE SG 和补发 client-ready 是同一轮修好的，两个因素没有分开验证。严格的验证方法：去掉 VPCE SG，保留 client-ready，看 Nova Sonic 是否超时。
- [ ] 冷启动耗时的单独测量（新 session）。
- [ ] Nova Sonic 连续会话 8 分钟上限与 Runtime 8 小时上限的关系（见理论篇 §8.2）。
- [ ] A/B 对比：在 3–5% 丢包下（tc netem），对比 WebSocket 版和 WebRTC 版的延迟与音质。
- [ ] 执行角色临时凭证过期后，长会话如何续期。

---

## 6. 成本与资源清单（本次测试）

| 资源 | 计费 | 备注 |
|---|---|---|
| AgentCore Runtime | 按会话的 CPU 和内存秒计费 | 空闲不收费 |
| KVS 信令通道 | 每通道每月约 $0.03，另加 TURN 流量费 | 只用来取 TURN 凭证 |
| NAT Gateway | 复用现有 NAT，只增加数据处理费，约 $0.045/GB | 语音每路每小时约 15–30 MB |
| ECR 镜像 / CodeBuild | 存储费 + 构建分钟数 | |
| IAM 执行角色、SG、服务关联角色 | 免费 | |

清理顺序：
1. 删 Runtime（`agentcore destroy` 或 `delete-agent-runtime`）；
2. 删 KVS 信令通道；
3. 删 ECR 仓库和 CodeBuild 项目；
4. 删 IAM 角色；
5. 等 Runtime 的 ENI 释放后，再删 SG。

---

## 7. 讲给别人听的版本

- **为什么不用 PUBLIC 模式？** PUBLIC 模式下 Runtime 没法往外发 UDP，WebRTC 媒体流过不去，只能放进 VPC 走 NAT 出网。
- **NAT 贵不贵？** 能复用现有 NAT 的话，只多出流量费。一路语音一小时几十 MB，基本可以忽略。
- **自己写客户端要注意什么？** 必须遵守 Pipecat 的 RTVI 握手，先发 `client-ready`，bot 才会开口。
- **企业 VPC 里最容易踩的坑？** 已有的 VPCE 私有 DNS 会改变 AWS API 的访问路径，SG 不放行时表现为「连上了但不说话」，看起来像模型出了问题。
