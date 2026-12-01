# LiteLLM 服务端联网搜索：websearch_interception + AgentCore Gateway（含 Codex / GPT 实测与踩坑）

> 实测环境：LiteLLM v1.99.0（`ghcr.io/berriai/litellm:v1.99.0`，隔离测试容器）、Codex CLI 0.156.1、Claude haiku-4.5（Bedrock us-west-2）、gpt-6.1-sol / gpt-6.2-sol（bedrock_mantle，us-west-2 Runtime）、AgentCore Gateway（us-east-1，target `web-search`）。时间 2026-12。
>
> 相关：[AgentCore Web Search API + Codex 走 MCP](../aws-agentcore/agentcore-web-search-api-and-codex-mcp.md)（客户端 MCP 方案）

## 一句话结论

**在 LiteLLM 上打开 `websearch_interception` 回调，再配一个 `agentcore` search provider 指向 AgentCore Gateway 的 MCP 端点。之后客户端只要连 LiteLLM 就能联网搜索，不用配 MCP，也不用 AWS 凭证。** Claude Code、OpenAI SDK、Codex 都适用。

服务端要做好四件事：

1. 设两个环境变量：`AGENTCORE_SEARCH_TOOL_NAME`（Gateway 的工具名）和 `LITELLM_LOCAL_MODEL_COST_MAP=True`（GPT 才需要）。
2. GPT 模型 ID 带 `global.` 前缀，并在 model_info 里声明 Responses 能力。
3. 只有给 Codex 用时，才需要挂 [`hooks/websearch_mantle_fixes.py`](hooks/websearch_mantle_fixes.py)，修复 `prompt_cache_key` 重复参数的问题。
4. Claude 不需要第 1 条里的 `LITELLM_LOCAL_MODEL_COST_MAP`，也不需要第 2、3 条，但 `AGENTCORE_SEARCH_TOOL_NAME` 照样要设。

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
   │              └─► MCP tool <target名>___WebSearch → InvokeWebSearch
   │  ④ 把搜索结果作为 tool_result 拼回去，再请求模型一次（follow-up）
   ▼
模型给出最终回答 → LiteLLM 包装成对应 API 格式 → 客户端
```

打个比方：客户端以为自己在用"官方内置搜索"，实际上是 LiteLLM 这个"前台"截下了模型的"我要查一下"，替它去 AgentCore 查完，再把结果交回模型。客户端完全不知道 Gateway 的存在。

## 为什么用这个方案

| 对比 | 客户端 MCP（每台机器配 mcp-proxy-for-aws） | 服务端拦截（本文） |
|---|---|---|
| 客户端配置 | 每台机器都要装 mcp-proxy-for-aws，配 Gateway URL 和 AWS 凭证 | 只连 LiteLLM，Codex 加一行 `web_search = "live"` |
| 凭证 | 每个用户都要有 `bedrock-agentcore` 权限 | 只有 LiteLLM 的 IAM 角色需要 |
| 换搜索后端 | 每台机器都要改 | 只改 LiteLLM 一处 |
| 审计/计费 | 分散在各台机器上 | 都在 LiteLLM，可按 key/team 统计 |
| 客户端兼容 | 客户端要支持 MCP | 客户端用自己原生的 web_search 写法即可 |
| 代价 | — | 每次搜索多一次模型调用（一次搜索 = 2 次模型请求 + 1 次搜索） |

## 服务端配置

### 1. 环境变量（docker compose 的 `environment`）

```yaml
services:
  litellm:
    environment:
      # ...原有变量保持不变...
      AGENTCORE_GATEWAY_URL: "https://<gateway-id>.gateway.bedrock-agentcore.<region>.amazonaws.com/mcp"
      AGENTCORE_SEARCH_TOOL_NAME: "<target名>___WebSearch"   # 见坑 1
      LITELLM_LOCAL_MODEL_COST_MAP: "True"                   # GPT 走 Responses 需要，见坑 2
