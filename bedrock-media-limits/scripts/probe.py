"""探测 Bedrock Runtime OpenAI 兼容层（Responses API）对图片输入的各类限制。

认证：SigV4（使用本机 IAM 角色 / 默认凭证链），不需要 API Key。
环境变量：
  AWS_REGION   默认 us-west-2
  MODEL        默认 global.openai.gpt-6.1-sol（Runtime 需带 global. 前缀）
  DETAIL       可选，给 input_image 加 detail 字段（如 original）

用法：
  python3 probe.py files a.jpg a.jpg a.jpg     # 发送指定 JPEG 文件（可重复）
  python3 probe.py solid 3 3000x3000           # N 张纯色 PNG（文件小、像素大）
  python3 probe.py single 2150 2250            # 单张随机噪声 PNG，逐个边长测试
  python3 probe.py mix 7 1000 2.0              # N 张噪声图 + K MB 文本
  python3 probe.py turns 30 520 30             # N 张图分散到 T 轮对话（模拟 Agent 历史）

生成噪声 JPEG（处理后几乎不可压缩，最贴近真实截图/照片的最坏情况）：
  ffmpeg -f lavfi -i "nullsrc=s=2290x2290,geq=random(1)*255:128+random(2)*127:random(3)*255" \
         -frames:v 1 -q:v 20 nq_2290.jpg
"""
import base64
import json
import os
import struct
import sys
import time
import urllib.error
import urllib.request
import zlib

import boto3
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest

from png import png

REGION = os.environ.get('AWS_REGION', 'us-west-2')
MODEL = os.environ.get('MODEL', 'global.openai.gpt-6.1-sol')
DETAIL = os.environ.get('DETAIL')
URL = f'https://bedrock-runtime.{REGION}.amazonaws.com/openai/v1/responses'
cred = boto3.Session().get_credentials().get_frozen_credentials()


def call(inp):
    body = json.dumps({'model': MODEL, 'input': inp, 'max_output_tokens': 200,
                       'reasoning': {'effort': 'low'}}).encode()
    req = AWSRequest(method='POST', url=URL, data=body, headers={'Content-Type': 'application/json'})
    SigV4Auth(cred, 'bedrock', REGION).add_auth(req)
    r = urllib.request.Request(URL, data=body, headers=dict(req.headers), method='POST')
    t = time.time()
    try:
        d = json.loads(urllib.request.urlopen(r, timeout=300).read())
        return f"OK {time.time()-t:.1f}s tok={d.get('usage', {}).get('input_tokens')}"
    except urllib.error.HTTPError as e:
        return f"HTTP{e.code} {time.time()-t:.1f}s {e.read().decode()[:400]}"


def img(b, mime='image/png'):
    d = {'type': 'input_image', 'image_url': f'data:{mime};base64,' + base64.b64encode(b).decode()}
    if DETAIL:
        d['detail'] = DETAIL
    return d


def solid(w, h, k):
    raw = (b'\x00' + bytes([k * 40 % 256, k * 70 % 256, 90]) * w) * h

    def ch(t, d):
        return struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d) & 0xffffffff)

    return (b'\x89PNG\r\n\x1a\n' + ch(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0))
            + ch(b'IDAT', zlib.compress(raw, 9)) + ch(b'IEND', b''))


def user(content, text='how many images? number only'):
    return [{'role': 'user', 'content': content + [{'type': 'input_text', 'text': text}]}]


mode = sys.argv[1]
if mode == 'files':
    bs = [open(f, 'rb').read() for f in sys.argv[2:]]
    sz = sum(map(len, bs))
    print(f"files n={len(bs)} file={sz/2**20:.2f}MiB b64={sz*4/3/1e6:.2f}MB",
          call(user([img(b, 'image/jpeg') for b in bs])))
elif mode == 'solid':
    n = int(sys.argv[2]); w, h = map(int, sys.argv[3].split('x'))
    imgs = [solid(w, h, i) for i in range(n)]
    print(f"solid n={n} {w}x{h} file={sum(map(len, imgs))/1e6:.2f}MB rgb={n*w*h*3/2**20:.1f}MiB",
          call(user([img(b) for b in imgs])))
elif mode == 'single':
    for s in map(int, sys.argv[2:]):
        b = png(s, s, 0)
        print(f"single side={s} b64={len(b)*4/3/1e6:.2f}MB", call(user([img(b)], 'Describe in 3 words.')))
elif mode == 'mix':
    n, s = map(int, sys.argv[2:4]); k = float(sys.argv[4])
    imgs = [png(s, s, i) for i in range(n)]
    txt = ('lorem ipsum ' * int(k * 1e6 / 12))[:int(k * 1e6)]
    print(f"mix n={n} side={s} b64={sum(map(len, imgs))*4/3/1e6:.2f}MB text={k}MB",
          call(user([img(b) for b in imgs], txt + ' how many images?')))
elif mode == 'turns':
    n, s, T = map(int, sys.argv[2:5])
    imgs = [png(s, s, i) for i in range(n)]
    per = n // T; inp = []
    for t in range(T):
        inp.append({'role': 'user', 'content': [img(b) for b in imgs[t*per:(t+1)*per]]
                    + [{'type': 'input_text', 'text': f'step {t}'}]})
        if t < T - 1:
            inp.append({'role': 'assistant', 'content': [{'type': 'output_text', 'text': f'ok {t}'}]})
    print(f"turns n={n} side={s} T={T} b64={sum(map(len, imgs))*4/3/1e6:.2f}MB", call(inp))
