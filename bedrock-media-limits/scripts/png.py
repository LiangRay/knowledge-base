"""零依赖生成随机噪声 PNG（几乎不可压缩，用来精确控制文件体积）。"""
import random
import struct
import zlib


def png(w, h, seed=0):
    r = random.Random(seed)
    raw = b''.join(b'\x00' + r.randbytes(w * 3) for _ in range(h))

    def ch(t, d):
        return struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d) & 0xffffffff)

    return (b'\x89PNG\r\n\x1a\n'
            + ch(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0))
            + ch(b'IDAT', zlib.compress(raw, 1))
            + ch(b'IEND', b''))
