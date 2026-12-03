package com.zhmy.dub

import android.content.Context

/** 全部配置丢 SharedPreferences；区域用 0~1 的归一化坐标存，换分辨率/横竖屏都不跑偏 */
object Prefs {
    /** 仓库里不存任何密钥：首次运行请在界面里填入自己的阿里百炼 API Key */
    const val DEFAULT_KEY = ""

    private fun sp(c: Context) = c.getSharedPreferences("cfg", Context.MODE_PRIVATE)

    data class Region(val l: Float, val t: Float, val r: Float, val b: Float)

    fun region(c: Context): Region {
        val s = sp(c)
        return Region(
            s.getFloat("rl", 0.06f), s.getFloat("rt", 0.76f),
            s.getFloat("rr", 0.94f), s.getFloat("rb", 0.90f)
        )
    }

    fun hasRegion(c: Context) = sp(c).getBoolean("has_region", false)

    fun setRegion(c: Context, r: Region) {
        sp(c).edit().putFloat("rl", r.l).putFloat("rt", r.t)
            .putFloat("rr", r.r).putFloat("rb", r.b)
            .putBoolean("has_region", true).apply()
    }

    fun apiKey(c: Context): String = sp(c).getString("key", DEFAULT_KEY) ?: DEFAULT_KEY
    fun setApiKey(c: Context, k: String) = sp(c).edit().putString("key", k.trim()).apply()

    fun model(c: Context): String = sp(c).getString("model", "qwen-mt-flash") ?: "qwen-mt-flash"

    fun fontSize(c: Context): Int = sp(c).getInt("font", 22)
    fun setFontSize(c: Context, v: Int) = sp(c).edit().putInt("font", v).apply()

    fun alpha(c: Context): Float = sp(c).getFloat("alpha", 0.26f)

    fun overlayY(c: Context, def: Int): Int = sp(c).getInt("oy", def)
    fun setOverlayY(c: Context, y: Int) = sp(c).edit().putInt("oy", y).apply()

    fun fullMode(c: Context): Boolean = sp(c).getBoolean("full", false)
    fun setFullMode(c: Context, on: Boolean) = sp(c).edit().putBoolean("full", on).apply()

    fun captureScale(c: Context): Float = sp(c).getFloat("scale", 0.6f)
    fun frameGapMs(c: Context): Long = sp(c).getLong("gap", 320L)
    fun minShowMs(c: Context): Long = sp(c).getLong("min_show", 1200L)
}

