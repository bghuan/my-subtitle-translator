#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Google 翻译接口最小可用示例（Basic v2，按字符计费，免费 50 万字符/月）

用法：
  python google_translate.py --key AIza... --text "这把剑能卖多少钱？"
  python google_translate.py --key AIza... --text "hello" --source en --target my
  python google_translate.py --key AIza... --file 字幕.txt --target my
  python google_translate.py --free --text "别开枪"          # 非官方免费端点，仅供试
  加 --proxy http://127.0.0.1:7897                             # 大陆网络必须走代理

说明：
  缅语语言码 my；中文 zh-CN；英文 en。
  官方端点只按"输入字符"计费（每 100 万字符 20 美元，每月前 50 万字符免费）。
  本脚本只调用官方 v2 和可选的非官方 gtx 端点，不写死任何 key。
"""
import argparse
import json
import sys
import time

try:
    import requests
except ImportError:
    sys.exit("缺 requests：pip install requests")

V2 = "https://translation.googleapis.com/language/translate/v2"
GTX = "https://translate.googleapis.com/translate_a/single"


def official(text, source, target, key, proxy=None, timeout=15):
    """Basic v2：一个 key 就能用，q 也可以传数组做批量"""
    sess = requests.Session()
    if proxy:
        sess.proxies.update({"http": proxy, "https": proxy})
    payload = {"q": text, "source": source, "target": target, "format": "text"}
    t0 = time.perf_counter()
    r = sess.post(V2, params={"key": key}, json=payload, timeout=timeout)
    ms = (time.perf_counter() - t0) * 1000
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}: {r.text[:300]}")
    data = r.json()["data"]["translations"]
    if isinstance(text, list):
        out = [t["translatedText"] for t in data]
    else:
        out = data[0]["translatedText"]
    return out, ms, data


def gtx(text, source, target, proxy=None, timeout=15):
    """非官方免费端点：无需 key，但违反 ToS、有限流/封 IP 风险，只适合本地试"""
    sess = requests.Session()
    if proxy:
        sess.proxies.update({"http": proxy, "https": proxy})
    params = {"client": "gtx", "sl": source, "tl": target, "dt": "t", "q": text}
    t0 = time.perf_counter()
    r = sess.get(GTX, params=params, timeout=timeout)
    ms = (time.perf_counter() - t0) * 1000
    r.raise_for_status()
    j = r.json()
    out = "".join(seg[0] for seg in j[0] if seg and seg[0])
    return out, ms, j


def main():
    ap = argparse.ArgumentParser(description="Google 翻译接口示例")
    ap.add_argument("--key", help="Google Cloud Translation API key（Basic v2 用）")
    ap.add_argument("--text", help="要翻译的一句话；也可用 --file 读文件")
    ap.add_argument("--file", help="从文件读文本，按空行切成多句批量翻")
    ap.add_argument("--source", default="zh-CN", help="源语言，默认 zh-CN（缅甸语 my，英文 en）")
    ap.add_argument("--target", default="my", help="目标语言，默认 my")
    ap.add_argument("--proxy", help="如 http://127.0.0.1:7897；大陆网络访问 google 必须给")
    ap.add_argument("--free", action="store_true", help="用非官方免费端点（不要 key）")
    ap.add_argument("--show-raw", action="store_true", help="打印原始 JSON 便于看字段")
    a = ap.parse_args()

    if a.file:
        with open(a.file, encoding="utf-8") as f:
            texts = [s.strip() for s in f.read().split("\n\n") if s.strip()]
    elif a.text:
        texts = [a.text]
    else:
        ap.error("给 --text 或 --file")

    total_chars = sum(len(t) for t in texts)
    for t in texts:
        try:
            if a.free:
                out, ms, raw = gtx(t, a.source, a.target, a.proxy)
            else:
                if not a.key:
                    ap.error("官方接口需要 --key；只想试一下请加 --free")
                out, ms, raw = official(t, a.source, a.target, a.key, a.proxy)
        except Exception as e:
            print(f"[失败] {t}\n         {e}")
            continue
        print(f"[{a.source}→{a.target}] {t}")
        print(f"  → {out}   ({ms:.0f}ms)")
        if a.show_raw:
            print("  raw:", json.dumps(raw, ensure_ascii=False)[:400])

    print(f"\n本次共 {len(texts)} 句 / {total_chars} 字符"
          f"（官方价：免费额度内 0 元，超出约 {total_chars / 1e6 * 20:.4f} 美元）")


if __name__ == "__main__":
    main()
