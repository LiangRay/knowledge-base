"""探测 Bedrock Runtime OpenAI 兼容层（Responses API）的请求体大小上限。

做法：发 N 张随机噪声 PNG（不可压缩，体积可精确控制），只改边长，看请求体
多大时从 OK 变成 400 `Input is too long.`。

认证：SigV4（默认凭证链），不需要 API Key。
环境变量：AWS_REGION（默认 us-west-2）、MODEL（默认 global.openai.gpt-6.1-sol）

用法：
  python3 body_limit.py 100 282     # 100 张 282² → 约 31.87 MB，预期 OK
  python3 body_limit.py 100 283     # 100 张 283² → 约 32.10 MB，预期 400
"""
import base64, json, os, sys, time, urllib.error, urllib.request

import boto3
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from png import png  # noqa: E402

REGION = os.environ.get('AWS_REGION', 'us-west-2')
MODEL = os.environ.get('MODEL', 'global.openai.gpt-6.1-sol')
URL = f'https://bedrock-runtime.{REGION}.amazonaws.com/openai/v1/responses'

n, side = int(sys.argv[1]), int(sys.argv[2])
content = [{'type': 'input_text', 'text': 'How many images? Reply with a number only.'}]
for i in range(n):
    content.append({'type': 'input_image',
                    'image_url': 'data:image/png;base64,' + base64.b64encode(png(side, side, i)).decode()})
body = json.dumps({'model': MODEL, 'input': [{'role': 'user', 'content': content}],
                   'max_output_tokens': 50, 'reasoning': {'effort': 'low'}}).encode()

req = AWSRequest(method='POST', url=URL, data=body, headers={'Content-Type': 'application/json'})
SigV4Auth(boto3.Session().get_credentials(), 'bedrock', REGION).add_auth(req)
tag = f'n={n} side={side} body={len(body)/1e6:.2f}MB ({len(body)/2**20:.2f}MiB)'
t = time.time()
try:
    r = urllib.request.urlopen(urllib.request.Request(URL, data=body, headers=dict(req.headers), method='POST'), timeout=300)
    d = json.load(r)
    print(tag, f"OK {time.time()-t:.1f}s input_tokens={d.get('usage', {}).get('input_tokens')}")
except urllib.error.HTTPError as e:
    print(tag, f'HTTP{e.code} {time.time()-t:.1f}s {e.read().decode()[:300]}')
