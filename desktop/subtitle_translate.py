# -*- coding: utf-8 -*-
"""
实时字幕翻译浮窗（中/英 → 缅语），Windows 桌面版

流程：框选屏幕区域 → 定时抓屏 → RapidOCR 识别 → 阿里百炼 qwen-mt 翻译
      → Edge TTS 缅语朗读（可选）→ 逐像素 alpha 浮窗叠加显示

要点：
  * 字幕条始终置顶、无背景（文字本身抗锯齿、边缘平滑），整块可拖动
  * 中英双语字幕优先用英文原文翻译（OCR 对英文更准）
  * 本地 SQLite 翻译记忆库，整句完全一致才复用
  * 亮底自动切黑字，暗底自动白字
  * 同目录 config.json 放 api_key（仓库不含任何密钥）

启动：python subtitle_translate.py
自检：设置环境变量 ZHMY_SELFTEST=1（链路自检）/ ZHMY_TTS_TEST=1（配音自检）
依赖：pillow numpy mss rapidocr-onnxruntime dashscope(可选) edge-tts miniaudio
"""

import asyncio
import ctypes
import ctypes.wintypes as wt
import difflib
import hashlib
import json
import os
import queue
import sqlite3
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk
import urllib.error
import urllib.request

import numpy as np
from PIL import Image
from rapidocr_onnxruntime import RapidOCR

HERE = (os.path.dirname(sys.executable) if getattr(sys, "frozen", False)
        else os.path.dirname(os.path.abspath(__file__)))
CFG_PATH = os.path.join(HERE, "subtitle_config.json")
MAIN_CFG = os.path.join(HERE, "config.json")

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

GW_HWND = ctypes.windll.user32.GetAncestor
GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000

DEFAULTS = {
    "region": None,            # [x, y, w, h]
    "display": None,           # [x, y, w, h]；为空 = 自动跟随原字幕位置
    "font_size": 26,           # 固定字号，不随文字长短缩放
    "alpha": 0.0,              # 底板不透明度：0 = 完全没有底板，只留字（文字是逐像素 alpha，边缘平滑）
    "text_color_auto": True,   # 按原画面明暗自动选字色：亮底用黑字，暗底用白字
    "bright_lum": 150,         # 画面平均亮度高于此 → 黑字
    "dark_lum": 110,           # 低于此 → 白字（中间区间保持上一次的颜色，防抖动）
    "show_src": False,
    "hide_after": 3.0,         # 没有时长记录时的兜底隐藏秒数
    "min_show": 1.2,           # 译文最短显示时长，避免一闪而过
    "max_text_len": 80,        # 单句 OCR 文字上限，超了不请求 API
    "max_region_h": 240,       # 框选高度上限，超了不识别
    "max_region_px": 1600000,  # 框选面积上限（约 1600×1000）
    "max_req_10s": 40,         # 10 秒内最多请求几次
    "model": "qwen-mt-flash",
    "fallback": "qwen-mt-plus",
    "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
    "proxy": "",
    "ocr_max_side": 960,
    "ocr_threads": 2,          # OCR 推理线程数。实测 2 线程又快又省，别调大
    "similar": 0.90,           # 保留兼容，实际判定改成"整句完全一致"
    "stable_delay": 0.12,      # 已废弃：不再等画面"稳定"，到点就认
    "ocr_force": 1.5,          # 就算画面一模一样，也至少每 1.5 秒重认一次，绝不永久失明
    "max_show": 6.0,           # 译文最长挂多久（保险丝，正常由"原字幕消失"来收尾）
    "gone_grace": 0.45,        # 原字幕消失后多少秒收译文（防某一帧误判闪掉）
    "prefer_english": True,    # 中英双语字幕时优先用英文原文翻译（OCR 更可靠）
    "tm_enabled": True,        # 本地翻译记忆库（SQLite），命中即跳过 API
    "tm_db": "tm.db",          # 本地库文件名，放在 exe 同目录
    "dub": True,              # 译文同时念成缅语（Edge TTS，免费）
    "dub_voice": "my-MM-NilarNeural",   # 女声；男声 my-MM-ThihaNeural
    "dub_rate": "+0%",        # 基础语速：正常念；只有赶时间才临时提速
    "dub_fit": True,          # 念得比字幕久就按比例提速（只压时长，不改音色）
    "dub_fit_max": 1.6,       # 最多压到多少倍，再长就任它被下一句掐掉
    "dub_rush_budget": 2.5,   # 原字幕短于这个秒数才算"台词密集"，才提速；否则慢慢念
    "dub_dir": "dub_cache",   # 合成结果缓存目录（同一句第二次零延迟）
    "dub_cache_max": 400,     # 缓存最多留多少条音频
    "display_above": True,     # 自动定位时贴字幕上方
    "min_width": 500,          # 字幕块最小宽度：空字幕也能拖、悬浮底板有足够宽度
    "hover_plate": True,       # 鼠标悬浮时显示底板
    "hover_alpha": 0.5,        # 悬浮底板的不透明度
    "settle_runs": 2,          # 同一句连续认到几次才翻（长句逐字浮现/分两段认时不再乱跳）
    "settle_cap": 1.2,         # 最多等这句"定下来"多久，到点照样翻，绝不死等
    "grow_hold": 0.5,          # 这句话还在"长"（每次都比上次多几个字）时，安静这么久才翻
    "same_ratio": 0.88,        # 长句(≥10字)容忍 OCR 抖动的相似度阈值，达到就不再重翻
    "frame_on": True,          # 屏幕上给框选区域画一圈淡蓝细线（可拖可缩放）
    "start_min": True,         # 启动后自动最小化到任务栏，屏幕上只留细线框和字幕条
    "topmost": True,           # 主控窗口是否置顶（按钮可切换，字幕条始终置顶）
    "layout_v": 3,             # 布局版本号，升级时用于作废旧位置
    "poll_fps": 12,            # 有字幕变动时的抓屏频率
    "poll_fps_idle": 3,        # 画面长期不动时的抓屏频率（省 CPU）
    "cpu_priority": True,      # 进程降到"低于正常"优先级，给播放器让路
}


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


CFG = {**DEFAULTS, **load_json(CFG_PATH, {})}

# 首次运行没有 config.json 时生成一份空模板，用户把 api_key 填进去即可
if not os.path.exists(MAIN_CFG):
    try:
        with open(MAIN_CFG, "w", encoding="utf-8") as f:
            json.dump({
                "api_key": "",
                "proxy": "",
                "note": "在这里填阿里百炼（DashScope）的 api_key，例如 sk-xxxx",
            }, f, ensure_ascii=False, indent=2)
    except Exception:
        pass

API_KEY = (load_json(MAIN_CFG, {}).get("api_key") or "").strip()


def save_cfg():
    with open(CFG_PATH, "w", encoding="utf-8") as f:
        json.dump(CFG, f, ensure_ascii=False, indent=2)


# 布局改版（自动贴字幕、单行固定字号）：作废旧版记住的位置，让它重新自动落位
if int(CFG.get("layout_v") or 1) < 3:
    CFG["display"] = None
    CFG["layout_v"] = 3
    save_cfg()


# ---------------------------------------------------------------- 本地翻译库
def norm_text(s):
    """只去首尾空白：整句必须完全一致才算命中，不做任何改写"""
    return (s or "").strip()


_PUNCT = "，。！？、；：,.!?;:…—－-·\"'“”‘’()（）《》〈〉【】[]{}<>~～/\\|"


def loose_text(s):
    """只用于"这两帧是不是同一句"的粗判：去掉空白和标点，光看字。

    OCR 对同一行字的标点/空格经常抖（一会儿带句号一会儿不带），
    拿它当新句子就会把同一句反复重翻，屏幕上译文乱跳；跟本地库命中判据无关。
    """
    return "".join(ch for ch in (s or "") if (not ch.isspace()) and (ch not in _PUNCT))


def similar_text(a, b, ratio=0.88):
    """粗判两句是不是同一句（长句专用）：长度接近且字基本一样，就当成同一句。

    只用来决定"要不要重翻"，不影响本地库的整句严格匹配。
    """
    if not a or not b or abs(len(a) - len(b)) > 2:
        return False
    return difflib.SequenceMatcher(None, a, b).ratio() >= ratio


class Memo:
    """SQLite 翻译记忆库：整句原字幕 ↔ 整句译文，含原字幕显示时长"""

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.conn = None
        try:
            self.conn = sqlite3.connect(path, check_same_thread=False)
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=NORMAL")
            self.conn.execute(
                """CREATE TABLE IF NOT EXISTS tm (
                       id INTEGER PRIMARY KEY AUTOINCREMENT,
                       lang TEXT NOT NULL,
                       source TEXT NOT NULL,
                       norm TEXT NOT NULL,
                       target TEXT NOT NULL,
                       dur REAL NOT NULL DEFAULT 0,
                       hits INTEGER NOT NULL DEFAULT 0,
                       created REAL NOT NULL,
                       updated REAL NOT NULL,
                       UNIQUE(lang, norm))"""
            )
            try:      # 旧库没有 dur 列时补上
                self.conn.execute("ALTER TABLE tm ADD COLUMN dur REAL NOT NULL DEFAULT 0")
            except Exception:
                pass
            self.conn.commit()
        except Exception:
            self.conn = None

    @property
    def ok(self):
        return self.conn is not None

    def count(self):
        if not self.conn:
            return 0
        with self.lock:
            return self.conn.execute("SELECT COUNT(*) FROM tm").fetchone()[0]

    def get(self, lang, text):
        """返回 (译文, 原字幕显示时长秒)；没有完全匹配则 None"""
        if not self.conn or not text:
            return None
        k = norm_text(text)
        if not k:
            return None
        with self.lock:
            try:
                row = self.conn.execute(
                    "SELECT target, dur FROM tm WHERE lang=? AND norm=?", (lang, k)).fetchone()
                if not row:
                    return None
                self.conn.execute(
                    "UPDATE tm SET hits=hits+1, updated=? WHERE lang=? AND norm=?",
                    (time.time(), lang, k))
                self.conn.commit()
                return row[0], (row[1] or 0.0)
            except Exception:
                return None

    def set_dur(self, lang, text, dur):
        if not self.conn or not text or dur <= 0:
            return
        k = norm_text(text)
        if not k:
            return
        with self.lock:
            try:
                self.conn.execute(
                    "UPDATE tm SET dur=?, updated=? WHERE lang=? AND norm=?",
                    (float(dur), time.time(), lang, k))
                self.conn.commit()
            except Exception:
                pass

    def put(self, lang, text, target, dur=0.0):
        if not self.conn or not text or not target:
            return
        k = norm_text(text)
        if not k:
            return
        now = time.time()
        with self.lock:
            try:
                self.conn.execute(
                    "INSERT INTO tm(lang, source, norm, target, dur, hits, created, updated) "
                    "VALUES(?,?,?,?,?,0,?,?) "
                    "ON CONFLICT(lang, norm) DO UPDATE SET "
                    "target=excluded.target, updated=excluded.updated, "
                    "dur=CASE WHEN excluded.dur>0 THEN excluded.dur ELSE tm.dur END",
                    (lang, text.strip(), k, target, float(dur or 0), now, now))
                self.conn.commit()
            except Exception:
                pass


