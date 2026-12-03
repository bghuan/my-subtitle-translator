package com.zhmy.dub

import android.graphics.Bitmap
import android.graphics.Rect
import com.google.android.gms.tasks.Tasks
import com.google.mlkit.vision.common.InputImage
import com.google.mlkit.vision.text.Text
import com.google.mlkit.vision.text.TextRecognition
import com.google.mlkit.vision.text.TextRecognizer
import com.google.mlkit.vision.text.chinese.ChineseTextRecognizerOptions
import java.util.concurrent.TimeUnit

/** OCR 出来的一行：文字 + 在 bitmap 里的位置 */
data class OcrLine(val text: String, val box: Rect)

/** 端侧中文 OCR（ML Kit bundled，模型在 APK 里，不联网、不用 Play 服务下载） */
class Ocr {
    private val client: TextRecognizer by lazy {
        TextRecognition.getClient(ChineseTextRecognizerOptions.Builder().build())
    }

    private fun scan(bmp: Bitmap): Text =
        Tasks.await(client.process(InputImage.fromBitmap(bmp, 0)), 6, TimeUnit.SECONDS)

    fun lines(bmp: Bitmap): List<String> =
        scan(bmp).textBlocks.flatMap { it.lines }
            .map { it.text.trim() }
            .filter { it.isNotEmpty() }

    /** 带坐标的行，全屏一次性翻译要按行就地把译文盖回原位置 */
    fun linesWithBox(bmp: Bitmap): List<OcrLine> =
        scan(bmp).textBlocks.flatMap { it.lines }.mapNotNull { ln ->
            val r = ln.boundingBox ?: return@mapNotNull null
            val t = ln.text.trim()
            if (t.isEmpty()) null else OcrLine(t, r)
        }

    fun close() = client.close()
}

/** 一行里有没有汉字 */
fun hasHan(s: String): Boolean {
    for (ch in s) {
        if (ch.code in 0x4E00..0x9FFF || ch.code in 0x3400..0x4DBF) return true
    }
    return false
}

/** 像不像一句英文（避免把 "4K" "EP01" 当成字幕） */
fun looksEnglish(s: String): Boolean {
    val letters = s.count { it.isLetter() && it.code < 128 }
    val words = s.split(' ', '\t').count { w -> w.any { it.isLetter() && it.code < 128 } }
    return letters >= 8 && words >= 2
}

/**
 * 从识别出的多行里挑出该翻的那一句。
 * 中英双语字幕（一行中文一行英文）时优先英文——OCR 对拉丁字母更稳，跟电脑版一个逻辑。
 */
fun pickSubtitle(lines: List<String>): Pair<String, String> {
    if (lines.isEmpty()) return "" to "Chinese"
    val zh = lines.filter { hasHan(it) }
    val en = lines.filter { !hasHan(it) && looksEnglish(it) }
    return when {
        en.isNotEmpty() -> en.maxByOrNull { it.length }!! to "English"
        zh.isNotEmpty() -> zh.maxByOrNull { it.length }!! to "Chinese"
        else -> lines.maxByOrNull { it.length }!! to "Chinese"
    }
}

/**
 * 数字 / 日期 / 时间 / 金额这类行不翻（全屏一次性翻译用）：
 * 纯数字、纯金额、"2026-11-25"、"12:30"、"98.5%"、"EP12" 都算。
 */
fun needSkip(s: String): Boolean {
    val t = s.trim()
    if (t.isEmpty()) return true
    val letters = t.count { it.isLetter() }
    val digits = t.count { it.isDigit() }
    if (letters == 0) return true                       // 纯数字/金额/日期/标点
    if (digits == 0) return false
    // 数字字符占七成以上，基本是表格数字/编号
    val numLike = digits + t.count { it in "+-*/%(），。、:：·—…–¥￥$€元块角分万亿元 " }
    if (numLike >= t.length * 7 / 10 && digits >= 2) return true
    // 典型日期 / 时刻 / 版本号 / 比例
    return Regex("^\\s*(?:\\d{2,4}[-/.年]\\d{1,2}(?:[-/.月]\\d{1,2})?[日]?" +
            "|\\d{1,2}:\\d{2}(?::\\d{2})?" +
            "|\\d+(?:\\.\\d+)?\\s*(?:%|元|块|万|亿|秒|分钟|小时|万元|亿元)?" +
            "|[A-Za-z]{1,4}[-.]?\\d+)\\s*$").matches(t)
}
