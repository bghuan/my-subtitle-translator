package com.zhmy.dub

import android.content.Context

/** 活动 <-> 服务 的单进程通知口；服务里所有日志都从这里冒出来 */
object Bus {
    @Volatile var log: ((String) -> Unit)? = null          // 普通日志（往下追加）
    @Volatile var state: ((String) -> Unit)? = null        // 心跳（原地刷新最后一行）

    fun log(s: String) { log?.invoke(s) }
    fun hb(s: String) { state?.invoke(s) }
}
