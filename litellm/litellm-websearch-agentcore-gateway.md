# LiteLLM 服务端联网搜索：websearch_interception + AgentCore Gateway（含 Codex / GPT 实测与两处修复）

> 实测环境：LiteLLM v1.99.0（`ghcr.io/berriai/litellm:v1.99.0`，隔离测试容器）、Codex CLI 0.156.1、Claude haiku-4.5（Bedrock us-west-2）、gpt-6.2-sol（bedrock_mantle，us-west-2 Runtime）、AgentCore Gateway（us-east-1，target `web-search`）。时间 2026-12。
>
> 相关：[AgentCore Web Search API + Codex 走 MCP](../aws-agentcore/agentcore-web-search-api-and-codex-mcp.md)（客户端 MCP 方案）

## 一句话结论

**在 LiteLLM 打开 `websearch_interception` 回调，再配一个 `agentcore` search provider 指向 AgentCore Gateway 的 MCP 端点，所有客户端只要把地址指向 LiteLLM，就能"免配置"联网搜索。** Claude Code、OpenAI SDK、Codex 都不用装 MCP。
Claude 直接就能用。GPT（bedrock_mantle）和 Codex 在 1.99.0 上要多修两个问题，修复代码见 [`hooks/websearch_mantle_fixes.py`](hooks/websearch_mantle_fixes.py)。

## 原理

```
客户端 (Claude Code / Codex / SDK)
   │  请求里带 web_search 工具
   ▼
LiteLLM ── websearch_interception（pre-call）
   │  ① 把 web_search 工具改写成普通 function 工具 litellm_web_search
   ▼
模型 (Bedrock Claude / Mantle GPT)
   │  ② 模型返回 tool_call: litellm_web_search(query=...)
   ▼
LiteLLM ── websearch_interception（agentic hook）
   │  ③ 拦截 tool_call，调用 search_tools: agentcore-search
   │       └─► AgentCore Gateway /mcp  (SigV4, bedrock-agentcore)
   │              └─► target web-search → InvokeWebSearch
   │  ④ 把搜索结果作为 tool_result 拼回去，再请求模型一次（follow-up）
   ▼
模型给出最终回答 → LiteLLM 包装成对应 API 格式（Anthropic 的 server_tool_use + web_search_tool_result）→ 客户端
```

类比：客户端以为自己在用"官方内置搜索"，实际是 LiteLLM 这个前台把模型的"我要查一下"截了下来，替它去 AgentCore 查完，再把结果塞回给模型。

## 为什么用这个方案

| 对比 | 客户端 MCP（每台机器配 mcp-proxy-for-aws） | 服务端拦截（本文） |
|---|---|---|
| 客户端配置 | 每个客户端都要装 MCP + AWS 凭证 | 只改 base_url |
| 凭证 | 每个用户都要有 `bedrock-agentcore` 权限 | 只有 LiteLLM 的角色需要 |
| 审计/计费 | 分散 | 全部在 LiteLLM 里，可按 key/team 统计 |
| 客户端是否兼容 | 要客户端支持 MCP | 客户端用自己原生的 web_search 写法就行 |
| 代价 | — | 多一跳模型调用（一次搜索 = 2 次模型请求 + 1 次搜索） |

## 服务端配置

```yaml
model_list:
  - model_name: claude-haiku-4
    litellm_params:
      model: bedrock/us.anthropic.claude-haiku-4-5-20251001-v1:0
      aws_region_name: us-west-2

  - model_name: gpt-6.2-sol
    litellm_params:
      model: bedrock_mantle/global.openai.gpt-6.2-sol
      aws_region_name: us-west-2
      api_base: "https://bedrock-runtime.us-west-2.amazonaws.com/openai/v1"   # 见坑 1
      additional_drop_params: ["client_metadata"]
    model_info:
      mode: responses
      supports_reasoning: true
      supports_function_calling: true
      supported_endpoints: ["/v1/responses"]
      use_openai_responses_path: true

search_tools:
  - search_tool_name: agentcore-search
    litellm_params:
      search_provider: agentcore
      api_base: os.environ/AGENTCORE_GATEWAY_URL   # https://<gateway-id>.gateway.bedrock-agentcore.<region>.amazonaws.com/mcp
      aws_region_name: us-east-1                   # Gateway 所在 region

litellm_settings:
  callbacks:
    - websearch_interception
    - websearch_mantle_fixes.websearch_mantle_fixes_instance   # GPT/Codex 才需要
  websearch_interception_params:
    enabled_providers: ["bedrock", "bedrock_mantle"]   # 不写 bedrock_mantle 的话，GPT 请求不会被拦截
    search_tool_name: agentcore-search
    max_agentic_loops: 5
```

要点：
- `agentcore` provider 走的是 **Gateway 的 MCP 端点**（`AGENTCORE_GATEWAY_URL`），不是直接调 `InvokeWebSearch` API；签名用 LiteLLM 的 AWS 凭证（SigV4，service `bedrock-agentcore`）。
- 启动日志里出现 `Proxy initialized with Search Tools: agentcore-search (agentcore)` 就说明加载成功。
- 可以先用 `POST /v1/search/agentcore-search` 单独测搜索（不经过模型）。

## 客户端写法与实测