```

- `AGENTCORE_SEARCH_TOOL_NAME` **只能用环境变量设置**。写在 `search_tools.litellm_params.tool_name` 里会被直接忽略，也不报错，因为 search router 只会转发 `search_provider`、`api_key`、`api_base` 这三个字段。
- 改完环境变量要执行 `docker compose up -d litellm` 重建容器。`docker restart` 不会读新的环境变量。

### 2. config.yaml

```yaml
model_list:
  - model_name: claude-haiku-4
    litellm_params:
      model: bedrock/us.anthropic.claude-haiku-4-5-20251001-v1:0
      aws_region_name: us-west-2

  - model_name: gpt-6.1-aws
    litellm_params:
      model: bedrock_mantle/global.openai.gpt-6.1-sol        # 必须带 global.，见坑 3
      aws_region_name: us-west-2
      api_base: "https://bedrock-runtime.us-west-2.amazonaws.com/openai/v1"
      additional_drop_params: ["client_metadata"]           # Codex 会带这个字段
    model_info:                                            # 见坑 2
      mode: responses
      supported_endpoints: ["/v1/responses"]
      use_openai_responses_path: true

search_tools:
  - search_tool_name: agentcore-search
    litellm_params:
      search_provider: agentcore
      api_base: os.environ/AGENTCORE_GATEWAY_URL
      aws_region_name: us-east-1                   # Gateway 所在 region

litellm_settings:
  callbacks:
    - websearch_interception
    - websearch_mantle_fixes.websearch_mantle_fixes_instance   # 只有 Codex 需要（见坑 4）
  websearch_interception_params:
    enabled_providers: ["bedrock", "bedrock_mantle"]   # 不写 bedrock_mantle 的话，GPT 请求不会被拦截
    search_tool_name: agentcore-search
    max_agentic_loops: 5
```

如果在 LiteLLM UI 里添加 GPT 模型：
- Provider 选 Bedrock Mantle。没有这个选项也没关系，Custom 模型名里的 `bedrock_mantle/` 前缀能起同样的作用。
- Public Model Name 填 `gpt-6.1-aws`。
- LiteLLM Model Name 选 Custom，填 `bedrock_mantle/global.openai.gpt-6.1-sol`。
- API Base 填 `https://bedrock-runtime.us-west-2.amazonaws.com/openai/v1`，Region 填 `us-west-2`。
- **Model Info 一定要填**：`{"mode":"responses","supported_endpoints":["/v1/responses"],"use_openai_responses_path":true}`

其他要点：
- `agentcore` provider 走的是 **Gateway 的 MCP 端点**，不是直接调 `InvokeWebSearch` API。签名用 LiteLLM 所在机器的 AWS 凭证（SigV4，service 为 `bedrock-agentcore`）。EC2 上用实例 IAM Role 就行，不用另配。
- 启动日志里出现 `Proxy initialized with Search Tools: agentcore-search (agentcore)`，说明配置加载成功。
- 可以先用 `POST /v1/search/agentcore-search` 单独测试搜索，这一步不经过模型。

## 客户端写法与实测

| 接口 | 工具写法 | 结果 |
|---|---|---|
| `/v1/search/agentcore-search` | 直接搜 | ✅ 1.0s |
| `/v1/messages`（Claude Code） | `{"type":"web_search_20250305","name":"web_search"}` | ✅ 4.0s，返回 server_tool_use → web_search_tool_result → text |
| `/v1/responses`（Claude） | `{"type":"web_search"}` | ✅ 3.8s |
| `/v1/responses`（gpt-6.1-sol / gpt-6.2-sol） | `{"type":"web_search"}` | ✅ 2.7–4.1s，带来源链接 |
| `/chat/completions` | function 工具，名字叫 `litellm_web_search` | ✅ 3.6s |
| `/chat/completions` | `{"type":"web_search"}` | ❌ 不会被拦截 |
| `/chat/completions` | `web_search_options` | ❌ 400 UnsupportedParamsError |
| **Codex 0.156.1**（Responses） | `web_search = "live"` | ✅ 需要修复 hook（坑 4） |