class MemoViewer(tk.Toplevel):
    """本地翻译库查看器：搜原文/译文、按语言筛、列表看命中与时长、选中看全文并能复制"""

    PAGE = 800                      # 一次最多列这么多条，免得卡

    def __init__(self, master, path):
        tk.Toplevel.__init__(self, master)
        self.path = path
        self.lang = "全部"
        self._rows = []
        self.title("本地翻译库 · " + os.path.basename(path))
        self.configure(bg="#14181f")
        self.minsize(820, 500)
        self.geometry("1040x600")
        self.bind("<Escape>", lambda e: self.destroy())
        try:
            self.attributes("-topmost", True)     # 压在视频上面，看得清
        except Exception:
            pass
        self._build()
        self.reload()

    def _build(self):
        bg, fg = "#14181f", "#e6edf3"
        bar = tk.Frame(self, bg=bg)
        bar.pack(fill="x", padx=10, pady=(10, 4))
        tk.Label(bar, text="搜索", bg=bg, fg="#8b949e",
                 font=("Microsoft YaHei", 9)).pack(side="left")
        self.kw = tk.Entry(bar, width=34, bg="#0e1116", fg=fg, insertbackground=fg, bd=0,
                           font=("Microsoft YaHei", 10))
        self.kw.pack(side="left", padx=6, ipady=3)
        self.kw.bind("<Return>", lambda e: self.reload())
        tk.Button(bar, text="搜索 / 刷新", command=self.reload).pack(side="left", padx=4)
        self.lbl = tk.Label(bar, text="", bg=bg, fg="#8b949e",
                            font=("Microsoft YaHei", 9), anchor="w")
        self.lbl.pack(side="left", padx=10)

        row = tk.Frame(self, bg=bg)
        row.pack(fill="x", padx=10, pady=(0, 2))
        self._lang_btns = {}
        for key, text in (("全部", "全部"), ("Chinese", "中文"), ("English", "英文")):
            b = tk.Button(row, text=text, width=6, bd=0, command=lambda k=key: self._set_lang(k))
            b.pack(side="left", padx=(0, 6))
            self._lang_btns[key] = b
        tk.Button(row, text="复制选中（原文+译文）", bd=0,
                  command=self._copy).pack(side="right", padx=6)
        self._paint_lang()

        body = tk.Frame(self, bg=bg)
        body.pack(fill="both", expand=True, padx=10, pady=(6, 4))
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("Tm.Treeview", background="#0e1116", fieldbackground="#0e1116",
                        foreground="#e6edf3", rowheight=24, borderwidth=0)
        style.configure("Tm.Treeview.Heading", background="#1b222c", foreground="#c9d1d9",
                        borderwidth=0, relief="flat")
        style.map("Tm.Treeview", background=[("selected", "#264f78")],
                  foreground=[("selected", "#ffffff")])
        cols = ("src", "mt", "lang", "hits", "dur", "upd")
        self.tree = ttk.Treeview(body, columns=cols, show="headings", style="Tm.Treeview")
        heads = {"src": ("原字幕", 340), "mt": ("译文（缅语）", 340), "lang": ("语言", 62),
                 "hits": ("命中", 52), "dur": ("原时长", 66), "upd": ("更新时间", 120)}
        for c in cols:
            self.tree.heading(c, text=heads[c][0])
            self.tree.column(c, width=heads[c][1], minwidth=40,
                             anchor="center" if c in ("lang", "hits", "dur", "upd") else "w",
                             stretch=c in ("src", "mt"))
        sb = ttk.Scrollbar(body, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self._on_select)

        self.detail = tk.Text(self, height=4, bg="#0e1116", fg="#c9d1d9", bd=0, wrap="word",
                              font=("Microsoft YaHei", 9), padx=8, pady=6)
        self.detail.pack(fill="x", padx=10, pady=(0, 10))
        self.detail.configure(state="disabled")

    def _paint_lang(self):
        for key, b in self._lang_btns.items():
            on = key == self.lang
            b.configure(bg="#264f78" if on else "#1b222c", fg="#ffffff" if on else "#9da7b3",
                        activebackground="#264f78", activeforeground="#ffffff")

    def _set_lang(self, key):
        self.lang = key
        self._paint_lang()
        self.reload()

    def reload(self):
        kw = self.kw.get().strip()
        q = "SELECT lang, source, target, hits, dur, updated FROM tm"
        args, where = [], []
        if self.lang != "全部":
            where.append("lang=?")
            args.append(self.lang)
        if kw:
            where.append("(source LIKE ? OR target LIKE ?)")
            args += ["%" + kw + "%", "%" + kw + "%"]
        if where:
            q += " WHERE " + " AND ".join(where)
        q += " ORDER BY updated DESC LIMIT %d" % self.PAGE
        total, rows = 0, []
        err = None
        try:
            conn = sqlite3.connect(self.path)
            total = conn.execute("SELECT COUNT(*) FROM tm").fetchone()[0]
            rows = conn.execute(q, args).fetchall()
            conn.close()
        except Exception as e:
            err = e
        self.tree.delete(*self.tree.get_children())
        self._rows = rows
        for i, (lang, src, mt, hits, dur, upd) in enumerate(rows):
            self.tree.insert("", "end", iid=str(i), values=(
                src.replace("\n", " "), (mt or "").replace("\n", " "),
                "中文" if lang == "Chinese" else ("英文" if lang == "English" else lang),
                hits, ("%.1fs" % dur) if dur else "-",
                time.strftime("%Y-%m-%d %H:%M", time.localtime(upd or 0))))
        if err:
            self.lbl.configure(text="打不开库：%s（%s）" % (err, os.path.basename(self.path)))
        elif kw or self.lang != "全部":
            self.lbl.configure(text="匹配 %d 条（全库共 %d 条）" % (len(rows), total))
        else:
            self.lbl.configure(text="全库共 %d 条，列出最近 %d 条" % (total, len(rows)))
        self._fill_detail(None)

    def _on_select(self, _e=None):
        sel = self.tree.selection()
        if not sel:
            return
        self._fill_detail(int(sel[0]))

    def _fill_detail(self, idx):
        self.detail.configure(state="normal")
        self.detail.delete("1.0", "end")
        if idx is not None and 0 <= idx < len(self._rows):
            lang, src, mt, hits, dur, upd = self._rows[idx]
            self.detail.insert("end", "原文（%s）：%s\n译文：%s\n命中 %d 次 · 原字幕时长 %s · 更新 %s"
                               % ("中文" if lang == "Chinese" else "英文", src, mt, hits,
                                  ("%.2fs" % dur) if dur else "未记录",
                                  time.strftime("%Y-%m-%d %H:%M:%S",
                                                time.localtime(upd or 0))))
        else:
            self.detail.insert("end", "点一行看这条的完整原文和译文")
        self.detail.configure(state="disabled")

    def _copy(self):
        idx = None
        sel = self.tree.selection()
        if sel:
            idx = int(sel[0])
        if idx is None or not (0 <= idx < len(self._rows)):
            return
        lang, src, mt = self._rows[idx][:3]
        self.clipboard_clear()
        self.clipboard_append("%s\n%s" % (src, mt))


# ---------------------------------------------------------------- 翻译引擎
class Translator:
    """缓存 + 同句去重 + 代理/直连降级"""

    def __init__(self):
        self.cache = {}
        self.lock = threading.Lock()
        self.preferred = None
        self.memo = Memo(os.path.join(HERE, CFG.get("tm_db") or "tm.db")) \
            if CFG.get("tm_enabled", True) else None

    def _opener(self, route):
        if route == "none":
            return urllib.request.build_opener(urllib.request.ProxyHandler({}))
        if route:
            return urllib.request.build_opener(
                urllib.request.ProxyHandler({"http": route, "https": route})
            )
        return urllib.request.build_opener()

    def _routes(self):
        p = CFG["proxy"]
        if not p:
            base = [None, "none"]
        elif p == "none":
            base = ["none", None]
        else:
            base = [p, "none", None]
        if self.preferred is not None and self.preferred in base:
            base.remove(self.preferred)
            base.insert(0, self.preferred)
        return base

    def translate(self, text, src="Chinese", alt=None, alt_src=None):
        text = text.strip()
        if not text:
            return {"ok": True, "mt": "", "ms": 0, "cached": True, "hit": "mem", "dur": 0}
        with self.lock:
            if (src, text) in self.cache:
                mt, ms, dur = self.cache[(src, text)]
                return {"ok": True, "mt": mt, "ms": round(ms), "cached": True,
                        "hit": "mem", "dur": dur}

        # 本地翻译库：整句完全一致才复用旧译文
        old = self.memo.get(src, text) if self.memo else None
        if old:
            mt_db, dur_db = old
            if alt and alt_src and self.memo and not self.memo.get(alt_src, alt):
                self.memo.put(alt_src, alt, mt_db, dur_db)   # 双语另一种写法存同一条译文
            with self.lock:
                self.cache[(src, text)] = (mt_db, 0, dur_db)
            return {"ok": True, "mt": mt_db, "ms": 0, "cached": True,
                    "hit": "db", "dur": dur_db}

        terms = load_json(os.path.join(HERE, "terms.json"), {}).get("terms", [])
        last_err = None
        for model in [CFG["model"], CFG["fallback"]]:
            if not model:
                continue
            for route in self._routes():
                op = self._opener(route)
                for attempt in range(2):
                    url = CFG["base_url"].rstrip("/") + "/chat/completions"
                    payload = {
                        "model": model,
                        "temperature": 0,
                        "messages": [{"role": "user", "content": text}],
                        "translation_options": {
                            "source_lang": src,
                            "target_lang": "Burmese",
                        },
                    }
                    if terms:
                        payload["translation_options"]["terms"] = terms
                    req = urllib.request.Request(
                        url,
                        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                        headers={
                            "Content-Type": "application/json",
                            "Authorization": "Bearer " + API_KEY,
                        },
                        method="POST",
                    )
                    try:
                        t0 = time.perf_counter()
                        with op.open(req, timeout=20) as r:
                            data = json.loads(r.read().decode("utf-8"))
                        ms = (time.perf_counter() - t0) * 1000
                        mt = data["choices"][0]["message"]["content"].strip()
                        self.preferred = route
                        with self.lock:
                            self.cache[(src, text)] = (mt, ms, 0)
                            if len(self.cache) > 3000:
                                self.cache.pop(next(iter(self.cache)))
                        if self.memo:                     # 落库：整句原文 + 整句译文
                            self.memo.put(src, text, mt)
                            if alt and alt_src:
                                self.memo.put(alt_src, alt, mt)   # 中英两种原文存同一条译文
                        return {"ok": True, "mt": mt, "ms": round(ms), "cached": False,
                                "model": model, "route": route or "system", "dur": 0}
                    except urllib.error.HTTPError as e:
                        last_err = f"HTTP {e.code}"
                        try:
                            last_err += " " + e.read().decode("utf-8", "ignore")[:120]
                        except Exception:
                            pass
                        if e.code in (429, 500, 502, 503):
                            time.sleep(0.5 * (attempt + 1))
                            continue
                        break
                    except Exception as e:
                        last_err = f"{type(e).__name__}: {e}"
                        break
        return {"ok": False, "error": last_err or "翻译失败"}


# ---------------------------------------------------------------- OCR
class Ocr:
    def __init__(self):
        self.threads = max(1, int(CFG.get("ocr_threads") or 2))
        self.eng = RapidOCR(
            det_limit_side_len=CFG["ocr_max_side"], det_limit_type="max",
            intra_op_num_threads=self.threads, inter_op_num_threads=1,
        )
        self.lock = threading.Lock()
        # 预热，避免第一帧等 1.3 秒
        warm = Image.new("RGB", (480, 60), (10, 10, 12))
        from PIL import ImageDraw
        ImageDraw.Draw(warm).text((10, 10), "预热 字幕", fill=(240, 240, 240))
        arr = np.array(warm)[:, :, ::-1]
        try:
            self.eng(arr)
        except Exception:
            pass

    @staticmethod
    def _crop_text(img):
        """裁掉字幕周围的空白，减少识别模型的宽度；同时返回裁剪偏移"""
        g = np.asarray(img.convert("L"), dtype=np.float32)
        bright = g > 170
        ratio = bright.mean()
        mask = bright if 0.005 < ratio < 0.35 else (g < 90)
        if mask.mean() < 0.002:
            return None
        ys, xs = np.where(mask)
        pad = 8
        ox, oy = max(0, xs.min() - pad), max(0, ys.min() - pad)
        return img.crop((
            ox, oy,
            min(img.width, xs.max() + pad), min(img.height, ys.max() + pad),
        )), ox, oy

    def read(self, img):
        cropped = self._crop_text(img)
        if not cropped:
            return "", 0, "", "", None
        crop, ox, oy = cropped
        if crop.height < 10 or crop.width < 20:
            return "", 0, "", "", None
        arr = np.array(crop.convert("RGB"))[:, :, ::-1]
        with self.lock:
            t = time.perf_counter()
            res, _ = self.eng(arr)
            ms = (time.perf_counter() - t) * 1000
        if not res:
            return "", ms, "", "", None
        res.sort(key=lambda r: (r[0][0][1], r[0][0][0]))
        # 按语种分行归堆：含汉字算中文，纯拉丁字母算英文；同时记住每行的纵坐标
        zh_parts, en_parts, zh_ys, en_ys = [], [], [], []
        for r in res:
            ln = (r[1] or "").strip()
            if not ln:
                continue
            top = float(r[0][0][1])
            if any("\u4e00" <= c <= "\u9fff" for c in ln):
                zh_parts.append(ln); zh_ys.append(top)
            elif sum(1 for c in ln if c.isascii() and c.isalpha()) >= 2:
                en_parts.append(ln); en_ys.append(top)
            else:
                zh_parts.append(ln); zh_ys.append(top)   # 纯数字/符号，归中文侧
        zh_text = "".join(zh_parts).strip()
        en_text = " ".join(en_parts).strip()
        en_ok = (sum(1 for c in en_text if c.isalpha()) >= 8
                 and len(en_text.split()) >= 2)
        if CFG.get("prefer_english", True) and en_ok:
            return (en_text, ms, "English", zh_text, ("Chinese" if zh_text else None))
        if zh_text:
            return (zh_text, ms, "Chinese", en_text if en_ok else "",
                    ("English" if en_ok else None))
        if en_text:
            return en_text, ms, "English", "", None
        return "", ms, "", "", None


