"""
LiteLLM 1.99.0 websearch_interception + bedrock_mantle(GPT) 两处修复（测试验证版）

用法（config.yaml）：
  litellm_settings:
    callbacks: ["websearch_interception", "websearch_mantle_fixes.websearch_mantle_fixes_instance"]

本模块在 import 时打补丁，instance 本身不做任何事，只是让 LiteLLM 加载这个文件。

修复 1：global.openai.* 模型落到 chat/completions
  mantle_supports_responses() 只查 litellm.model_cost["bedrock_mantle/<model>"]，
  内置表只有 openai.gpt-x，没有 global.openai.gpt-x → 返回 False → 走 chat 模拟。
  这里把 openai.<m> 的条目复制一份到 global.openai.<m>。

修复 2：websearch 后续请求报 "got multiple values for keyword argument 'prompt_cache_key'"
  Codex 请求带 prompt_cache_key；_build_responses_request_patch 生成的 patch
  同时在 optional_params 和 kwargs 里带了它 → aresponses() 重复传参 → hook 异常被吞，
  litellm_web_search 调用漏回客户端（Codex 显示 unsupported call: litellm_web_search）。
  这里在 patch 生成后把与 optional_params 重复的 key 从 kwargs 中删掉。

升级 LiteLLM 后请复测；上游修复后可删除本文件。
"""
import litellm
from litellm.integrations.custom_logger import CustomLogger

# ---- 修复 1：global. 前缀模型补 model_cost ----
GLOBAL_ALIAS_MODELS = ("gpt-6.2-sol",)  # 按需追加

for _m in GLOBAL_ALIAS_MODELS:
    _src = litellm.model_cost.get(f"bedrock_mantle/openai.{_m}")
    if _src:
        litellm.model_cost.setdefault(f"bedrock_mantle/global.openai.{_m}", dict(_src))

# ---- 修复 2：去掉 follow-up kwargs 与 optional_params 的重复 key ----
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