拦截能识别哪些工具（源码在 `integrations/websearch_interception/tools.py`）：
- Responses：`type` 以 `web_search` 开头，或者名字叫 `litellm_web_search` 的 function 工具。
- Chat Completions：**只认**名字叫 `litellm_web_search` 的 function 工具。

### Codex 客户端配置（`~/.codex/config.toml`）

LiteLLM 配好以后，Codex 端**只需要连 LiteLLM**：

```toml
model_provider = "litellm"
model = "gpt-6.1-aws"        # 填 LiteLLM 上的 Public Model Name
web_search = "live"          # 用 MCP 方案时是 disabled，这里改成 live

[model_providers.litellm]
name = "LiteLLM"
base_url = "http://<litellm-host>:<port>/v1"
wire_api = "responses"       # 必须用 responses；用 chat 时 {"type":"web_search"} 不会被拦截

[model_providers.litellm.auth]
command = "/usr/bin/cat"
args = ["<key 文件路径>"]
```

从 MCP 方案迁移过来时要删掉两处：
- `[mcp_servers.agentcore-search]` 整段
- 原来的 `web_search = "disabled"`

如果两边都保留，会同时存在两套搜索。

注意事项：
- 给别人用时，每人只需要上面这几行配置，换成各自的 LiteLLM 地址和 key。不用装 mcp-proxy-for-aws，也不用开 IAM 权限。
- **LiteLLM 服务端配好之前不要改 Codex**，否则会连搜索都用不了。
- 想先试一下，可以用独立的配置目录：`CODEX_HOME=/tmp/codex-ws-home codex exec --skip-git-repo-check "..."`。

## 踩坑与修复（LiteLLM 1.99.0）

### 坑 1：Gateway 的工具名对不上，搜索悄悄失败

- **现象**：HTTP 返回 200，但模型回答"联网搜索失败，无法核实"。LiteLLM 日志里有：
  `AgentcoreException - AgentCore gateway MCP error: {'code': -32602, 'message': 'Unknown tool: web-search-tool___WebSearch'}`
- **根因**：Gateway 对外暴露的 MCP 工具名是 `<target名>___WebSearch`。LiteLLM 默认找的是 `web-search-tool___WebSearch`，这是 AWS 文档示例里的 target 名。我们的 target 叫 `web-search`，所以实际的工具名是 `web-search___WebSearch`。
- **修复（二选一）**：
  - **推荐**：在 LiteLLM 上设 `AGENTCORE_SEARCH_TOOL_NAME=web-search___WebSearch`。Gateway 不用动，零风险。
  - 把 Gateway target 改名为 `web-search-tool`：`update-gateway-target --name web-search-tool`，同时必须带上原来的 `--target-configuration`。这样会影响所有写死了旧工具名的 MCP 客户端和脚本。
- **查 target 名**：`aws bedrock-agentcore-control list-gateway-targets --gateway-identifier <gw-id> --query 'items[].name'`

### 坑 2：GPT 请求落到 `/chat/completions`，没走 Responses

- **现象**：调 `/v1/responses` 时，日志里实际请求的 URL 是 `.../openai/v1/chat/completions`，报 401 `Credential should be scoped to a valid region`。
- **根因**：`llms/bedrock_mantle/common_utils.py` 里的 `mantle_supports_responses()` 只看 `litellm.model_cost["bedrock_mantle/<model>"]` 的 `supported_endpoints` 或 `mode`。内置价格表里没有 `global.openai.*` 的条目，查不到就当作只支持 chat。
- **修复**：在 deployment 的 `model_info` 里声明 `mode: responses`、`supported_endpoints: ["/v1/responses"]`、`use_openai_responses_path: true`。Router 会把这些写到 `bedrock_mantle/<model>` 这个 key 上。**同时一定要设 `LITELLM_LOCAL_MODEL_COST_MAP=True`。**
- **实测**：
  - 不设 `LITELLM_LOCAL_MODEL_COST_MAP`：`/v1/model/info` 显示的配置正确，但请求仍然落到 chat/completions。推测是启动后远程价格表刷新覆盖了注册的条目，根因还没核实。
  - 设了以后正常走 `/openai/v1/responses`。