def ahash(img, size=8):
    g = img.convert("L").resize((size, size), Image.BILINEAR)
    a = np.asarray(g, dtype=np.float32)
    return (a > a.mean()).tobytes()


def thash(img, size=(40, 10)):
    """只对"亮字/暗字"的掩码取指纹，忽略背景视频的运动，避免字幕被背景噪声淹没"""
    g = np.asarray(img.convert("L"), dtype=np.float32)
    bright = g > 170
    mask = bright if 0.004 < bright.mean() < 0.45 else (g < 90)
    small = Image.fromarray((mask * 255).astype(np.uint8)).resize(size, Image.BILINEAR)
    return np.asarray(small, dtype=np.uint8).tobytes()


# ---------------------------------------------------------------- 框选
class Selector(tk.Toplevel):
    def __init__(self, master, on_done):
        super().__init__(master)
        self.on_done = on_done
        self.configure(bg="black")
        self.attributes("-alpha", 0.32)
        self.attributes("-topmost", True)
        self.overrideredirect(True)
        self.geometry(f"{self.winfo_screenwidth()}x{self.winfo_screenheight()}+0+0")
        self.canvas = tk.Canvas(self, bg="black", highlightthickness=0, cursor="crosshair")
        self.canvas.pack(fill="both", expand=True)
        self.canvas.create_text(
            self.winfo_screenwidth() // 2, 60, fill="#7ee787", font=("Microsoft YaHei", 16),
            text="拖拽框选字幕区域　·　Esc 取消",
        )
        self.start = None
        self.rect = None
        self.canvas.bind("<ButtonPress-1>", self._down)
        self.canvas.bind("<B1-Motion>", self._move)
        self.canvas.bind("<ButtonRelease-1>", self._up)
        self.bind("<Escape>", lambda e: self._finish(None))
        self.focus_force()

    def _down(self, e):
        self.start = (e.x_root, e.y_root)
        self.canvas.delete("sel")
        self.fill = self.canvas.create_rectangle(e.x, e.y, e.x, e.y, fill="#7ee787",
                                                 stipple="gray25", outline="", tags=("sel",))
        self.rect = self.canvas.create_rectangle(e.x, e.y, e.x, e.y, outline="#7ee787",
                                                 width=2, tags=("sel",))

    def _move(self, e):
        if not self.start:
            return
        sx = self.start[0] - self.winfo_rootx()
        sy = self.start[1] - self.winfo_rooty()
        self.canvas.coords(self.rect, sx, sy, e.x, e.y)
        self.canvas.coords(self.fill, sx, sy, e.x, e.y)

    def _up(self, e):
        if not self.start:
            return
        x1, y1 = self.start
        x2, y2 = e.x_root, e.y_root
        x, y = min(x1, x2), min(y1, y2)
        w, h = abs(x2 - x1), abs(y2 - y1)
        self._finish([x, y, w, h] if w > 30 and h > 18 else None)

    def _finish(self, region):
        self.destroy()
        self.on_done(region)


# ---------------------------------------------------------------- 区域边框
REGION_BLUE = "#4dabf7"
REGION_LINE = 1            # 可见线宽（1px，已经是最细的一像素）
REGION_LINE_ALPHA = 0.45   # 线的透明度：1.0 最实，越小越淡（再细只能靠淡）
REGION_HIT = 10            # 不可见抓取带宽度：线很细，但好按
REGION_CORNER = 22         # 离四角多近算"角"（角 = 同时改宽高）