| 接口 | 工具写法 | 结果 |
|---|---|---|
| `/v1/search/agentcore-search` | 直接搜 | ✅ 1.0s |
| `/v1/messages`（Claude Code） | `{"type":"web_search_20250305","name":"web_search"}` | ✅ 4.0s，返回 server_tool_use → web_search_tool_result → text |
| `/v1/responses`（Claude） | `{"type":"web_search"}` | ✅ 3.8s |
| `/v1/responses`（gpt-6.2-sol） | `{"type":"web_search"}` | ✅ 3.8s（需要修复 1） |
| `/chat/completions` | function 工具，名字叫 `litellm_web_search` | ✅ 3.6s |
| `/chat/completions` | `{"type":"web_search"}` | ❌ 不会被拦截 |
| `/chat/completions` | `web_search_options` | ❌ 400 UnsupportedParamsError |
| **Codex 0.156.1**（Responses） | `web_search = "live"` | ✅ 需要修复 1 和 2 |

拦截能识别哪些工具（源码 `integrations/websearch_interception/tools.py`）：
- Responses：`type` 以 `web_search` 开头，或者名字叫 `litellm_web_search` 的 function 工具。
- Chat Completions：**只认**名字叫 `litellm_web_search` 的 function 工具。

### Codex 客户端配置

```toml
model_provider = "litellm"
model = "gpt-6.2-sol"
web_search = "live"          # 改成 live；之前为了用 MCP 设的是 disabled

[model_providers.litellm]
name = "LiteLLM"
base_url = "http://<litellm-host>:<port>/v1"
wire_api = "responses"

# 不再需要 [mcp_servers.agentcore-search]
```

## 踩坑与修复（LiteLLM 1.99.0）

### 坑 1：`global.openai.*` 模型被当成 Chat 处理

- **现象**：`model: bedrock_mantle/global.openai.gpt-6.2-sol` 的请求落到 `/chat/completions` 模拟，没有走 Responses。
- **根因**：`llms/bedrock_mantle/common_utils.py` 里的 `mantle_supports_responses()` 只查 `litellm.model_cost["bedrock_mantle/<model>"]` 的 `supported_endpoints` / `mode`。内置表只有 `openai.gpt-6.2-sol`，没有带 `global.` 的版本，查不到就返回 False。在 deployment 上写 `model_info` 不起作用。
- **试过但不行的办法**：
  - 改成 `model: bedrock_mantle/openai.gpt-6.2-sol`：Mantle 端点返回 404 `The model 'openai.gpt-6.2-sol' does not exist`。
  - 用 `extra_body: {model: global...}` 覆盖模型名：第一次请求能成功，但拦截后的 follow-up 请求会丢掉 extra_body。
- **修复**：启动时把 `openai.<m>` 的条目复制到 `global.openai.<m>`（hook 文件里的修复 1），同时把 `api_base` 指到 Runtime 的 `/openai/v1`。

### 坑 2：搜索后的 follow-up 请求报重复参数，搜索调用漏回客户端

- **现象**：Codex 输出 `ERROR codex_core::tools::router: error=unsupported call: litellm_web_search`，然后说"搜索工具不可用"。LiteLLM 日志：
  `LiteLLM.AgenticHookError ... aresponses() got multiple values for keyword argument 'prompt_cache_key'`
- **根因**：Codex 请求带了 `prompt_cache_key`。`handler._build_responses_request_patch` 生成的 patch 在 `optional_params` 和 `kwargs` 里**都**放了这个参数，`llm_http_handler._execute_responses_agentic_plan` 调 `aresponses(**optional_params, **kwargs)` 时就冲突了。hook 的异常被吞掉，原始的 tool_call 直接返回给了客户端。curl 和 Claude 的测试不带这个参数，所以碰不到。
- **修复**：patch 生成后，把 kwargs 里和 optional_params 重复的 key 删掉（hook 文件里的修复 2）。
- **排查提示**：只要客户端看到 `litellm_web_search` 这个名字，就说明拦截失败了。去 LiteLLM 日志里 grep `AgenticHookError`。

## 代价与适用边界

- **费用**：每次搜索除了 InvokeWebSearch 的 $7/1000 次，还有一次额外的模型请求（搜索结果作为输入 token，通常几 K）。`max_agentic_loops` 限制单次请求里最多循环几轮。
- **延迟**：比不搜索多 2–4 秒（实测单轮 3.6–4.0 秒）。
- **流式**：拦截器会先把请求转成非流式处理，再伪装成流式返回，所以客户端要等搜索和 follow-up 都完成后才开始出字。
- **配额**：InvokeWebSearch 默认 10 TPS，全公司共用一个 LiteLLM 时要注意。
- **版本**：两处修复都是对 1.99.0 内部函数打的猴子补丁。升级 LiteLLM 后要复测 Codex 场景，上游修复后可以删掉。
- **Chat Completions 客户端**：只能用名为 `litellm_web_search` 的 function 工具，OpenAI 原生的 `web_search_options` 不支持。

## 验证清单

```bash
# 1) 搜索本身
curl -s $LITELLM/v1/search/agentcore-search -H "Authorization: Bearer $KEY" \
  -H 'Content-Type: application/json' -d '{"query":"AWS re:Invent 2026 dates","max_results":3}'

# 2) Responses + GPT
curl -s $LITELLM/v1/responses -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -d '{"model":"gpt-6.2-sol","input":"re:Invent 2026 首日发布了什么？给来源","tools":[{"type":"web_search"}]}'

# 3) Codex
codex exec --skip-git-repo-check "用 web search 查 xxx，给来源链接"
# 日志里不能有 AgenticHookError；Codex 输出里不能出现 unsupported call: litellm_web_search
```