- **代价**：LiteLLM 不再从网上拉最新价格表，只用镜像自带的。新模型的费用统计可能不准，但不影响调用。
- **早期结论更正**：之前认为"model_info 声明无效，必须在 hook 里把 model_cost 复制一份给 `global.` 前缀"。真正的问题其实是远程价格表的刷新。复制条目的办法也能绕过去，但不再需要。

### 坑 3：GPT 模型 ID 不带 `global.`

- `bedrock_mantle/openai.gpt-6.1-sol` → 400 `Invocation of model ID openai.gpt-6.1-sol with on-demand throughput isn't supported`
- `bedrock_mantle/openai.gpt-6.2-sol` → 404 `The model 'openai.gpt-6.2-sol' does not exist`
- 这两个模型在 Runtime `/openai/v1` 上都只能用跨区域推理配置文件（inference profile），所以必须写 `global.openai.<model>`。
- 也不要用 `extra_body: {model: ...}` 覆盖模型名：拦截器发 follow-up 请求时会丢掉 extra_body。

### 坑 4：Codex 搜索后的 follow-up 请求报重复参数，搜索调用漏回客户端

- **现象**：Codex 输出 `ERROR codex_core::tools::router: error=unsupported call: litellm_web_search`，接着说"搜索工具不可用"。LiteLLM 日志：
  `LiteLLM.AgenticHookError ... aresponses() got multiple values for keyword argument 'prompt_cache_key'`
