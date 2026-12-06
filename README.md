# 实时字幕翻译浮窗（中/英 → 缅语）

看视频、看短剧时，把屏幕上的中文字幕（或中英双语字幕）实时认出来、翻成缅语，再用一条**无背景、始终置顶、可整块拖动**的字幕条盖回原位置。附带缅语语音朗读。

两套实现，同一套翻译逻辑：

| 版本 | 目录 | 抓屏/OCR | 显示层 |
| --- | --- | --- | --- |
| Windows 桌面版 | `desktop/` | mss 抓屏 + RapidOCR | 自绘逐像素 alpha 浮窗（`UpdateLayeredWindow`） |
| Android 14 版 | `android/` | MediaProjection + ML Kit 中文 OCR | `TYPE_APPLICATION_OVERLAY` 悬浮字幕条 |

整体数据流：

```
框选区域 ──► 抓屏(mss) ──► RapidOCR ──► 整句比对本地库
                                   ├─ 命中 → 直接用旧译文
                                   └─ 未命中 → qwen-mt 翻译 → 写库
                                                   │
                         Edge TTS 缅语朗读 ◄────────┤
                                                   └──► 逐像素 alpha 浮窗（置顶/可拖/自动配色）
```

## 功能

- **框选即用**：框一次字幕条，立刻试识别 + 自动开始翻译；下次启动沿用上次区域，自动开跑。
- **淡蓝细线标区域**：屏幕上用 2px 淡蓝线标出正在识别的区域（四角无方块）。拖中段平移、拖靠近四角处缩放；线很细但抓取带宽 10px，线以外完全点穿，松手立刻按新区域接着跑。可用「边框：开/关」隐藏。
- **同一句不反复重翻**：识别文本只是多几个字（逐字浮现、OCR 分两段认）时，等它安静 0.5 秒再翻；长句允许 ≤2 字、相似度 ≥0.88 的识别抖动，不会出现"一句话换三四种译文"。
- **优先英文**：中英双语字幕时优先用英文原文去翻译（OCR 对英文更准），没有英文才用中文。
- **不等"画面稳定"**：到点就认。抓屏指纹只用来省 CPU（最多 1.5 秒强制重认一次），不会出现"字幕在动就一直不翻"。
- **显示时长跟原字幕**：记录原字幕停留时间，译文按同一时长收尾；原字幕消失 0.45 秒内收掉，新句立刻替换；最长 6 秒保险丝。
- **本地翻译库**：SQLite 保存「整句原文 → 整句译文」，中英两版原文都存，**完全一致才命中**，命中即跳过 API。
- **异常闸门**：区域过大 / 单句文字过长 / 请求过密 / 识别为空 / 同一句重复 → 不发 API，避免烧钱。
- **配色自适应**：亮底黑字、暗底白字（带滞后防抖）；OCR 同时判定明暗。
- **缅语配音**：Edge TTS（`my-MM-NilarNeural` 女声，免费无 key），长句按剩余时长自动提速念完；台词密集才提速，空闲就慢慢念；新句到达 0.2 秒内掐断旧句。
- **低调占用**：进程与 OCR 线程降到"低于正常"优先级，给播放器让路；画面静止时降频抓屏。

## 桌面版快速开始

```powershell
cd desktop
pip install -r requirements.txt

copy config.example.json config.json
# 编辑 config.json，把 api_key 换成你自己的阿里百炼 DashScope Key

python subtitle_translate.py
```

首次启动会加载 OCR 模型（慢几秒），之后：

1. 点【框选区域】，屏幕变暗后框住字幕条，松手；
2. 程序自动试识别一次并开始翻译；
3. 拖字幕条到舒服的位置，位置会被记住（重新框选区域不会把它搬回默认位）。

控制面板右侧有【置顶：开/关】按钮，只影响控制面板；字幕条本身永远置顶。

详细说明见 [`desktop/USAGE.md`](desktop/USAGE.md)。

## Android 版快速开始

```powershell
cd android
$env:JAVA_HOME = "C:\Program Files\Android\Android Studio\jbr"
.\gradlew.bat assembleDebug
# 产物：app/build/outputs/apk/debug/app-debug.apk
```