class RegionFrame:
    """给框选区域画一圈淡蓝细线（1px），拖拽分区跟安卓截图裁剪一样：

    * 拖区域内部（线里面那块）= 整块平移
    * 拖某一条边（上下左右任意一条线）= 只改这条边的位置（拉宽/拉高/挪边）
    * 拖四角（两端 22px 内）= 同时改宽和高
    线只有 1px 宽，抓取带 10px（接近透明），不用瞄得很准。
    拖动时只搬必须搬的那几个窗口、不重复 raise，并通知主程序暂停抓屏识别，
    所以鼠标是跟手的。
    """

    def __init__(self, master, on_commit=None, on_drag=None, on_right=None,
                 on_right_double=None):
        self.master = master
        self.on_commit = on_commit
        self.on_drag = on_drag
        self.on_right = on_right
        self.on_right_double = on_right_double
        self.rect = None
        self._vis = False
        self._drag = None
        self._job = None                    # 合并鼠标事件的定时器
        self._pend = None
        self._right_job = None              # 右键单击延时（用来区分双击）
        self._right_t = 0.0
        self._mapped = {}
        self._line = {}
        self._grab = {}
        for role in ("top", "bottom", "left", "right"):
            line = self._win(REGION_BLUE, REGION_LINE_ALPHA)
            grab = self._win("#000000", 0.02, cursor=self._role_cursor(role, None))
            grab.bind("<ButtonPress-1>", lambda e, r=role: self._press(e, r))
            grab.bind("<B1-Motion>", self._motion)
            grab.bind("<ButtonRelease-1>", self._release)
            grab.bind("<Motion>", lambda e, r=role: self._hover(e, r))
            grab.bind("<Button-3>", self._right)
            self._line[role] = line
            self._grab[role] = grab
        # 区域内部：按住就整块搬（层在四边之下，边和角优先）
        self._inside = self._win("#000000", 0.02, cursor="fleur")
        self._inside.bind("<ButtonPress-1>", lambda e: self._press(e, "inside"))
        self._inside.bind("<B1-Motion>", self._motion)
        self._inside.bind("<ButtonRelease-1>", self._release)
        self._inside.bind("<Button-3>", self._right)
        self.hide()

    def _win(self, color, alpha, cursor="fleur"):
        w = tk.Toplevel(self.master)
        w.overrideredirect(True)
        w.configure(bg=color, bd=0, highlightthickness=0, cursor=cursor)
        for opt, val in (("-topmost", True), ("-toolwindow", True), ("-alpha", alpha)):
            try:
                w.attributes(opt, val)
            except Exception:
                pass
        return w

    @staticmethod
    def _role_cursor(role, corner):
        """光标按位置变：角给斜箭头，边给双箭头，内部给四向移动"""
        if corner:
            return {"nw": "top_left_corner", "ne": "top_right_corner",
                    "sw": "bottom_left_corner", "se": "bottom_right_corner"}.get(corner, "fleur")
        return {"top": "size_ns", "bottom": "size_ns",
                "left": "size_we", "right": "size_we"}.get(role, "fleur")

    def _all_wins(self):
        return list(self._line.values()) + list(self._grab.values()) + [self._inside]

    # ---- 显示
    def set_region(self, region, show=True):
        self.rect = [int(v) for v in region] if region else None
        self._vis = bool(show and self.rect)
        self._layout()
        if self._vis:
            self._stack()

    def show(self):
        if self.rect:
            self._vis = True
            self._layout()
            self._stack()

    def hide(self):
        self._vis = False
        for win in self._all_wins():
            self._unplace(win)

    def _stack(self):
        """只在这里抬层级：内部在最下，抓取带居中，蓝线最上"""
        try:
            for role in ("top", "bottom", "left", "right"):
                self._grab[role].lift()
            for role in ("top", "bottom", "left", "right"):
                self._line[role].lift()
        except Exception:
            pass

    def _place(self, win, box):
        bx, by, bw, bh = (int(v) for v in box)
        g = "%dx%d+%d+%d" % (max(1, bw), max(1, bh), bx, by)
        try:
            if not self._mapped.get(win):
                win.geometry(g)
                win.deiconify()
                self._mapped[win] = True
            else:
                win.geometry(g)
        except Exception:
            pass

    def _unplace(self, win):
        if self._mapped.get(win):
            try:
                win.withdraw()
            except Exception:
                pass
            self._mapped[win] = False

    def _layout(self):
        if not self.rect:
            return
        x, y, w, h = self.rect
        ln, ht = REGION_LINE, REGION_HIT
        line_boxes = {
            "top": (x, y - ln // 2, w, ln),
            "bottom": (x, y + h - ln // 2, w, ln),
            "left": (x - ln // 2, y, ln, h),
            "right": (x + w - ln // 2, y, ln, h),
        }
        grab_boxes = {
            "top": (x, y - ht // 2, w, ht),
            "bottom": (x, y + h - ht // 2, w, ht),
            "left": (x - ht // 2, y, ht, h),
            "right": (x + w - ht // 2, y, ht, h),
        }
        inside_box = (x + ht // 2, y + ht // 2, w - ht, h - ht)
        pressed = self._drag[0] if self._drag else None
        for role in ("top", "bottom", "left", "right"):
            if not self._vis:
                self._unplace(self._line[role])
                self._unplace(self._grab[role])
                continue
            self._place(self._line[role], line_boxes[role])
            # 拖动中只留被按住的那一条抓取带，其它窗口不搬：窗口越少越跟手
            if pressed and role != pressed:
                self._unplace(self._grab[role])
            else:
                self._place(self._grab[role], grab_boxes[role])
        if not self._vis:
            self._unplace(self._inside)
        elif pressed and pressed != "inside":
            self._unplace(self._inside)
        else:
            self._place(self._inside, inside_box)

    # ---- 拖动
    def _corner_at(self, e, role):
        """按下的位置离哪个角近就归哪个角，否则算这一条边"""
        x, y, w, h = self.rect
        if role in ("top", "bottom"):
            pre = "n" if role == "top" else "s"
            if e.x_root - x <= REGION_CORNER:
                return pre + "w"
            if x + w - e.x_root <= REGION_CORNER:
                return pre + "e"
            return pre
        pre = "w" if role == "left" else "e"
        if e.y_root - y <= REGION_CORNER:
            return "n" + pre
        if y + h - e.y_root <= REGION_CORNER:
            return "s" + pre
        return pre

    def _hover(self, e, role):
        """鼠标在线上移动时按位置换光标，角/边一眼能看出来"""
        if not self.rect:
            return
        corner = self._corner_at(e, role)
        is_corner = corner in ("nw", "ne", "sw", "se")
        try:
            self._grab[role].configure(cursor=self._role_cursor(role, corner if is_corner else None))
        except Exception:
            pass

    def _right(self, e):
        """右键：单击 = 开始/停止翻译；连点两下（0.45 秒内）= 退出程序。
        单击先压 0.23 秒再看有没有第二下，避免退出前先把翻译开了又关。"""
        now = time.time()
        if self._right_job:
            try:
                self.master.after_cancel(self._right_job)
            except Exception:
                pass
            self._right_job = None
            if now - self._right_t <= 0.45:
                if self.on_right_double:
                    self.on_right_double()
                return
        self._right_t = now
        self._right_job = self.master.after(230, self._right_once)

    def _right_once(self):
        self._right_job = None
        if self.on_right:
            self.on_right()

    def _press(self, e, role):
        if not self.rect:
            return
        mode = "move" if role == "inside" else self._corner_at(e, role)
        self._drag = (role, mode, e.x_root, e.y_root, list(self.rect))
        self._layout()                      # 收起这次用不上的窗口
        if self.on_drag:
            self.on_drag(True)

    def _motion(self, e):
        """鼠标事件可能一秒上千个，先记下最新位置，合并成每 6ms 搬一次，
        不然窗口排队搬不完，手就发飘"""
        if not self._drag:
            return
        self._pend = (e.x_root, e.y_root)
        if not self._job:
            self._job = self.master.after(6, self._apply)

    def _apply(self):
        self._job = None
        if not self._drag or not self._pend:
            return
        role, mode, sx, sy, r0 = self._drag
        ex, ey = self._pend
        dx, dy = ex - sx, ey - sy
        x, y, w, h = r0
        right, bottom = x + w, y + h
        mnw, mnh = 160, 40
        if mode == "move":
            sw = self.master.winfo_screenwidth()
            sh = self.master.winfo_screenheight()
            x = max(-w + 100, min(sw - 100, x + dx))
            y = max(-h + 40, min(sh - 40, y + dy))
        else:
            if "w" in mode:
                x = min(right - mnw, x + dx)
            if "e" in mode:
                right = max(x + mnw, right + dx)
            if "n" in mode:
                y = min(bottom - mnh, y + dy)
            if "s" in mode:
                bottom = max(y + mnh, bottom + dy)
            w, h = right - x, bottom - y
        self.rect = [int(x), int(y), int(max(1, w)), int(max(1, h))]
        self._layout()

    def _release(self, e):
        if not self._drag:
            return
        self._pend = (e.x_root, e.y_root)
        self._apply()                       # 把最后一小段也补上，松手不跳
        if self._job:
            try:
                self.master.after_cancel(self._job)
            except Exception:
                pass
            self._job = None
        self._pend = None
        self._drag = None
        self._layout()                      # 把刚才收起的窗口都摆回来
        self._stack()
        if self.on_commit and self.rect:
            self.on_commit(list(self.rect))
        if self.on_drag:
            self.on_drag(False)


# ---------------------------------------------------------------- 悬浮字幕
# ---------------------------------------------------------------- 浮窗：逐像素 alpha 只留字形
u32 = ctypes.windll.user32
g32 = ctypes.windll.gdi32
k32 = ctypes.windll.kernel32
from ctypes import wintypes as _wt

_WS_POPUP = 0x80000000
_ULW_ALPHA = 2
_AC_SRC_ALPHA = 1
_HWND_TOPMOST = -1
_WS_EX_LAYERED = 0x00080000
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_TOPMOST = 0x00000008
_WS_EX_NOACTIVATE = 0x08000000
_WS_EX_TRANSPARENT = 0x00000020


class _BMIH(ctypes.Structure):
    _fields_ = [("biSize", _wt.DWORD), ("biWidth", _wt.LONG), ("biHeight", _wt.LONG),
                ("biPlanes", _wt.WORD), ("biBitCount", _wt.WORD),
                ("biCompression", _wt.DWORD), ("biSizeImage", _wt.DWORD),
                ("biXPelsPerMeter", _wt.LONG), ("biYPelsPerMeter", _wt.LONG),
                ("biClrUsed", _wt.DWORD), ("biClrImportant", _wt.DWORD)]


class _BMI(ctypes.Structure):
    _fields_ = [("bmiHeader", _BMIH), ("bmiColors", _wt.DWORD * 3)]


class _BLEND(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]


k32.GetModuleHandleW.restype = _wt.HMODULE
k32.GetModuleHandleW.argtypes = [_wt.LPCWSTR]
u32.GetAncestor.argtypes = [_wt.HWND, ctypes.c_uint]
u32.GetAncestor.restype = _wt.HWND
u32.GetDC.argtypes = [_wt.HWND]; u32.GetDC.restype = _wt.HDC
u32.ReleaseDC.argtypes = [_wt.HWND, _wt.HDC]
u32.CreateWindowExW.restype = _wt.HWND
u32.CreateWindowExW.argtypes = [_wt.DWORD, _wt.LPCWSTR, _wt.LPCWSTR, _wt.DWORD,
                                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                _wt.HWND, _wt.HMENU, _wt.HINSTANCE, _wt.LPVOID]
u32.UpdateLayeredWindow.argtypes = [_wt.HWND, _wt.HDC, ctypes.POINTER(_wt.POINT),
                                    ctypes.POINTER(_wt.SIZE), _wt.HDC, ctypes.POINTER(_wt.POINT),
                                    _wt.DWORD, ctypes.POINTER(_BLEND), _wt.DWORD]
u32.SetWindowPos.argtypes = [_wt.HWND, _wt.HWND, ctypes.c_int, ctypes.c_int,
                             ctypes.c_int, ctypes.c_int, _wt.UINT]
u32.ShowWindow.argtypes = [_wt.HWND, ctypes.c_int]
g32.CreateCompatibleDC.argtypes = [_wt.HDC]; g32.CreateCompatibleDC.restype = _wt.HDC
g32.DeleteDC.argtypes = [_wt.HDC]
g32.CreateFontW.restype = _wt.HFONT
g32.CreateFontW.argtypes = [ctypes.c_int] * 5 + [_wt.DWORD] * 8 + [_wt.LPCWSTR]
g32.SelectObject.argtypes = [_wt.HDC, _wt.HGDIOBJ]; g32.SelectObject.restype = _wt.HGDIOBJ
g32.DeleteObject.argtypes = [_wt.HGDIOBJ]
g32.CreateDIBSection.argtypes = [_wt.HDC, ctypes.POINTER(_BMI), _wt.DWORD,
                                 ctypes.POINTER(ctypes.c_void_p), _wt.HANDLE, _wt.DWORD]
g32.CreateDIBSection.restype = _wt.HBITMAP
g32.SetTextColor.argtypes = [_wt.HDC, _wt.DWORD]
g32.SetBkMode.argtypes = [_wt.HDC, ctypes.c_int]
g32.GetTextExtentPoint32W.argtypes = [_wt.HDC, _wt.LPCWSTR, ctypes.c_int,
                                      ctypes.POINTER(_wt.SIZE)]
g32.TextOutW.argtypes = [_wt.HDC, ctypes.c_int, ctypes.c_int, _wt.LPCWSTR, ctypes.c_int]
g32.PatBlt.argtypes = [_wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                       ctypes.c_int, _wt.DWORD]


class _WNDCLASS(ctypes.Structure):
    _fields_ = [("style", _wt.UINT), ("lpfnWndProc", ctypes.c_void_p),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", _wt.HINSTANCE), ("hIcon", _wt.HICON),
                ("hCursor", _wt.HANDLE), ("hbrBackground", _wt.HBRUSH),
                ("lpszMenuName", _wt.LPCWSTR), ("lpszClassName", _wt.LPCWSTR)]


def _register_class():
    """自己注册一个窗口类：背景刷为空，而且 WndProc 直接用系统的 DefWindowProc
       —— 系统控件类（STATIC）会自己刷白底，把绘制好的图层盖掉"""
    u32.RegisterClassW.argtypes = [ctypes.POINTER(_WNDCLASS)]
    wc = _WNDCLASS()
    wc.lpfnWndProc = ctypes.cast(u32.DefWindowProcW, ctypes.c_void_p)
    wc.hInstance = k32.GetModuleHandleW(None)
    wc.hbrBackground = None
    wc.lpszClassName = "ZhMyOverlay"
    return u32.RegisterClassW(ctypes.byref(wc))


_OVERLAY_CLASS = _register_class() or "ZhMyOverlay"


class Overlay:
    """没有底板、没有描边：字形用逐像素 alpha 直接叠在画面上
       字是实心不透明的，边缘是真正的半透明抗锯齿 —— 不会出现硬边或描边感
       拖动由一层极淡的透明窗口接管：整块区域随便按哪里都能拖"""

    GAP = 8
    PADX, PADY = 12, 4
    HIT_ALPHA = 0.004          # 拖动层的透明度：肉眼看不见，但能接鼠标

    def __init__(self, master):
        self.master = master
        try:
            self._dpi = master.winfo_fpixels("1i") / 72.0
        except Exception:
            self._dpi = 1.0
        self._text = ""
        self._color = (255, 255, 255)
        self._bright = None
        self._hover = False
        self._bgra = None
        self._cw, self._ch = max(120, int(CFG.get("min_width", 500) or 500)), 40
        self._x = self._y = 0
        self._drag = None

        # 画字窗口：铺满全屏的顶层窗口不拦截鼠标（WS_EX_TRANSPARENT），拖动交给下一层
        hinst = k32.GetModuleHandleW(None)
        ex = _WS_EX_TOPMOST | _WS_EX_TOOLWINDOW | _WS_EX_LAYERED | _WS_EX_NOACTIVATE | _WS_EX_TRANSPARENT
        self.hwnd = u32.CreateWindowExW(ex, "ZhMyOverlay", None, _WS_POPUP,
                                        0, 0, self._cw, self._ch, None, None, hinst, None)

        # 拖动层：几乎透明的 Tk 窗口，专门收鼠标
        self.hit = tk.Toplevel(master)
        self.hit.overrideredirect(True)
        self.hit.configure(bg="#000000")
        self.hit.attributes("-topmost", True)
        self.hit.attributes("-alpha", self.HIT_ALPHA)
        self.hit.bind("<ButtonPress-1>", self._on_press)
        self.hit.bind("<B1-Motion>", self._on_move)
        self.hit.bind("<ButtonRelease-1>", self._on_release)
        self.hit.bind("<Enter>", lambda e: self._set_hover(True))
        self.hit.bind("<Leave>", lambda e: self._set_hover(False))
        self.hit.withdraw()               # 先收起来：没框过区域不占屏幕
        self._render()                    # 先画一张空图：没有字幕时也要有个能拖的块
        self.position()
        if CFG.get("region"):
            self.show()                   # 还没框过区域就不占屏幕、也不吃鼠标
        self.master.after(150, self._poll_hover)

    # ---------- 定位：记住的位置优先，绝不因为重新框选而搬回去
    def position(self):
        """有记住的位置就用它；只有从来没定过位置时才按框选区域自动落位。
           重新框选时唯一会动的情况：新区域把它压住了，才弹到最近的一侧。"""
        if self._text:
            self._render()
        d = list(CFG["display"]) if CFG["display"] else None
        auto = d is None
        if auto:
            r = CFG["region"] or [0, 0, 0, 0]
            y = r[1] - self._ch - self.GAP
            if y < 4:
                y = r[1] + r[3] + self.GAP
            d = [r[0], y, self._cw, self._ch]
        sw, sh = self.master.winfo_screenwidth(), self.master.winfo_screenheight()
        x = max(0, min(sw - 60, int(d[0])))
        y = max(0, min(sh - 30, int(d[1])))
        nx, ny = self._clamp_off_region(x, y, self._cw, self._ch)
        self._move(nx, ny)
        if auto or (nx, ny) != (x, y) or [int(d[2]), int(d[3])] != [self._cw, self._ch]:
            CFG["display"] = [nx, ny, self._cw, self._ch]
            save_cfg()

    def _move(self, x, y):
        self._x, self._y = int(x), int(y)
        self.hit.geometry("%dx%d+%d+%d" % (self._cw, self._ch, self._x, self._y))
        u32.SetWindowPos(self.hwnd, _HWND_TOPMOST, self._x, self._y, self._cw, self._ch,
                         0x0001 | 0x0010)          # NOSIZE | NOACTIVATE
        self._raise_hit()
        self._apply()

    def _raise_hit(self):
        """把拖动层顶到画字层上面：点击先给拖动层，画字层本身是不吃鼠标的"""
        try:
            h = u32.GetAncestor(self.hit.winfo_id(), 2)
            u32.SetWindowPos(h, _HWND_TOPMOST, self._x, self._y, self._cw, self._ch,
                             0x0001 | 0x0010)
        except Exception:
            pass

    # ---------- 拖动：不许与原字幕区域重叠
    def _region_rect(self):
        r = CFG["region"]
        return (r[0], r[1], r[0] + r[2], r[1] + r[3]) if r else None

    def _overlaps(self, x, y, w, h):
        r = self._region_rect()
        if not r:
            return False
        g = self.GAP
        return not (x + w <= r[0] - g or x >= r[2] + g
                    or y + h <= r[1] - g or y >= r[3] + g)

    def _clamp_off_region(self, x, y, w, h):
        r = self._region_rect()
        if not r or not self._overlaps(x, y, w, h):
            return x, y
        g = self.GAP
        if y + h / 2 < (r[1] + r[3]) / 2:
            return x, min(y, r[1] - h - g)
        return x, max(y, r[3] + g)

    def _on_press(self, e):
        self._drag = {"x": e.x_root, "y": e.y_root,
                      "ox": self._x, "oy": self._y}
        self.hit.configure(cursor="fleur")

    def _on_move(self, e):
        if not self._drag:
            return
        nx = self._drag["ox"] + e.x_root - self._drag["x"]
        ny = self._drag["oy"] + e.y_root - self._drag["y"]
        nx, ny = self._clamp_off_region(nx, ny, self._cw, self._ch)
        sw, sh = self.master.winfo_screenwidth(), self.master.winfo_screenheight()
        nx = max(0, min(sw - 60, nx))
        ny = max(0, min(sh - 30, ny))
        self._move(nx, ny)

    def _on_release(self, e):
        if not self._drag:
            return
        self._drag = None
        self.hit.configure(cursor="")
        CFG["display"] = [self._x, self._y, self._cw, self._ch]
        save_cfg()

    # ---------- 画字：GDI 渲染出覆盖率，转成逐像素 alpha
    def _render(self):
        body = self._text
        minw = max(120, int(CFG.get("min_width", 500) or 500))
        fs = max(10, int(round(float(CFG["font_size"]) * self._dpi)))
        screen = u32.GetDC(None)
        mem = g32.CreateCompatibleDC(screen)
        hfont = g32.CreateFontW(-fs, 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 4, 0, "Myanmar Text")
        g32.SelectObject(mem, hfont)
        sz = _wt.SIZE()
        probe = body if body else "အ"            # 空字幕也按一行字量高度，块才不会塌成一条
        g32.GetTextExtentPoint32W(mem, probe, len(probe), ctypes.byref(sz))
        tw = int(sz.cx) if body else 0
        h = int(sz.cy) + self.PADY * 2
        w = max(minw, tw + self.PADX * 2)
        bi = _BMI()
        bi.bmiHeader.biSize = ctypes.sizeof(_BMIH)
        bi.bmiHeader.biWidth = w
        bi.bmiHeader.biHeight = -h
        bi.bmiHeader.biPlanes = 1
        bi.bmiHeader.biBitCount = 32
        bi.bmiHeader.biCompression = 0
        bits = ctypes.c_void_p()
        hbmp = g32.CreateDIBSection(mem, ctypes.byref(bi), 0, ctypes.byref(bits), None, 0)
        g32.SelectObject(mem, hbmp)
        g32.PatBlt(mem, 0, 0, w, h, 0x00000042)          # BLACKNESS
        g32.SetBkMode(mem, 1)                            # TRANSPARENT
        g32.SetTextColor(mem, 0x00FFFFFF)
        if body:
            g32.TextOutW(mem, self.PADX, self.PADY, body, len(body))

        raw = ctypes.string_at(bits, w * h * 4)
        g32.DeleteObject(hbmp)
        g32.DeleteObject(hfont)
        g32.DeleteDC(mem)
        u32.ReleaseDC(None, screen)

        im = Image.frombuffer("RGBA", (w, h), raw, "raw", "BGRA", 0, 1)
        mask = im.getchannel(2).point(lambda v: 255 if v > 250 else max(v, 1))

        solid = Image.new("RGBA", (w, h), self._color + (0,))
        solid.putalpha(mask)
        a = float(CFG.get("alpha", 0) or 0)
        hv = 0.0
        if self._hover and CFG.get("hover_plate", True):
            hv = float(CFG.get("hover_alpha", 0.5) or 0)
        pa = max(a, hv)                                  # 悬浮时的底板比常设底板更实，不会互相打
        if pa > 0.02:
            base = Image.new("RGBA", (w, h), (11, 13, 17, int(pa * 255)))
            solid = Image.alpha_composite(base, solid)
        # UpdateLayeredWindow 要的是"预乘 alpha"的 RGB：颜色必须先按透明度乘一遍，
        # 否则透明像素也会把颜色照上去（白字会变成一整块白板）
        al = np.array(solid.getchannel(3), dtype=np.float32) / 255.0
        rgba = np.array(solid, dtype=np.float32)
        rgba[:, :, :3] *= al[:, :, None]
        arr = rgba.astype(np.uint8)
        self._bgra = np.ascontiguousarray(arr[:, :, [2, 1, 0, 3]]).tobytes()
        self._bw, self._bh = w, h
        self._cw, self._ch = w, h
        self.hit.geometry("%dx%d+%d+%d" % (w, h, self._x, self._y))
        self._apply()

    # ---------- 悬浮检测：鼠标压在这块上就亮出底板
    def _set_hover(self, on):
        if bool(on) != self._hover:
            self._hover = bool(on)
            self._render()

    def _poll_hover(self):
        try:
            pt = _wt.POINT()
            u32.GetCursorPos(ctypes.byref(pt))
            inside = (self._x <= pt.x < self._x + self._cw and
                      self._y <= pt.y < self._y + self._ch)
            self._set_hover(inside)
        except Exception:
            pass
        try:
            self.master.after(120, self._poll_hover)
        except Exception:
            pass

    def _apply(self):
        """把缓存的位图重新贴到窗口上。窗口被显示/挪动时系统会重刷一次，
           不重贴就会露出底层白底"""
        if not getattr(self, "_bgra", None):
            return
        w, h = self._bw, self._bh
        bi = _BMI()
        bi.bmiHeader.biSize = ctypes.sizeof(_BMIH)
        bi.bmiHeader.biWidth = w
        bi.bmiHeader.biHeight = -h
        bi.bmiHeader.biPlanes = 1
        bi.bmiHeader.biBitCount = 32
        bi.bmiHeader.biCompression = 0
        screen2 = u32.GetDC(None)
        mem2 = g32.CreateCompatibleDC(screen2)
        bits2 = ctypes.c_void_p()
        hbmp2 = g32.CreateDIBSection(mem2, ctypes.byref(bi), 0, ctypes.byref(bits2), None, 0)
        g32.SelectObject(mem2, hbmp2)
        ctypes.memmove(bits2, (ctypes.c_ubyte * len(self._bgra)).from_buffer_copy(self._bgra),
                       len(self._bgra))
        pt, size2, src = _wt.POINT(self._x, self._y), _wt.SIZE(w, h), _wt.POINT(0, 0)
        blend = _BLEND(_AC_SRC_ALPHA, 0, 255, _AC_SRC_ALPHA)
        u32.UpdateLayeredWindow(self.hwnd, screen2, ctypes.byref(pt), ctypes.byref(size2),
                                mem2, ctypes.byref(src), 0, ctypes.byref(blend), _ULW_ALPHA)

        g32.DeleteObject(hbmp2)
        g32.DeleteDC(mem2)
        u32.ReleaseDC(None, screen2)

    def set_font_size(self, size):
        CFG["font_size"] = int(size)
        if self._text:
            self._render()

    def set_text(self, mt, src="", bright=None):
        if bright is not None:
            self._bright = bool(bright)
        body = mt if not CFG["show_src"] else f"{src}  {mt}"
        if CFG.get("text_color_auto", True):
            self._color = (0, 0, 0) if self._bright else (255, 255, 255)
        self._text = body
        self._render()
        self.show()

    def clear(self):
        """清空文字但块留在原处：空字幕也一直能拖，鼠标压上去还会亮出底板"""
        self._text = ""
        self._render()

    def show(self):
        u32.ShowWindow(self.hwnd, 4)                     # SW_SHOWNOACTIVATE
        u32.SetWindowPos(self.hwnd, _HWND_TOPMOST, self._x, self._y, self._cw, self._ch, 0x0010)
        try:
            self.hit.deiconify()
        except Exception:
            pass
        self._apply()
        self._raise_hit()
        self._apply()

    def hide(self):
        """不再真的隐藏：清掉文字，块留在原位继续可拖（空字幕也允许拖）"""
        self.clear()

    def flash(self):
        self.show()

    def apply_style(self):
        self.position()


# ---------------------------------------------------------------- 配音
class Dubber:
    """把译文念成缅语：Edge TTS 合成 mp3 → 解成 PCM → miniaudio 就地播放。
    新的一句进来直接掐掉还在念的旧句，不排队、不积压；同一句有缓存，第二次零延迟。"""

    def __init__(self, on_log=None):
        self.on_log = on_log or (lambda s: None)
        self.q = queue.Queue(maxsize=1)
        self.token = 0
        self.dev = None
        self.lock = threading.Lock()
        self.loop = None
        self.ok = True
        self.err_n = 0
        self.cache_dir = os.path.join(HERE, CFG.get("dub_dir", "dub_cache"))
        try:
            os.makedirs(self.cache_dir, exist_ok=True)
        except Exception:
            pass
        try:
            import edge_tts  # noqa: F401
            import miniaudio  # noqa: F401
        except Exception as e:
            self.ok = False
            self.on_log("配音不可用：%s（缺 edge-tts / miniaudio）" % e)
        self._th = threading.Thread(target=self._run, name="dubber", daemon=True)
        self._th.start()

    # ------------------------------------------------ 外部
    def say(self, text, budget=0.0):
        text = (text or "").strip()
        if not text or not self.ok:
            return
        self.token += 1
        tok = self.token
        # 只有"后面的字幕来得快"才值得压时长；没人接话就慢慢念完
        rush = float(budget or 0) <= float(CFG.get("dub_rush_budget", 2.5))
        try:
            self.q.get_nowait()            # 丢掉还没念的旧句，只留最新一句
        except queue.Empty:
            pass
        try:
            self.q.put_nowait((text, float(budget or 0), tok, rush))
        except queue.Full:
            pass

    def stop(self):
        self.token += 1
        self._stop_dev()
        try:
            self.q.put_nowait(None)
        except queue.Full:
            pass

    # ------------------------------------------------ 内部
    def _log(self, s):
        try:
            self.on_log(s)
        except Exception:
            pass

    def _synth(self, text, rate=None):
        import edge_tts
        voice = CFG.get("dub_voice", "my-MM-NilarNeural")
        rate = rate or CFG.get("dub_rate", "+10%")
        key = hashlib.sha1(("%s|%s|%s" % (voice, rate, text)).encode("utf-8")).hexdigest()[:16]
        path = os.path.join(self.cache_dir, key + ".mp3")
        if os.path.exists(path) and os.path.getsize(path) > 0:
            with open(path, "rb") as f:
                return f.read()
        buf = bytearray()

        async def go():
            com = edge_tts.Communicate(text, voice, rate=rate)
            async for ch in com.stream():
                if ch.get("type") == "audio":
                    buf.extend(ch["data"])

        self.loop.run_until_complete(asyncio.wait_for(go(), 15))
        if not buf:
            raise RuntimeError("合成结果为空")
        with open(path, "wb") as f:
            f.write(buf)
        self._prune()
        return bytes(buf)

    def _prune(self):
        try:
            d = self.cache_dir
            files = [os.path.join(d, n) for n in os.listdir(d)]
            files.sort(key=lambda p: os.path.getmtime(p))
            cap = int(CFG.get("dub_cache_max", 400))
            while len(files) > cap:
                os.remove(files.pop(0))
        except Exception:
            pass

    def _stop_dev(self):
        with self.lock:
            if self.dev:
                try:
                    self.dev.stop()
                except Exception:
                    pass
                try:
                    self.dev.close()
                except Exception:
                    pass
                self.dev = None

    def _play(self, pcm, sr, ch, tok):
        import miniaudio
        self._stop_dev()
        if tok != self.token:
            return
        dev = miniaudio.PlaybackDevice(output_format=miniaudio.SampleFormat.SIGNED16,
                                       nchannels=ch, sample_rate=sr,
                                       buffersize_msec=80)
        self.dev = dev

        def gen():
            nbytes = max(2, int(sr * ch * 0.05)) * 2      # 50ms 一帧，掐断够快
            pos = 0
            framecount = yield b""                        # 占位，给 start() 预热
            while pos < len(pcm):
                if tok != self.token:
                    return
                if framecount:
                    nbytes = int(framecount) * 2 * ch     # 设备要多少帧就给多少帧
                piece = pcm[pos:pos + nbytes]
                if not piece:
                    return
                pos += len(piece)
                framecount = yield piece

        g = gen()
        next(g)
        try:
            dev.start(g)
        except Exception:
            self._stop_dev()
            raise
        while tok == self.token and getattr(dev, "running", False):
            time.sleep(0.02)
        self._stop_dev()

    def _dur(self, dec):
        return len(dec.samples) / float(dec.sample_rate) / max(1, dec.nchannels)

    def _run(self):
        import asyncio
        import miniaudio
        self.loop = asyncio.new_event_loop()
        while True:
            item = self.q.get()
            if item is None:
                break
            text, budget, tok, rush = item
            if tok != self.token:
                continue
            try:
                mp3 = self._synth(text)
                if tok != self.token:
                    continue
                dec = miniaudio.decode(mp3, output_format=miniaudio.SampleFormat.SIGNED16)
                dur = self._dur(dec)
                # 念得比字幕还久：不重合成（那会多等一秒多），直接把 PCM 用更快的
                # 采样率送进声卡，等比例压缩时长；最多压到 1.6 倍，再长就让它被下一句掐掉
                sr_play = dec.sample_rate
                if (rush and budget >= 1.0 and dur > budget * 1.05
                        and CFG.get("dub_fit", True)):
                    fac = min(float(CFG.get("dub_fit_max", 1.6)), dur / budget)
                    sr_play = int(dec.sample_rate * fac)
                    self._log("配音提速 %.2f×（%.1fs → %.1fs，字幕 %.1fs，台词密集）"
                              % (fac, dur, dur / fac, budget))
                elif dur > budget * 1.05 and budget >= 1.0:
                    self._log("配音按原速念（%.1fs，后面没有新字幕，慢慢来）" % dur)
                if tok != self.token:
                    continue
                pcm = dec.samples.tobytes()
                self._play(pcm, sr_play, dec.nchannels, tok)
            except Exception as e:
                self.err_n += 1
                if self.err_n <= 3:
                    self._log("配音失败(%d)：%r" % (self.err_n, e))


# ---------------------------------------------------------------- 主程序
class App:
    def __init__(self):
        # 整进程降到"低于正常"优先级：和播放器/游戏抢 CPU 时我们让路
        if CFG.get("cpu_priority", True):
            try:
                k32 = ctypes.WinDLL("kernel32", use_last_error=True)
                k32.GetCurrentProcess.restype = ctypes.c_void_p
                k32.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint]
                k32.SetPriorityClass(k32.GetCurrentProcess(), 0x00004000)
            except Exception:
                pass
        self.root = tk.Tk()
        self.root.title("字幕实时翻译 · 中→缅")
        self.root.geometry("470x430+40+40")
        self.root.configure(bg="#14181f")
        self.root.attributes("-topmost", bool(CFG.get("topmost", True)))

        self.translator = Translator()
        self.overlay = Overlay(self.root)
        self._drag_pause = False          # 拖边框期间暂停抓屏识别
        self.frame_border = RegionFrame(self.root, self._frame_commit, on_drag=self._frame_drag,
                                        on_right=self._frame_right,
                                        on_right_double=self._frame_right_double)
        self._region_ver = 0
        self.ui_q = queue.Queue()
        self.running = False
        self.thread = None
        self.last_text = ""
        self.last_mt = ""
        self.ocr_engine = None
        self.ocr_lock = threading.Lock()
        # 心跳：worker 写入，UI 每 200ms 打印一次当前处理状态
        self.hb = {"state": "就绪", "text": "", "t": time.time()}
        self._hb_t = 0.0
        self.last_dur = float(CFG.get("hide_after") or 3.0)   # 最近一句原字幕显示时长
        self._hide_job = None
        self._bright = None            # 当前画面是亮底还是暗底（None = 还没判断）

        # 配音：译文念成缅语（dub=true 时才有）
        self.dubber = (Dubber(on_log=lambda s: self.ui_q.put(("log", s)))
                       if CFG.get("dub") else None)
        self._build_ui()
        if CFG["region"]:
            self.frame_border.set_region(CFG["region"], show=bool(CFG.get("frame_on", True)))
        self.root.after(80, self._pump)
        # 上次框过的地方直接沿用：开机即识别即翻译
        if CFG["region"] and API_KEY:
            self.logline("沿用上次框选区域 %s，自动识别并开始翻译…" % (CFG["region"],))
            self.root.after(700, self._auto_boot)
        if CFG.get("start_min", True):
            self.root.after(1200, self._start_minimized)   # 起来就缩到任务栏

    def _build_ui(self):
        bg, fg = "#14181f", "#e6edf3"
        pad = {"padx": 12, "pady": 4}
        tk.Label(self.root, text="字幕实时翻译", bg=bg, fg=fg,
                 font=("Microsoft YaHei", 13, "bold")).pack(anchor="w", padx=12, pady=(12, 2))
        self.lbl_region = tk.Label(self.root, text="区域：未选择", bg=bg, fg="#8b949e",
                                   font=("Microsoft YaHei", 9), justify="left")
        self.lbl_region.pack(anchor="w", padx=12)

        row = tk.Frame(self.root, bg=bg)
        row.pack(fill="x", padx=12, pady=8)
        self.btn_region = tk.Button(row, text="框选区域", command=self.pick_region, width=9)
        self.btn_region.pack(side="left")
        self.btn_test = tk.Button(row, text="试识别", command=self.test_ocr, width=7)
        self.btn_test.pack(side="left", padx=6)
        self.btn_start = tk.Button(row, text="开始翻译", command=self.toggle, width=9,
                                   bg="#238636", fg="white", activebackground="#2ea043")
        self.btn_start.pack(side="left")
        self.btn_pos = tk.Button(row, text="定位字幕", command=self.drag_overlay, width=9)
        self.btn_pos.pack(side="left", padx=6)

        row2 = tk.Frame(self.root, bg=bg)
        row2.pack(fill="x", padx=12, pady=2)
        tk.Button(row2, text="显示原文", command=self.toggle_src, width=9).pack(side="left")
        tk.Button(row2, text="字号+", command=lambda: self.zoom(2), width=7).pack(side="left", padx=6)
        tk.Button(row2, text="字号-", command=lambda: self.zoom(-2), width=7).pack(side="left",
                                                                                 padx=(6, 0))
        tk.Button(row2, text="本地库", command=self.open_memo, width=9).pack(side="left",
                                                                            padx=(6, 0))

        # 所有布尔开关都做成勾选框：点一下立刻生效，并写进 subtitle_config.json
        self._sw_vars, self._sw_labels = {}, {}
        sw = tk.Frame(self.root, bg=bg)
        sw.pack(fill="x", padx=12, pady=(6, 0))
        self._switches = [
            ("text_color_auto", "字色自动"),
            ("hover_plate", "悬浮底板"),
            ("prefer_english", "优先英文"),
            ("tm_enabled", "本地库"),
            ("dub", "配音"),
            ("cpu_priority", "让路性能"),
            ("frame_on", "区域边框"),
            ("topmost", "窗口置顶"),
            ("start_min", "启动最小化"),
            ("display_above", "自动贴上方"),
        ]
        for i, (key, text) in enumerate(self._switches):
            var = tk.BooleanVar(value=bool(CFG.get(key, False)))
            cb = tk.Checkbutton(sw, text=text, variable=var, command=lambda k=key: self._toggle_cfg(k),
                                bg=bg, fg="#c9d1d9", selectcolor="#232a35",
                                activebackground=bg, activeforeground="#ffffff",
                                bd=0, highlightthickness=0, padx=0, pady=0,
                                font=("Microsoft YaHei", 9), anchor="w")
            cb.grid(row=i // 5, column=i % 5, sticky="w", padx=(0, 10), pady=1)
            self._sw_vars[key] = var
            self._sw_labels[key] = text

        self.status = tk.Label(self.root, text="就绪", bg="#0e1116", fg="#8b949e",
                               font=("Consolas", 9), justify="left", anchor="w",
                               wraplength=430, height=2)
        self.status.pack(fill="x", padx=12, pady=(8, 2))

        self.log = tk.Text(self.root, height=6, bg="#0e1116", fg="#9da7b3", font=("Consolas", 9),
                           bd=0, highlightthickness=0, wrap="word", state="disabled")
        self.log.pack(fill="both", expand=True, padx=12, pady=(4, 12))
        self._hb_spin = 0
        self._dup_text, self._dup_n, self._dup_ts = None, 0, ""

        self._refresh_region_label()

    def _topmost_label(self):
        return "置顶：开" if CFG.get("topmost", True) else "置顶：关"

    def toggle_topmost(self):
        """主控窗口置顶开关（勾选框也可以切）；字幕条本身永远置顶"""
        if "topmost" in self._sw_vars:
            self._sw_vars["topmost"].set(not bool(CFG.get("topmost", True)))
            self._toggle_cfg("topmost")
        else:
            CFG["topmost"] = not bool(CFG.get("topmost", True))
            try:
                self.root.attributes("-topmost", CFG["topmost"])
            except Exception:
                pass
            save_cfg()

    def _frame_label(self):
        return "边框：开" if CFG.get("frame_on", True) else "边框：关"

    def toggle_frame(self):
        """屏幕上的淡蓝细线显示/隐藏（勾选框也可以切）"""
        if "frame_on" in self._sw_vars:
            self._sw_vars["frame_on"].set(not bool(CFG.get("frame_on", True)))
            self._toggle_cfg("frame_on")
        else:
            on = not bool(CFG.get("frame_on", True))
            CFG["frame_on"] = on
            save_cfg()
            self.frame_border.set_region(CFG["region"], show=True) if on else self.frame_border.hide()

    def _toggle_cfg(self, key):
        """勾选框 → 配置：改完立刻生效并落盘（不用重启）"""
        val = bool(self._sw_vars[key].get())
        CFG[key] = val
        save_cfg()
        if key == "dub":
            if val and not self.dubber:
                self.dubber = Dubber(on_log=lambda s: self.ui_q.put(("log", s)))
            elif not val and self.dubber:
                try:
                    self.dubber.stop()
                except Exception:
                    pass
                self.dubber = None
        elif key == "tm_enabled":
            self.translator.memo = (Memo(os.path.join(HERE, CFG.get("tm_db") or "tm.db"))
                                    if val else None)
        elif key == "cpu_priority":
            try:
                k32 = ctypes.WinDLL("kernel32", use_last_error=True)
                k32.GetCurrentProcess.restype = ctypes.c_void_p
                k32.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint]
                k32.SetPriorityClass(k32.GetCurrentProcess(), 0x00004000 if val else 0x00000020)
            except Exception:
                pass
        elif key == "frame_on":
            if val:
                self.frame_border.set_region(CFG["region"], show=True)
            else:
                self.frame_border.hide()
        elif key == "topmost":
            try:
                self.root.attributes("-topmost", val)
            except Exception:
                pass
        elif key in ("text_color_auto", "hover_plate", "display_above"):
            self.overlay.apply_style()
            if self.last_mt:
                self.overlay.clear()
                self.overlay.set_text(self.last_mt, self.last_text)
        self.logline("%s：%s" % (self._sw_labels.get(key, key), "开" if val else "关"))

    def open_memo(self):
        """查看本地翻译库：搜原文/译文、看命中和时长、复制"""
        path = os.path.join(HERE, CFG.get("tm_db") or "tm.db")
        win = getattr(self, "_memo_win", None)
        try:
            alive = win is not None and win.winfo_exists()
        except Exception:
            alive = False
        if alive:
            win.reload()
            win.deiconify()
            win.lift()
            return
        self._memo_win = MemoViewer(self.root, path)
        self.logline("打开本地库：%s" % os.path.basename(path))

    def _frame_right(self):
        """屏幕上右键框选区：没在翻译就开始，正在翻译就停"""
        if not CFG["region"]:
            self.logline("还没框选区域，先在面板上点「框选区域」")
            return
        if self.running:
            self.stop()
            self.logline("右键框选区：已停止翻译")
        else:
            self.start()
            self.logline("右键框选区：开始翻译")

    def _frame_right_double(self):
        """连点两下右键 = 退出程序：先收干净浮窗和线程，再关窗口"""
        self.logline("右键双击：准备退出程序…")
        self.running = False
        for fn in (self.frame_border.hide, self.overlay.hide, self._cancel_hide):
            try:
                fn()
            except Exception:
                pass
        if self.dubber:
            try:
                self.dubber.stop()
            except Exception:
                pass
        self.root.after(90, self._quit)

    def _quit(self):
        try:
            self.frame_border.hide()
            self.overlay.hide()
        except Exception:
            pass
        try:
            self.root.destroy()
        except Exception:
            pass

    def _frame_drag(self, on):
        """拖边框时先别抓屏：把 CPU 全留给拖动，松手立刻接着跑"""
        self._drag_pause = bool(on)

    def _frame_commit(self, region):
        """拖完边框松手：记住新区域；正在跑就按新区域继续，不中断翻译"""
        old = CFG.get("region")
        region = [int(v) for v in region]
        if old and [int(v) for v in old] == region:
            return
        CFG["region"] = region
        save_cfg()
        self._region_ver += 1          # 通知 worker 换成新区域
        self._refresh_region_label()
        self.logline("区域调整为 %s（%d×%d）" % (region, region[2], region[3]))
        self.overlay.position()

    def _refresh_region_label(self):
        r = CFG["region"]
        self.lbl_region.configure(
            text=f"区域：{r[0]},{r[1]}  {r[2]}×{r[3]}" if r else "区域：未选择（先点「框选区域」）")

    def logline(self, s):
        """普通日志往下追加；连着来的同一句话不再堆行，原地把 ×N 加一"""
        ts = time.strftime("%H:%M:%S")
        stick = self.log.yview()[1] > 0.99          # 你手动往上翻看历史时，别被顶回底部
        self.log.configure(state="normal")
        if s == self._dup_text:
            self._dup_n += 1
            self.log.delete("lastline", "lastend")
            rest = f"  ×{self._dup_n}" if self._dup_n > 1 else ""
            self.log.insert("lastline", f"[{self._dup_ts}] {s}{rest}\n")
            self.log.mark_set("lastend", "lastline lineend +1c")
        else:
            self._dup_text, self._dup_n, self._dup_ts = s, 1, ts
            pos = self.log.index("end-1c linestart")     # 心跳行永远在最后，新日志插在它前面
            self.log.mark_set("lastline", pos)
            self.log.mark_gravity("lastline", "left")
            self.log.insert(pos, f"[{ts}] {s}\n")
            self.log.mark_set("lastend", pos + " lineend +1c")
        self.log.mark_gravity("lastend", "left")
        if int(self.log.index("end-1c").split(".")[0]) > 400:
            self.log.delete("1.0", "100.0")
        if stick:
            self.log.see("end")
        self.log.configure(state="disabled")

    def log_heartbeat(self, s):
        """心跳行原地改写，像 console 里 \r 刷新同一个位置：不堆行，只跳动"""
        spin = "|/-\\"[self._hb_spin % 4]
        self._hb_spin += 1
        ts = time.strftime("%H:%M:%S")
        stick = self.log.yview()[1] > 0.99
        self.log.configure(state="normal")
        a = self.log.index("end-1c linestart")
        self.log.delete(a, "end-1c")
        self.log.insert(a, f"[{ts}] {s}  {spin}")
        if int(self.log.index("end-1c").split(".")[0]) > 400:
            self.log.delete("1.0", "100.0")
        if stick:
            self.log.see("end")
        self.log.configure(state="disabled")

    def _get_ocr(self):
        with self.ocr_lock:
            if self.ocr_engine is None:
                self.ocr_engine = Ocr()
            return self.ocr_engine

    def test_ocr(self):
        """抓一次当前区域并识别，用来校准框选位置"""
        if not CFG["region"]:
            self.logline("请先框选字幕区域")
            return
        r = CFG["region"]

        def run():
            import mss
            try:
                with mss.mss() as sct:
                    shot = sct.grab({"left": r[0], "top": r[1], "width": r[2], "height": r[3]})
                img = Image.frombytes("RGB", shot.size, shot.rgb)
                text, ms, lang, _alt, _alt_src = self._get_ocr().read(img)
                self.ui_q.put(("log", f"识别 {ms:.0f}ms [{lang or '无'}]：{text if text else '（区域内没识别到文字）'}"))
            except Exception as e:
                self.ui_q.put(("log", f"识别失败：{e}"))

        self.logline("抓取当前区域识别一次…")
        threading.Thread(target=run, daemon=True).start()

    # ---- 交互
    def pick_region(self):
        if self.running:
            self.stop()
        self.frame_border.hide()            # 全屏变暗框选时先把边框收起来，免得晃眼
        self.root.withdraw()
        self.root.after(120, lambda: Selector(self.root, self._region_done))

    def _region_done(self, region):
        self.root.deiconify()
        if not region:
            self.frame_border.set_region(CFG["region"], show=bool(CFG.get("frame_on", True)))
            self.logline("已取消框选")
            return
        CFG["region"] = region
        save_cfg()                          # 位置不动：重新框选不搬字幕条
        self._region_ver += 1
        self.frame_border.set_region(region, show=bool(CFG.get("frame_on", True)))
        self._refresh_region_label()
        self.overlay.position()             # 只做"别压住新区域"的检查，位置本来就不变
        self.overlay.show()                 # 框过区域了，块就露出来（空字幕也一样能拖）
        self.logline(f"区域已设置 {region}，立即试识别并开始翻译")
        self.root.after(200, self._auto_boot)

    def _auto_boot(self):
        """框选后自动：先识别一次，再直接开跑"""
        self.test_ocr()
        self.root.after(400, self._ensure_running)

    def _ensure_running(self):
        if not self.running and CFG["region"] and API_KEY:
            self.start()

    def drag_overlay(self):
        """字幕条一直可拖，此按钮只是把它亮出来提示一下"""
        if not CFG["region"]:
            self.logline("先框选区域，字幕块才会出现")
            return
        if self.last_mt:
            self.overlay.set_text(self.last_mt, self.last_text)
        else:
            self.overlay.show()
        self.logline("直接按住字幕条拖动即可（整块都能按，不用正好点在字上）")

    def toggle_src(self):
        CFG["show_src"] = not CFG["show_src"]
        save_cfg()
        if self.last_mt:
            self.overlay.clear()
            self.overlay.set_text(self.last_mt, self.last_text)
        self.logline(f"显示原文：{'开' if CFG['show_src'] else '关'}")

    def zoom(self, d):
        CFG["font_size"] = max(10, min(72, CFG["font_size"] + d))
        save_cfg()
        self.overlay.set_font_size(CFG["font_size"])
        if self.last_mt:
            self.overlay.clear()
            self.overlay.set_text(self.last_mt, self.last_text)
        self.logline(f"字号 {CFG['font_size']}（固定不缩放）")

    def toggle(self):
        if self.running:
            self.stop()
        else:
            self.start()

    def start(self):
        if not CFG["region"]:
            self.logline("请先框选字幕区域")
            return
        if not API_KEY:
            self.logline("缺少 API Key：config.json 的 api_key")
            return
        self.running = True
        self.btn_start.configure(text="停止", bg="#da3633")
        self.thread = threading.Thread(target=self._worker, daemon=True)
        self.thread.start()
        self.logline("开始监听，模型 " + CFG["model"])
        if self.translator.memo and self.translator.memo.ok:
            self.logline(f"本地翻译库 {self.translator.memo.count()} 条（命中即跳过 API）")

    def stop(self):
        self.running = False
        self.btn_start.configure(text="开始翻译", bg="#238636")
        self._cancel_hide()
        self.overlay.hide()
        self.hb["state"] = "已停止"
        self.logline("已停止")

    # ---- 后台流水线
    def _worker(self):
        import mss
        # OCR 是重活：把工作线程降到"低于正常"，CPU 吃紧时让播放器先跑
        try:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.GetCurrentThread.restype = ctypes.c_void_p
            k32.SetThreadPriority.argtypes = [ctypes.c_void_p, ctypes.c_int]
            k32.SetThreadPriority(k32.GetCurrentThread(), -1)
        except Exception:
            pass
        ocr = self._get_ocr()
        self.ui_q.put(("log", f"OCR 引擎就绪（{ocr.threads} 线程）"))
        mon = {"left": CFG["region"][0], "top": CFG["region"][1],
               "width": CFG["region"][2], "height": CFG["region"][3]}
        fast = 1.0 / max(2, CFG["poll_fps"])
        slow = 1.0 / max(1, CFG["poll_fps_idle"])
        last_hash = None
        last_proc_hash = None
        last_ocr_at = 0.0
        fails = {}
        last_ocr_text = ""
        last_change = time.time()
        cpu_sum, wall_sum, n_ocr = 0.0, 0.0, 0
        region_px = mon["width"] * mon["height"]

        # 字幕时长跟踪
        cur_text, cur_lang, cur_t0 = "", "", 0.0
        shown_ts, shown_dur = 0.0, 0.0
        req_times = []
        too_big_warned = False
        seen_ver = self._region_ver
        # 生长门：同一句要在两次识别里长得一模一样才翻（长句逐字浮现时不乱翻）
        pend_norm, pend_text, pend_runs, pend_t0, pend_touched = "", "", 0, 0.0, 0.0

        def hb(state, **kw):
            self.hb["state"] = state
            self.hb["t"] = time.time()
            if kw:
                self.hb.update(kw)

        with mss.mss() as sct:
            while self.running:
                t_loop = time.perf_counter()

                # 边框被拖过 → 直接换新区域接着跑，不重启、不断流
                if self._region_ver != seen_ver:
                    seen_ver = self._region_ver
                    r = CFG["region"]
                    mon.update({"left": r[0], "top": r[1],
                                "width": max(8, r[2]), "height": max(6, r[3])})
                    region_px = mon["width"] * mon["height"]
                    last_hash = last_proc_hash = None
                    too_big_warned = False
                    hb("区域已更新 %d×%d" % (mon["width"], mon["height"]))

                # 闸门 1：框选区域过大，连 OCR 都不做
                if region_px > CFG["max_region_px"] or mon["height"] > CFG["max_region_h"]:
                    if not too_big_warned:
                        hb("框选区域过大，已暂停（重新框选小一点）")
                        self.ui_q.put(("log", "框选区域过大：%d×%d，超过上限；不识别也不请求 API"
                                       % (mon["width"], mon["height"])))
                        too_big_warned = True
                    time.sleep(0.4)
                    continue
                too_big_warned = False

                # 正在拖边框：不抓屏不识别，鼠标才跟手
                if self._drag_pause:
                    hb("拖边框，暂停识别")
                    time.sleep(0.04)
                    continue

                try:
                    shot = sct.grab(mon)
                except Exception as e:
                    hb("抓屏失败：%s" % e)
                    time.sleep(0.5)
                    continue
                img = Image.frombytes("RGB", shot.size, shot.rgb)
                now = time.time()
                h = thash(img)
                changed = (h != last_hash)
                if changed:
                    last_hash = h
                    last_change = now
                    hb("画面有变化，准备识别")

                # 只做节流，不等"稳定"：画面动得再厉害，到点也照认
                gap = fast if changed else slow
                if now - last_ocr_at < gap:
                    dt = time.perf_counter() - t_loop
                    if dt < gap:
                        time.sleep(gap - dt)
                    continue

                # 这一帧跟上次认的一模一样，结果必然相同，先省一次 CPU；
                # 但最多省 ocr_force 秒，过了就强制重认（防止被上一帧的结果糊住）
                if h == last_proc_hash and now - last_ocr_at < CFG["ocr_force"]:
                    hb("同一帧，跳过")
                    time.sleep(gap * 0.5)
                    continue

                last_proc_hash = h
                last_ocr_at = now
                c0 = time.process_time()
                w0 = time.perf_counter()
                hb("OCR 识别中")
                text, ocr_ms, lang, alt, alt_src = ocr.read(img)
                cpu_sum += time.process_time() - c0
                wall_sum += time.perf_counter() - w0
                n_ocr += 1
                if n_ocr % 10 == 0:
                    self.ui_q.put(("log", "OCR 均值：墙钟 %.0fms / CPU %.0fms（%d 次）"
                                   % (wall_sum / n_ocr * 1000,
                                      cpu_sum / n_ocr * 1000, n_ocr)))

                # ---- 没识别到文字：原字幕消失，按它显示过的时长隐藏译文
                if not text:
                    hb("OCR 空")
                    if cur_text:
                        dur = time.time() - cur_t0
                        self.last_dur = dur
                        if self.translator.memo:
                            self.translator.memo.set_dur(cur_lang, cur_text, dur)
                        self.ui_q.put(("log", "原字幕显示 %.1fs → 译文按同时长收尾" % dur))
                        cur_text = ""
                        # 原字幕一消失就尽快收译文，只留一点宽限防止某帧误判闪掉；
                        # 以前按"原字幕显示多久"收尾，会把旧译文挂很久
                        self.ui_q.put(("hide_in", CFG["gone_grace"]))
                    else:
                        self.ui_q.put(("hide_in", CFG["hide_after"]))
                    continue

                hb("识别到：" + text[:26], text=text)
                lum = float(np.asarray(img.resize((48, 24)).convert("L")).mean())
                if self._bright is None:
                    self._bright = lum >= CFG["bright_lum"]
                elif self._bright and lum < CFG["dark_lum"]:
                    self._bright = False
                elif (not self._bright) and lum >= CFG["bright_lum"]:
                    self._bright = True
                self.ui_q.put(("log", "识别到[%s]：%s" % (lang or "?", text)))

                # ---- 闸门 2：文字太多（多半是框太大或识别到整屏文本）
                if len(text) > CFG["max_text_len"]:
                    hb("跳过：文字过长(%d 字)" % len(text))
                    continue

                # "同一句"只认整句完全一致：像 0.9 相似度那种模糊判定会把
                # "你别走" 和 "你别走了" 当成一句，新字幕就一直不翻
                if loose_text(text) == loose_text(last_ocr_text):
                    hb("同一句，跳过", text=text)
                    continue

                # 长句容忍一点点 OCR 抖动：字差不多、长度几乎一样，就不再重翻。
                # 短句（<10 字）不适用——"你别走"/"你别走了"这种必须照常翻。
                lt = loose_text(text)
                lt_last = loose_text(last_ocr_text)
                if (len(lt) >= 10 and similar_text(lt, lt_last,
                                                   float(CFG.get("same_ratio", 0.88)))):
                    hb("同一句（长句容许识别抖动），跳过", text=text)
                    continue

                # ---- 生长门：一句长字幕"一字一字"长出来（逐字浮现、OCR 分两段认）时，
                #      每长一点就翻一次会让同一个译文反复改。判断办法：
                #      * 新文本是旧文本的"延长/截短"（前缀关系） → 认定还在长，先不动；
                #        等它安静 grow_hold 秒再翻
                #      * 完全换了另一句 → 只要连续认到 settle_runs 次就翻（延迟就一两帧）
                #      * 一直长就一直等，但从这一串开始算最多 settle_cap 秒，到点照样翻
                nt = loose_text(text)
                now = time.time()
                grow = bool(pend_norm) and (nt.startswith(pend_norm)
                                            or pend_norm.startswith(nt))
                if nt != pend_norm:
                    if grow:
                        pend_norm, pend_text, pend_runs, pend_touched = nt, text, 1, now
                    elif (len(nt) >= 10 and similar_text(nt, pend_norm,
                                                         float(CFG.get("same_ratio", 0.88)))):
                        # 同一句的 OCR 抖动（换了个别字）：还算同一串，不重新起算
                        pend_norm, pend_text = nt, text
                        pend_runs += 1
                        pend_touched = now
                    else:
                        pend_norm, pend_text, pend_runs = nt, text, 1
                        pend_t0 = pend_touched = now
                else:
                    pend_text = text
                    pend_runs += 1
                cap = float(CFG.get("settle_cap", 1.2))
                if grow:
                    wait = (now - pend_touched < float(CFG.get("grow_hold", 0.5))
                            and now - pend_t0 < cap)
                else:
                    wait = (pend_runs < int(CFG.get("settle_runs", 2))
                            and now - pend_t0 < cap)
                if wait:
                    hb("等这句定下来（第 %d 次）" % pend_runs, text=text)
                    continue

                # ---- 闸门 3：请求太密（10 秒内次数上限）
                now = time.time()
                req_times = [x for x in req_times if now - x < 10.0]
                if len(req_times) >= CFG["max_req_10s"]:
                    hb("跳过：请求过密(%d/10s)" % len(req_times))
                    continue
                req_times.append(now)

                # 上一句的显示时长，顺手记进库
                if cur_text and cur_text != text:
                    prev_dur = now - cur_t0
                    self.last_dur = prev_dur
                    if self.translator.memo:
                        self.translator.memo.set_dur(cur_lang, cur_text, prev_dur)

                if text != cur_text:
                    cur_text, cur_lang, cur_t0 = text, lang or "Chinese", now

                hb("翻译中…", text=text)
                self.ui_q.put(("log", "翻译中：" + text))
                t_tr = time.perf_counter()
                res = self.translator.translate(text, lang, alt, alt_src)
                tr_ms = (time.perf_counter() - t_tr) * 1000
                if res["ok"]:
                    last_ocr_text = text
                    fails.pop(text, None)
                    # 翻过的这一版重新作为生长门的起点：后面再长出新内容也会从这时起算
                    pend_norm, pend_text, pend_runs = nt, text, 1
                    pend_t0 = pend_touched = time.time()
                    total = (time.perf_counter() - t_loop) * 1000
                    shown_ts = time.time()
                    # 时长只是"参考"，设上限：旧译文不许长期占屏
                    shown_dur = min(float(CFG.get("max_show", 5.0)),
                                    max(float(res.get("dur") or 0), self.last_dur,
                                        CFG["min_show"]))
                    hb("已显示译文", text=text)
                    self.ui_q.put(("show", (text, res["mt"], ocr_ms, tr_ms,
                                             total, res.get("hit"), lang,
                                             self._bright, shown_dur)))
                else:
                    # 失败不记成\“同一句\”，下次认到还能重试；但同一句最多试 3 次，免得死循环烧钱
                    fails[text] = fails.get(text, 0) + 1
                    if fails[text] >= 3:
                        last_ocr_text = text
                    hb("翻译失败", text=text)
                    self.ui_q.put(("log", "翻译失败(%d/3)：%s" % (fails[text], res.get('error'))))

                # 画面刚变过就高频盯着，静了几秒就降频，省 CPU 给播放器
                interval = fast if (time.time() - last_change) < 3.0 else slow
                dt = time.perf_counter() - t_loop
                if dt < interval:
                    time.sleep(interval - dt)
        self.ui_q.put(("log", "监听已结束"))

    # ---- UI 消息泵
    def _pump(self):
        try:
            while True:
                kind, data = self.ui_q.get_nowait()
                if kind == "show":
                    src, mt, ocr_ms, tr_ms, total, hit, lang, bright, dur = data
                    self._cancel_hide()
                    self.last_text, self.last_mt = src, mt
                    self.overlay.set_text(mt, src, bright)
                    tag = "EN" if lang == "English" else "ZH"
                    mark = " · 本地库" if hit == "db" else (" · 会话缓存" if hit == "mem" else "")
                    self.status.configure(
                        text=f"{tag}{mark} {src}")
                    self.logline(f"[{tag}]{mark} {src}  →  {mt}  "
                                 f"(OCR {ocr_ms:.0f}ms / 翻译 {tr_ms:.0f}ms / 端到端 {total:.0f}ms)")
                    if self.dubber:
                        self.dubber.say(mt, dur)
                elif kind == "hide":
                    self._cancel_hide()
                    self.overlay.hide()
                    self.status.configure(text="等待字幕…")
                elif kind == "hide_in":
                    self._schedule_hide(float(data))
                elif kind == "log":
                    self.logline(data)
        except queue.Empty:
            pass
        # 200ms 心跳：把 worker 的当前处理状态打进日志
        if time.time() - self._hb_t >= 0.2:
            self._hb_t = time.time()
            st = self.hb.get("state", "")
            tx = self.hb.get("text", "")
            # 没在监听时只在状态变化时打一行，别刷屏
            if self.running or st != getattr(self, "_hb_last", ""):
                if tx and ("识别到" in st or "翻译" in st or "已显示" in st or "跳过" in st):
                    line = f"[心跳] {st}  |  {tx[:28]}"
                else:
                    line = f"[心跳] {st}"
                self.log_heartbeat(line)
                self._hb_last = st
        self.root.after(80, self._pump)

    def _cancel_hide(self):
        if self._hide_job:
            try:
                self.root.after_cancel(self._hide_job)
            except Exception:
                pass
            self._hide_job = None

    def _schedule_hide(self, seconds):
        self._cancel_hide()
        ms = int(max(0.0, seconds) * 1000)
        self._hide_job = self.root.after(ms, self._do_hide)

    def _do_hide(self):
        self._hide_job = None
        self.overlay.hide()
        self.status.configure(text="等待字幕…")

    def _start_minimized(self):
        """启动后自动收进任务栏：屏幕上只留细线框和字幕条，点任务栏图标才出面板"""
        try:
            self.root.iconify()
            self.root.update_idletasks()
        except Exception:
            pass
        try:                                    # iconify 偶尔被置顶属性顶掉，直接叫系统最小化
            u = ctypes.windll.user32
            hwnd = ctypes.c_void_p(u.GetAncestor(ctypes.c_void_p(self.root.winfo_id()), 2))
            if hwnd.value and not u.IsIconic(hwnd):
                u.ShowWindow(hwnd, 6)           # SW_MINIMIZE
        except Exception:
            pass

    def run(self):
        self.root.mainloop()


def _selftest():
    """打包后自检：合成中文字幕图 → OCR → 翻译，结果写 selftest.log"""
    import traceback
    from PIL import ImageDraw, ImageFont

    lines = []

    def w(s):
        lines.append(str(s))
        with open(os.path.join(HERE, "selftest.log"), "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")

    try:
        w("HERE=%s" % HERE)
        w("frozen=%s" % getattr(sys, "frozen", False))
        w("key=%s model=%s fallback=%s" % (bool(API_KEY), CFG["model"], CFG["fallback"]))
        CFG["tm_db"] = "_selftest.db"
        for f in ("_selftest.db", "_selftest.db-wal", "_selftest.db-shm"):
            fp = os.path.join(HERE, f)
            if os.path.exists(fp):
                try:
                    os.remove(fp)
                except Exception:
                    pass
        img = Image.new("RGB", (760, 92), (8, 8, 10))
        font = ImageFont.truetype("msyh.ttc", 40)
        ImageDraw.Draw(img).text((16, 20), "这把剑能卖多少钱？", font=font, fill=(240, 240, 240))
        t0 = time.perf_counter()
        ocr = Ocr()
        w("OCR 初始化 %.0fms（%d 线程）" % ((time.perf_counter() - t0) * 1000, ocr.threads))
        c0 = time.process_time()
        text, ms, lang, alt1, alt1_src = ocr.read(img)
        w("OCR -> %r  %.0fms  CPU %.0fms  语种=%s" % (text, ms, (time.process_time() - c0) * 1000, lang))
        tr = Translator()
        r = tr.translate(text, lang or "Chinese", alt1, alt1_src)
        w("MT  -> %s  [%sms ok=%s hit=%s]" % (r.get("mt"), r.get("ms"), r.get("ok"), r.get("hit")))
        # 双语字幕场景：中文在上、英文在下，应该优先取英文
        bi = Image.new("RGB", (900, 120), (6, 6, 8))
        d2 = ImageDraw.Draw(bi)
        d2.text((20, 12), "别开枪，我没恶意。", font=ImageFont.truetype("msyh.ttc", 30), fill=(235, 235, 235))
        d2.text((20, 62), "DON'T SHOOT, I MEAN NO HARM.", font=ImageFont.truetype("arial.ttf", 28), fill=(235, 235, 235))
        t2, ms2, lang2, alt2, alt2_src = ocr.read(bi)
        w("双语图 -> %r  %.0fms  选中=%s  备选=%r(%s)" % (t2, ms2, lang2, alt2, alt2_src))
        r2 = tr.translate(t2, lang2 or "Chinese", alt2, alt2_src)
        w("双语图译文 -> %s" % r2.get("mt"))
        w("库内条数 -> %s" % (tr.memo.count() if tr.memo and tr.memo.ok else "无库"))
        tr2 = Translator()      # 新实例 = 全新内存缓存，只能靠本地库命中
        r3 = tr2.translate(t2, lang2 or "Chinese")
        w("换实例再翻同一句 -> hit=%s  译文=%s" % (r3.get("hit"), r3.get("mt")))
        other_src = "Chinese" if lang2 == "English" else "English"
        other_text = alt2
        other_hit = tr2.memo.get(other_src, other_text) if (tr2.memo and other_text) else None
        w("另一语种(%s)查库 -> %s" % (other_src, (other_hit[0] if other_hit else "未命中")))
        # 严格整句匹配：改一个标点就不能命中
        near = (t2 or "").rstrip(".") + "!"
        r4 = tr2.translate(near, lang2 or "Chinese")
        w("改标点后 -> hit=%s（应为 None，证明不是模糊匹配）" % r4.get("hit"))
        # 显示时长记录与读取
        tr2.memo.set_dur(lang2 or "Chinese", t2, 4.2)
        got = tr2.memo.get(lang2 or "Chinese", t2)
        w("时长记录 -> 读回 %s 秒" % (round(got[1], 1) if got else "无"))
        w("SELFTEST OK")
    except Exception:
        w("EXC:\n" + traceback.format_exc())


if __name__ == "__main__":
    if os.environ.get("ZHMY_SELFTEST"):
        _selftest()
        sys.exit(0)
    if os.environ.get("ZHMY_TTS_TEST"):
        # 只验配音链路：合成一句 → 播放 → 落日志（打包后能查到 edge-tts/miniaudio 是否正常）
        import traceback
        logp = os.path.join(HERE, "tts_test.log")
        lines = []
        def w(s):
            lines.append(s)
            with open(logp, "w", encoding="utf-8") as f:
                f.write("\n".join(lines))
        try:
            d = Dubber(on_log=lambda s: w("LOG: " + s))
            w("可用=%s" % d.ok)
            t0 = time.perf_counter()
            d.say("ဒီဓားက ဘယ်လောက်ရမလဲ။", 2.0)
            time.sleep(6)
            w("耗时 %.2fs  缓存 %d 个  错误 %d"
              % (time.perf_counter() - t0,
                 len(os.listdir(d.cache_dir)) if os.path.isdir(d.cache_dir) else 0,
                 d.err_n))
            w("TTS TEST OK")
        except Exception:
            w("EXC:\n" + traceback.format_exc())
        sys.exit(0)
    App().run()








