# Knowledge Base

学习总结与知识整理仓库

## 目录

- [Amazon Alexa 讲解版：是什么、怎么工作、智能家居客户如何接入（含云到云 Smart Home Skill 参考架构图）](smart-home/alexa/alexa-smart-home-explained.md)
- [讲解版：Roofline 屋顶线模型——访存受限 vs 计算受限（H100 拐点 295、batch=1 decode 为什么慢、各卡拐点对比、凑批收益、KV 缓存代价、量化、投机解码）](gpu-scheduling/roofline-model-explained.md)
- [g6e.24xlarge（4× L40S）NCCL AllReduce 实测与调优](gpu-scheduling/g6e-nccl-allreduce-benchmark.md)
- [GPU 集群性能测试清单（七层框架 + 可运行命令）](gpu-scheduling/gpu-cluster-benchmark-checklist.md)
- [论文笔记：Expert Coupling in MoE Pretraining（相关性专家摆放 + Token Shuffling 降低 EP All-to-All）](gpu-scheduling/moe-expert-coupling-a2a-paper-notes.md)
- [讲解版：AWS g7e.48xlarge 架构 vs RTX PRO Server 裸金属（同为 8×RTX PRO 6000：4 switch×2 GPU 同形，每 GPU 400G vs 200G、BF3 vs Nitro、P2P 分级、选型 + 拓扑图/drawio）](gpu-scheduling/g7e-architecture-vs-rtxpro-server.md)
- [g7e PD 分离测试方案（同机 1P1D → 跨机 EFA/GDR/NIXL）+ 一键脚本](gpu-scheduling/g7e-pd-disagg-test/README.md)
- [LiteLLM Proxy 路由机制深度指南](litellm/litellm-proxy-routing-guide.md)
- [GPT 推理模型跨供应商路由：encrypted_content 问题与 Hook 丢弃方案](litellm/gpt-encrypted-content-cross-provider.md)
  - [讲解版：为什么要在网关丢弃加密 reasoning](litellm/encrypted-reasoning-strip-explained.md)
- [LiteLLM 服务端联网搜索：websearch_interception + AgentCore Gateway（Claude/GPT/Codex 实测：工具名、global. 前缀、Responses 路由、Codex 重复参数四个坑）](litellm/litellm-websearch-agentcore-gateway.md)
- [Bedrock GPT 图片输入限制："encoded media budget" 400 解读（每请求约 60 MiB 处理后体积，实测阈值 + 五道限制对比 + 规避方法）](bedrock-media-limits/gpt-encoded-media-budget.md)
- [Claude Code 接入第三方模型：Anthropic Messages API 兼容生态](claude-code/anthropic-compatible-providers.md)
- [拆开一个 Agent Sandbox：架构、场景和形态（含 Google ACE / AgentCore 映射）](agent-sandbox/agent-sandbox-architecture.md)
- [AgentENV（AENV）：用对象存储重构 Agent 执行环境 —— Kimi K3 背后的沙箱架构（含 AWS 映射）](agent-sandbox/agentenv-state-elasticity.md)
- [讲解版：AgentCore 怎么收费、怎么选——microVM / Instances / harness（按实际 CPU 计费、5% 盈亏点、托管 Agent 循环、客服/RL/常驻编码三场景算账）](aws-agentcore/agentcore-runtime-harness-billing-explained.md)
- [AgentCore Web Search 实测：InvokeWebSearch API + Codex 通过 MCP 联网 + mcp-proxy-for-aws 原理](aws-agentcore/agentcore-web-search-api-and-codex-mcp.md)
- [Pipecat 语音 Agent 部署到 AgentCore Runtime：WebSocket / WebRTC+TURN（KVS）/ Daily 托管 / 电话 四种传输对比（Part 1 讲解版）](aws-agentcore/pipecat-voice-agent-transports-on-agentcore.md)
- [Pipecat WebRTC + KVS TURN on AgentCore 实测记录（Nova Sonic，VPC+NAT、VPCE SG、RTVI client-ready 三个坑）](aws-agentcore/pipecat-webrtc-kvs-agentcore-hands-on.md)
- [S3 视频在线播放：手动配置手册（公开桶 + 格式兼容性实测 + CloudFront OAC 建议）](s3-video/s3-public-video-manual-setup.md)
- [拉专线到 AWS：Direct Connect 专用连接 + 机房交叉连接全流程（LOA-CFA 解读、工单核对、排障）](direct-connect/dx-dedicated-connection-cross-connect-guide.md)
- [智驾专利解读：整车平台与车队运营（Waymo Gen 6 × 小鹏 BEV+Transformer 端到端）](autonomous-driving/patent-review-vehicle-platform-and-fleet-ops.md)
- [智驾数据脱敏：每天 1 万 bag 的人脸/车牌打码方案、GPU 估算与 PoC](autonomous-driving/data-anonymization/README.md)