装好后要开两个权限：**悬浮窗** 和 **屏幕录制（媒体投影）**，然后在 App 里填 API Key、框选字幕条（归一化坐标，换分辨率不跑偏），点开始。

用 Kotlin + MediaProjection + ML Kit（`text-recognition-chinese`）+ 悬浮窗实现；字幕条可拖动，字号/透明度可调。

## 配置

`desktop/subtitle_config.json` 由程序自己维护，默认值都写在 `subtitle_translate.py` 的 `DEFAULTS` 里，常用的几个：

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `region` | `null` | 框选区域 `[x, y, w, h]` |
| `font_size` | `26` | 字幕字号（固定，不随句子长短缩放） |
| `alpha` | `0.0` | 底板不透明度，0 = 只留字 |
| `hover_alpha` | `0.5` | 鼠标悬浮时底板透明度 |
| `min_width` | `500` | 字幕块最小宽度（空字幕也能拖） |
| `prefer_english` | `true` | 双语字幕优先英文 |
| `tm_enabled` | `true` | 启用本地翻译库 `tm.db` |
| `model` / `fallback` | `qwen-mt-flash` / `qwen-mt-plus` | 主/备模型 |
| `dub` | `true` | 译文同时念成缅语 |
| `dub_rush_budget` | `2.5` | 原字幕短于这个秒数才算台词密集，才提速 |
| `gone_grace` | `0.45` | 原字幕消失多久收译文 |
| `max_show` | `6.0` | 译文最长挂多久（保险丝） |
| `frame_on` | `true` | 屏幕上的淡蓝区域边框是否显示 |
| `settle_runs` / `settle_cap` | `2` / `1.2` | 同一句连续认几次才翻 / 最多等多久 |
| `grow_hold` | `0.5` | 这句还在变长时，安静多久才翻 |
| `same_ratio` | `0.88` | 长句（≥10 字）容忍识别抖动的相似度阈值 |
| `poll_fps` / `poll_fps_idle` | `12` / `3` | 有变动 / 静止时的抓屏帧率 |

`config.json`（与程序同目录）只放接口相关：

```json
{
  "api_key": "sk-你的阿里百炼Key",
  "proxy": "",
  "note": "只留在这台机器上"
}
```

## 自检

```powershell
$env:ZHMY_SELFTEST = "1"   # 合成字幕图 → OCR → 翻译 → 查库 → 写 selftest.log
$env:ZHMY_TTS_TEST = "1"   # 只验配音链路，写 tts_test.log
```

打包（onedir）：

```powershell
python -m PyInstaller --noconfirm --clean --onedir --windowed --name ZhMySubtitle `
  --collect-all rapidocr_onnxruntime --collect-all onnxruntime --collect-all edge_tts `
  --collect-all cffi --hidden-import _cffi_backend --hidden-import miniaudio `
  --hidden-import _miniaudio --hidden-import aiohttp desktop\subtitle_translate.py
```

## 关于密钥

仓库里**没有任何 API Key**（`config.json`、`tm.db`、`dub_cache/` 都在 `.gitignore` 里；Android 端的 `Prefs.DEFAULT_KEY` 是空字符串）。自己用的时候填自己的 Key，别提交。

翻译走阿里百炼（DashScope）OpenAI 兼容接口：`https://dashscope.aliyuncs.com/compatible-mode/v1`，模型 `qwen-mt-flash`（失败回落 `qwen-mt-plus`）。按句翻译，一部电影的用量估算见 `desktop/USAGE.md`。

## 已知限制

- qwen-mt 不支持 `system` 角色，术语靠 `terms.json` 的 `terms` 列表注入到用户消息里。
- 缅文必须用 GDI `TextOutW` 渲染（`DrawTextW` 不重排缅文字形）。
- Android 版未在真机长期验证；部分播放器（如带 `FLAG_SECURE` 的）可能抓不到画面。
- OCR 只认横排字幕，竖排/艺术字效果差。

## License

MIT
