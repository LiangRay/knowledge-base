"""
LiteLLM 1.99.0 websearch_interception 修复 hook（Codex / Responses 场景）

用法（config.yaml）：
  litellm_settings:
    callbacks: ["websearch_interception", "websearch_mantle_fixes.websearch_mantle_fixes_instance"]

本模块在 import 时打补丁。instance 本身什么都不做，只是为了让 LiteLLM 加载这个文件。

修复：websearch 的 follow-up 请求报 "got multiple values for keyword argument 'prompt_cache_key'"
  Codex 的请求带 prompt_cache_key。_build_responses_request_patch 生成 follow-up 请求参数时，
  把它同时放进了 optional_params 和 kwargs，导致 aresponses() 重复传参。hook 的异常被吞掉后，
  litellm_web_search 调用会原样漏回客户端（Codex 显示 unsupported call: litellm_web_search）。
  这里在参数生成后，把 kwargs 中与 optional_params 重复的 key 删掉。
  上游：issue BerriAI/litellm#38022，PR #41560 / #42307 修复，LiteLLM >= v1.104.0 不再需要本补丁。

可选的兜底补丁（默认关闭）：给 global.openai.* 补 model_cost 条目
  首选做法是在 deployment 的 model_info 里声明 mode/supported_endpoints/use_openai_responses_path，
  并设置环境变量 LITELLM_LOCAL_MODEL_COST_MAP=True。这样已经足够，不需要本补丁。
  只有在不能设置这个环境变量时，才把模型名加进 GLOBAL_ALIAS_MODELS。

升级 LiteLLM 后请复测；上游修复后可删除本文件。
"""
import litellm
from litellm.integrations.custom_logger import CustomLogger

# ---- 可选的兜底补丁：global. 前缀模型补 model_cost（默认关闭）----
GLOBAL_ALIAS_MODELS: tuple[str, ...] = ()  # 例如 ("gpt-6.2-sol",)

for _m in GLOBAL_ALIAS_MODELS:
    _src = litellm.model_cost.get(f"bedrock_mantle/openai.{_m}")
    if _src:
        litellm.model_cost.setdefault(f"bedrock_mantle/global.openai.{_m}", dict(_src))

# ---- 修复：删掉 follow-up 请求中 kwargs 与 optional_params 重复的 key ----
from litellm.integrations.websearch_interception.handler import (  # noqa: E402
    WebSearchInterceptionLogger as _WSI,
)

if not getattr(_WSI, "_kb_dedupe_patched", False):
    _orig_build = _WSI._build_responses_request_patch

    async def _patched_build(self, *args, **kwargs):
        patch = await _orig_build(self, *args, **kwargs)
        op = kwargs.get("optional_params") or {}
        for k in list(patch.kwargs.keys()):
            if k in op or k in patch.optional_params:
                patch.kwargs.pop(k, None)
        return patch

    _WSI._build_responses_request_patch = _patched_build
    _WSI._kb_dedupe_patched = True


class WebSearchMantleFixes(CustomLogger):
    pass


websearch_mantle_fixes_instance = WebSearchMantleFixes()