- **一句话结论**：这是 **LiteLLM 的 bug**，Codex 和 AgentCore 都没问题。官方 issue 是 [#38022](https://github.com/BerriAI/litellm/issues/38022)（v1.95.0 和 v1.96.2 均可复现），**从 v1.104.0 起修复**（2026-10-03 发布），v1.99.x 到 v1.103.x 都还有这个问题。
- **原理**：拦截器替模型做完搜索后，要再发一次 follow-up 请求，把搜索结果交回模型。follow-up 的参数由两份字典拼成：

  ```python
  litellm.aresponses(model=..., input=..., **optional_params, **kwargs)
  ```

  | 字典 | 来源 | 为什么会含 `prompt_cache_key` |
  |---|---|---|
  | `optional_params` | 用 `ResponsesAPIOptionalRequestParams` 白名单筛出的正式参数 | 白名单里本来就有这个字段 |
  | `kwargs` | `dict(litellm_params)`，其余透传参数 | `GenericLiteLLMParams` 设置了 `extra="allow"`，请求字段原样照收 |

  拼参数的两处代码是 websearch handler 的 `_build_responses_request_patch` 和框架层 `llm_http_handler._execute_responses_agentic_plan`。它们只从 kwargs 里去掉了 `litellm_logging_obj`、`acompletion` 等内部字段，**没有去掉已经出现在 optional_params 里的 key**。所以同一个 key 会传两次，Python 直接抛 `TypeError`。agentic hook 吞掉这个异常后，第一轮模型返回的 `litellm_web_search` 调用被原样发给客户端，Codex 不认识这个工具，就报 unsupported call。此时搜索其实已经成功，只是结果没有交回模型。
- **为什么只有 Codex 中招**：Codex 每个请求都带 `prompt_cache_key`，用来固定 prompt cache 路由。curl 和 Claude 的测试请求不带这个字段，所以碰不到。
- **不只 `prompt_cache_key` 会撞**：`ResponsesAPIOptionalRequestParams` 里有 8 个字段不在 `responses()` 的显式参数里，只能经 `**kwargs` 传入，因此都可能撞车：`prompt_cache_key`、`prompt_cache_retention`、`prompt_cache_options`、`max_tool_calls`、`context_management`、`stream_options`、`top_logprobs`、`partial_images`。这是在 v1.99.0 镜像里用 `inspect.signature` 对比 TypedDict 得出的。
- **本地复现**：在 v1.99.0 镜像里用 mock 的 `aresponses` 直接调 `_execute_responses_agentic_plan`。patch 的 kwargs 带 `prompt_cache_key` 时抛同样的 TypeError，不带时正常。
- **上游怎么修的**：
  - PR [#41560](https://github.com/BerriAI/litellm/pull/41560)（2026-09-21 合并）：Responses follow-up 不再重复传参。PR 描述里举的例子正是 Codex 每次请求都带 `prompt_cache_key`。
  - PR [#42307](https://github.com/BerriAI/litellm/pull/42307)（2026-09-22 合并）：新增 `litellm_core_utils/agentic_followup_kwargs.py::build_agentic_followup_kwargs`，Responses、Chat、Messages 三条 follow-up 路径都改由它拼参数。已作为请求参数传出的 key，以及 `model`、`input`、`messages`，都不会再出现在 kwargs 里。
  - 用 `git tag --contains` 查过，这两个 commit 都不在 v1.99.0–v1.99.4 和 v1.103.0 里，最早包含它们的是 v1.104.0。
- **同类问题**：官方之前修过好几次同类问题，都是哪里报错补哪里，比如 [#38828](https://github.com/BerriAI/litellm/issues/38828)（`aws_region_name` 重复）、[#26163](https://github.com/BerriAI/litellm/issues/26163) 和 [#24856](https://github.com/BerriAI/litellm/issues/24856)（Claude Code 的 `context_management`、`output_config` 重复）。直到 #42307 才统一收口。
- **修复**：挂上 [`hooks/websearch_mantle_fixes.py`](hooks/websearch_mantle_fixes.py)。它在 follow-up 参数生成后，把 kwargs 里和 optional_params 重复的 key 删掉，思路和官方 #42307 一致，只是官方做在框架层。补丁只挂在 LiteLLM 上，Codex 端不用改。
- **适用边界**：LiteLLM < v1.104.0 必须挂这个补丁；升到 ≥ v1.104.0 后可以删掉，删之前要用 Codex 复测一次 web search。
- **排查提示**：客户端只要看到 `litellm_web_search` 这个名字，就说明拦截失败了。去 LiteLLM 日志里 grep `AgenticHookError`。

## 代价与适用边界

- **费用**：每次搜索有两部分成本：InvokeWebSearch 收 $7/1000 次，另外还要多一次模型请求（搜索结果作为输入，通常几千 token）。要不要搜、搜几次由模型决定，单次请求最多循环 `max_agentic_loops` 轮。
- **延迟**：比不搜索多 2–4 秒（实测单轮 2.7–4.1 秒）。
- **流式**：拦截器会先按非流式处理完，再伪装成流式返回，所以客户端要等搜索和 follow-up 都完成后才开始出字。
- **配额**：InvokeWebSearch 默认 10 TPS。所有用户共用一个 LiteLLM 出口，人多时可能需要申请提额。
- **版本**：坑 2 的环境变量依赖 1.99.0 的内部行为。坑 4 的补丁在 v1.104.0 起不再需要（上游 #41560/#42307 已修复）。升级 LiteLLM 后要复测 GPT 和 Codex 场景。
- **Chat Completions 客户端**：只能用名为 `litellm_web_search` 的 function 工具，不支持 OpenAI 原生的 `web_search_options`。

## 验证清单

```bash
# 1) 只测搜索（不经过模型）
curl -s $LITELLM/v1/search/agentcore-search -H "Authorization: Bearer $KEY" \
  -H 'Content-Type: application/json' -d '{"query":"AWS re:Invent 2026 dates","max_results":3}'

# 2) Responses + GPT
curl -s $LITELLM/v1/responses -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -d '{"model":"gpt-6.1-aws","input":"re:Invent 2026 首日发布了什么？给来源","tools":[{"type":"web_search"}]}'
# 回答里带真实来源链接才算成功；回答"搜索失败"说明工具名不对（坑 1）

# 3) Codex
codex exec --skip-git-repo-check "用 web search 查 xxx，给来源链接"

# 日志检查：以下都不应出现
docker logs <litellm容器> 2>&1 | grep -E "AgenticHookError|Unknown tool|/chat/completions"
```
