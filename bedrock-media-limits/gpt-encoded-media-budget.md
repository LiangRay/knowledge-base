# Bedrock 上 GPT 的图片输入限制："encoded media budget" 400 报错解读（含实测阈值和规避方法）

> 实测时间：2026-12｜模型：`global.openai.gpt-6.1-sol`（us-west-2）｜接口：Bedrock Runtime OpenAI 兼容层 `/openai/v1/responses`
> 相关 issue：[openai/codex#54934](https://github.com/openai/codex/issues/54934)
> 说明：**实测**是本次跑出来的数字；**推断**是根据现象反推的结论，官方文档没有写。给客户做承诺前，请用自己的图片再测一遍。

---

## 一句话结论

**每个请求里，所有图片在服务端"解码再重新编码"之后的总体积不能超过约 60 MiB。** 超过就返回 400 `media inputs exceed the (remaining) encoded media budget after processing`。

这个额度按**像素数和画面复杂度**计算。上传前文件压得多小、`detail` 参数设成什么，都不影响。重试或 fallback 到同一个模型也没用，只能减少图片或缩小图片。

---

## 1. 报错长什么样

```json
HTTP 400
{"error":{"message":"media inputs exceed the remaining encoded media budget after processing",
          "type":"invalid_request_error","param":null,"code":"validation_error"}}
```

已知有三种文案：

| 文案 | 来源 |
|---|---|
| `media inputs exceed the remaining encoded media budget after processing` | 本次实测 |
| `media inputs exceed the encoded media budget after processing`（没有 remaining） | 本次实测（什么条件下出现这一版还没查明） |
| `... 61 MiB after processing ... above the 60 MiB ...` | codex#54934 |

**典型场景**：Codex 或其他 Computer-Use Agent 连续截了几张 Retina 屏幕截图。issue 里的例子是 3 张约 3.2 MiB 的 JPEG，加起来就超了额度。

Codex 会把这个 400 归类为 `other`，**不会触发 compaction（上下文压缩）**。结果每发一次请求就报一次错，会话卡死。

---

## 2. 原理：额度算的是"处理后"的体积，不是你上传的文件

打个比方：你寄的是一箱**真空压缩袋**，海关把袋子全部拆开，按**蓬松后的体积**收费。

上传的 JPEG 压得再小，服务端都会先解码，再按自己的格式重新编码。额度看的是重新编码后的大小。

推断的计量方式：

```
处理后体积 ≈ 宽 × 高 × 3 字节(RGB) × 4/3(base64)        ← 对噪声图 / 高细节图成立
```

用这个公式算二分测试的临界点，结果正好卡在 60 MiB：

| 3 张噪声 JPEG（q20） | 文件实际总大小 | 按公式估算 | 结果 |
|---|---|---|---|
| 2240² | 5.80 MiB | 57.4 MiB | ✅ OK（17,655 tokens） |
| 2270² | — | 59.0 MiB | ✅ OK（18,162 tokens） |
| 2290² | 6.11 MiB | 60.0 MiB | ❌ media budget |
| 2600²（q2 高质量） | 20.59 MiB | — | ❌ media budget（首次复现） |

**结论：文件只有 6 MiB 也会超额，因为算的是"蓬松后"的体积。**

### 支持这个推断的对照组

| 测试 | 结果 | 说明 |
|---|---|---|
| 1500² 噪声图 ×7，分别用 q2（16 MiB）和 q20（6 MiB）压缩 | 都失败 | 文件大小差了接近 3 倍，结果一样，说明**跟压缩率无关** |
| 1500² q20 ×6 / ×8 | 6 张 OK，8 张失败 | 6×1500²×4 = 51.5 MiB，8 张 = 68.7 MiB |
| 2000² q20 ×3 / ×4 | 3 张 OK，4 张失败 | 45.8 MiB vs 61.0 MiB |
| 1000² q20 ×20 | 失败 | 76.3 MiB |
| 3000² **纯色** JPEG ×5（总共 0.25 MiB） | ✅ OK（53,032 tokens） | 像素数达到 4500 万，但纯色图重新编码后很小，**说明还和画面复杂度有关** |
| `detail=original` 和不传 detail 对比 | 结果相同 | detail 只影响 token 数，不影响这项额度 |

> 纯色图能放进更多像素，说明服务端重新编码时用了压缩，可能是 PNG 或无损格式（推断）。所以噪声图是最坏情况。真实截图介于纯色和噪声之间，**按最坏情况做预算最安全**。

---

## 3. 同一接口上还有哪些限制（容易混淆）

这次实测共发现 5 道独立的限制，各自报的错不一样：

| 限制 | 阈值（实测） | 报错 | 说明 |
|---|---|---|---|
| **媒体额度** | 处理后约 **60 MiB** | `media inputs exceed the ... encoded media budget` | 本文主角 |
| 请求体总大小 | 约 **32 MB**（31.40 通过 / 32.02 失败） | `Input is too long.` | 图片和文本合计；拆成多轮对话也一样算 |
| 单张图片 | 约 18.5–20 MB | `Malformed input request...` | |
| 图片张数 | ≤ **100**（256² 小图实测：100 张 OK，101 张失败；把 110 张拆到 11 轮对话里也算总数，同样失败） | `Request contains 110 image inputs but this model supports at most 100.` | Converse 通道报 `The provided request is not valid` |
| 上下文长度 | 100 张 4000² 图约 120 万 tokens | `context_length_exceeded` | 服务端会先缩图：4000² 和 8000² 都约 12k tokens/张 |

各通道的差异：

| 通道 | 表现 |
|---|---|
| Runtime `/openai/v1/responses` | 报错最清楚（上表就是在这个通道测的） |
| Runtime Converse | 报错笼统，只说 `The provided request is not valid`；`inputTokens` 一直显示 2，没参考价值 |
| bedrock-mantle（`openai.gpt-6.1-sol`） | 更严：18.5 MB 就报 `request_too_large`；data URL 形式的图片有反序列化问题 |
| LiteLLM（转发到 Runtime） | 媒体额度的报错原样返回，类型是 `BadRequestError`；但 `Input is too long.` 会被识别成 `ContextWindowExceededError`，**可能误触发 `context_window_fallbacks`** |

作为对比，Converse API 文档里写的 Claude 限制是：最多 20 张图，每张 ≤3.75 MB、≤8000×8000 px；最多 5 个文档，每个 ≤4.5 MB。

---

## 4. 为什么重试 / fallback 没用

- 这是**每个请求独立判断**的硬性校验，跟速率和容量无关。请求内容不变，重发多少次都是同一个 400。
- Fallback 到**同一个模型的其他区域或供应商**，限制同样存在。
- Agent 的对话历史只增不减，截图越积越多。**唯一的解决办法是减少当前请求里的图片**：删掉旧图、缩小图片，或者压缩上下文。

---

## 5. 规避方法（建议从上往下做）

| # | 做法 | 放在哪一层 | 效果 |
|---|---|---|---|
| 1 | **控制每个请求的图片总像素**：建议 ≤ 约 1500 万（留出余量；理论上限约 1600 万） | 客户端 | 2560×1600 截图约 410 万像素，细节多的截图**每个请求约 3 张** |
| 2 | **只保留最近 1–2 张截图**，更早的换成文字占位，如 `[screenshot omitted]` | Agent 框架 | 根本解决截图越积越多的问题 |
| 3 | **发送前缩图**：长边缩到 1568–2000 px | 客户端 | 反正服务端也会缩，提前缩不损失 token 精度 |
| 4 | **网关兜底**：把这个 400 改写成 `context_length_exceeded` | LiteLLM hook | 让 Codex 自动触发 compaction 恢复会话（issue 作者已在模拟环境验证过） |

快速估算（按最坏情况，即噪声图）：

```
每张图占用 ≈ 宽 × 高 × 4 字节
请求内所有图相加 < 60 MiB（约 62.9M 字节）
```

| 常见尺寸 | 每张占用（最坏情况） | 每个请求最多几张 |
|---|---|---|
| 1920×1080 | 7.9 MiB | 7 |
| 2560×1600 | 15.6 MiB | 3 |
| 2880×1800（MacBook Retina） | 19.8 MiB | 3 |
| 3840×2160（4K） | 31.6 MiB | 1 |
| 缩到 1568×980 | 5.9 MiB | 10 |

> 真实截图中大片纯色较多，实际能放的张数通常比上表多。但上表是可以保证的下限。

---

## 6. 适用边界 / 还没验证的部分

### Claude 对照实测（同一组噪声 JPEG，走 Converse）

| 模型 | 图片 | 按公式估算 | 结果 |
|---|---|---|---|
| gpt-6.1（Converse） | 3×2270² | 59.0 MiB | ✅ OK |
| gpt-6.1（Converse） | 3×2290² | 60.0 MiB | ❌ `The provided request is not valid`（**阈值与 Responses 接口完全一致**） |
| Claude Sonnet 5.5 | 3×2290² | 60.0 MiB | ✅ OK（14,306 tokens） |
| Claude Opus 5.5 | 6×2290² | 120 MiB | ✅ OK（28,598 tokens） |
| Claude Sonnet 5.5 | 10×2400² | 220 MiB | ✅ OK（47,654 tokens） |
| Claude Sonnet 5.5 | 13×2400²（文件 28.9 MiB） | 286 MiB | ❌ `Input is too long for requested model.`（**请求体大小限制**，不是媒体额度） |

结论：
- **60 MiB 是 GPT 这一侧的限制**：换成 Converse 接口，阈值完全不变，只是报错变得笼统。
- **Claude 没有这项额度**：先撞上的是请求体大小限制，看上传的文件字节数，跟像素无关。

- ✅ 已验证：`gpt-6.1`（Responses + Converse）、Claude Sonnet 5.5 / Opus 5.5（Converse）、JPEG 和 PNG 图片。
- ❓ 还没验证：
  - gpt-6.2 是否有同样的额度；
  - PDF（`input_file`）是否也计入这项额度；
  - 两种文案（带不带 `remaining`）分别在什么条件下出现。
- ❓ "解码后无损重新编码，再按 base64 计量"是根据数据**反推出来的**，官方没有确认。60 MiB 这个数字与 issue 中的报错文案一致，可信度比较高。

---

## 7. 复现脚本

脚本在 [`scripts/`](scripts/) 目录下，零依赖，只需要 boto3。用默认凭证链做 SigV4 签名，不需要 API Key：

```bash
cd bedrock-media-limits/scripts
# 生成噪声 JPEG（需要 ffmpeg）
for s in 2270 2290; do
  ffmpeg -loglevel error -f lavfi -i "nullsrc=s=${s}x${s},geq=random(1)*255:128+random(2)*127:random(3)*255" \
         -frames:v 1 -q:v 20 nq_$s.jpg
done
python3 probe.py files nq_2270.jpg nq_2270.jpg nq_2270.jpg   # 预期 OK
python3 probe.py files nq_2290.jpg nq_2290.jpg nq_2290.jpg   # 预期 400 media budget
python3 probe.py solid 5 3000x3000                            # 纯色大图，预期 OK
```

环境变量 `MODEL` / `AWS_REGION` / `DETAIL` 可以切换模型、区域和 detail 参数。完整跑一轮二分测试大约消耗几十万输入 tokens。
