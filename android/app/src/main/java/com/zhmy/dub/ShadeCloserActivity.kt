package com.zhmy.dub

import android.app.Activity
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.WindowManager

/**
 * 只干一件事：露一下面（系统会自动把下拉通知栏收起来），220ms 后立刻退场。
 * 全屏翻译要先收起通知栏，否则会抓到通知面板当成画面。
 */
class ShadeCloserActivity : Activity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        try {
            window.setFlags(WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE,
                WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE)
        } catch (_: Exception) {
        }
        Handler(Looper.getMainLooper()).postDelayed({ finish() }, 220)
    }
}
