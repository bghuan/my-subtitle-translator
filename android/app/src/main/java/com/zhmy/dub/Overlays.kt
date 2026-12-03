package com.zhmy.dub

import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.PixelFormat
import android.graphics.Rect
import android.graphics.RectF
import android.graphics.drawable.GradientDrawable
import android.os.Handler
import android.os.Looper
import android.text.Layout
import android.text.StaticLayout
import android.text.TextPaint
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.ViewGroup
import android.view.WindowManager
import android.widget.FrameLayout
import android.widget.TextView

/** 屏幕区域换算：0~1 的归一化坐标 <-> 像素矩形 */
object ScreenGeom {
    fun screen(wm: WindowManager): Rect {
        val b = wm.currentWindowMetrics.bounds
        return Rect(0, 0, b.width(), b.height())
    }

    fun regionPx(ctx: Context, wm: WindowManager): Rect {
        val s = screen(wm)
        val r = Prefs.region(ctx)
        return Rect(
            (r.l * s.width()).toInt(), (r.t * s.height()).toInt(),
            (r.r * s.width()).toInt(), (r.b * s.height()).toInt()
        )
    }
}

/** 译文浮窗：一条可拖动的半透明字幕条，空着也常驻，译文可以多行 */
class SubtitleBar(private val ctx: Context, private val wm: WindowManager) {

    private val view = TextView(ctx)
    private val params: WindowManager.LayoutParams
    private val handler = Handler(Looper.getMainLooper())
    private var hideTask: Runnable? = null
    private var attached = false
    private val sw: Int
    private val sh: Int
    private var downRawY = 0f
    private var dragOrigin = 0
    private var pinching = false
    private var pinchSpan0 = 1f
    private var pinchSize0 = 22f
    /** 两行歌词式：新译文进下行，上一行被顶到上行，永远不消失 */
    private var topLine = ""
    private var botLine = ""

    private fun dp(v: Int) = (v * ctx.resources.displayMetrics.density).toInt()

    init {
        val s = ScreenGeom.screen(wm)
        sw = s.width(); sh = s.height()
        view.apply {
            gravity = Gravity.CENTER_HORIZONTAL
            maxLines = 4                       // 两行歌词，各自太长时会再折一行
            isSingleLine = false
            ellipsize = android.text.TextUtils.TruncateAt.END
            setPadding(dp(14), dp(9), dp(14), dp(9))
            minHeight = dp(38)                 // 空字幕时也留出抓手高度，照样能拖
            textSize = Prefs.fontSize(ctx).toFloat()
            setTextColor(Color.WHITE)         // 黑底白字：字色固定白
            background = plate()
            setOnTouchListener { _, e -> touch(e) }
        }
        params = WindowManager.LayoutParams(
            sw - dp(24), ViewGroup.LayoutParams.WRAP_CONTENT,
            WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
                    WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN,
            PixelFormat.TRANSLUCENT
        ).apply {
            gravity = Gravity.TOP or Gravity.START
            x = dp(12)
            y = Prefs.overlayY(ctx, (sh * 0.84f).toInt())
        }
    }

    /** 黑底白字：底板用黑色，透明度调低一点，别把画面压得太死 */
    private fun plate(): GradientDrawable = GradientDrawable().apply {
        cornerRadius = dp(10).toFloat()
        setColor(Color.argb((Prefs.alpha(ctx) * 255).toInt(), 0, 0, 0))
    }

    /** 上行 + 下行拼成一个 TextView；只有一行内容时就只显示那行 */
    private fun render() {
        view.text = when {
            topLine.isBlank() && botLine.isBlank() -> ""
            topLine.isBlank() -> botLine
            botLine.isBlank() -> topLine
            else -> topLine + "\n" + botLine
        }
    }

    private fun touch(e: MotionEvent): Boolean {
        when (e.actionMasked) {
            MotionEvent.ACTION_DOWN -> {
                downRawY = e.rawY
                dragOrigin = params.y
                pinching = false
                return true
            }
            MotionEvent.ACTION_POINTER_DOWN -> {
                // 两指落在字幕上：捏合改字号
                if (e.pointerCount >= 2) {
                    pinching = true
                    pinchSpan0 = spanOf(e).coerceAtLeast(8f)
                    pinchSize0 = view.textSize / ctx.resources.displayMetrics.scaledDensity
                }
                return true
            }
            MotionEvent.ACTION_MOVE -> {
                if (pinching && e.pointerCount >= 2) {
                    val f = spanOf(e) / pinchSpan0
                    val size = (pinchSize0 * f).coerceIn(16f, 76f)
                    view.textSize = size
                    view.post {
                        try {
                            clamp()
                            if (attached) wm.updateViewLayout(view, params)
                        } catch (_: Exception) {
                        }
                    }
                    return true
                }
                if (pinching) return true
                params.y = (dragOrigin + (e.rawY - downRawY)).toInt()
                clamp()
                if (attached) wm.updateViewLayout(view, params)
                return true
            }
            MotionEvent.ACTION_POINTER_UP -> {
                if (pinching) {
                    val v = Math.round(view.textSize / ctx.resources.displayMetrics.scaledDensity)
                        .coerceIn(16, 76)
                    Prefs.setFontSize(ctx, v)
                    Bus.log("字幕字号：" + v + "（捏合）")
                    pinching = false
                    downRawY = e.rawY
                    dragOrigin = params.y
                }
                return true
            }
            MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                if (!pinching) Prefs.setOverlayY(ctx, params.y)
                pinching = false
                return true
            }
        }
        return false
    }

    private fun spanOf(e: MotionEvent): Float {
        val dx = e.getX(0) - e.getX(1)
        val dy = e.getY(0) - e.getY(1)
        return Math.hypot(dx.toDouble(), dy.toDouble()).toFloat()
    }

    /** 不许压住原字幕：进了区域就弹到最近的一侧 */
    private fun clamp() {
        val reg = ScreenGeom.regionPx(ctx, wm)
        val h = view.height.coerceAtLeast(dp(30))
        params.y = params.y.coerceIn(0, (sh - h).coerceAtLeast(0))
        val top = params.y
        val bottom = top + h
        if (bottom > reg.top - dp(6) && top < reg.bottom + dp(6)) {
            params.y = if ((top + bottom) / 2 < (reg.top + reg.bottom) / 2)
                (reg.top - h - dp(6)).coerceAtLeast(0)
            else
                (reg.bottom + dp(6)).coerceAtMost((sh - h).coerceAtLeast(0))
        }
    }

    fun show(mt: String, darkText: Boolean, durMs: Long) {
        handler.post {
            // 歌词式滚动：旧的下行顶到上行，新的写下行；空串（比如全屏翻译回来）只恢复窗口，不动内容
            if (mt.isNotBlank()) {
                topLine = botLine
                botLine = mt.trim()
            }
            render()
            view.setTextColor(Color.WHITE)
            view.textSize = Prefs.fontSize(ctx).toFloat()
            view.background = plate()
            view.visibility = View.VISIBLE
            try {
                if (!attached) {
                    wm.addView(view, params)
                    attached = true
                } else {
                    wm.updateViewLayout(view, params)
                }
                view.post {
                    try {
                        clamp()
                        if (attached) wm.updateViewLayout(view, params)
                    } catch (_: Exception) {
                    }
                }
            } catch (e: Exception) {
                // 悬浮窗权限被撤、或服务正在销毁，别让一次上屏把整个服务崩掉
                attached = false
                Bus.log("字幕条上屏失败：" + (e.message ?: "无悬浮窗权限"))
            }
        }
    }

    /** 当前窗口占的屏幕矩形：全屏翻译时要把这块盖掉，避免翻译自己的译文 */
    fun bounds(): Rect? {
        if (!attached || view.width <= 0) return null
        return Rect(params.x, params.y, params.x + view.width, params.y + view.height)
    }

    /** 原字幕消失时也不清空：字幕永远保持（用户要求旧字幕一直挂着） */
    fun hide() {
        handler.post {
            view.visibility = View.VISIBLE
        }
    }

    fun refreshStyle() {
        handler.post {
            view.textSize = Prefs.fontSize(ctx).toFloat()
            view.background = plate()
            if (attached) wm.updateViewLayout(view, params)
        }
    }

    fun detach() {
        handler.post {
            hideTask?.let { handler.removeCallbacks(it) }
            if (attached) {
                try { wm.removeView(view) } catch (_: Exception) {}
                attached = false
            }
        }
    }
}

/** 框选字幕区域：全屏半透明蒙层，手指拖出矩形，确认即生效 */
class RegionPicker(private val ctx: Context, private val wm: WindowManager,
                   private val onDone: (Prefs.Region?) -> Unit) {

    private val root = FrameLayout(ctx)
    private val rv = RegionView(ctx)
    private var closed = false
    private val lp = WindowManager.LayoutParams(
        ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT,
        WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
        WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
                WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN or
                WindowManager.LayoutParams.FLAG_LAYOUT_NO_LIMITS,
        PixelFormat.TRANSLUCENT
    )

    private lateinit var okBtn: TextView
    private lateinit var redoBtn: TextView

    private fun dp(v: Int) = (v * ctx.resources.displayMetrics.density).toInt()

    init {
        root.addView(rv, FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))

        val row = FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
            gravity = Gravity.TOP or Gravity.CENTER_HORIZONTAL
            topMargin = dp(64)
        }

        val bar = android.widget.LinearLayout(ctx).apply { orientation = android.widget.LinearLayout.HORIZONTAL }
        okBtn = chip("✔ 就用这块", 0xFF1F6FEB.toInt())
        redoBtn = chip("✖ 重画", 0xFF3A4250.toInt())
        okBtn.alpha = 0.45f
        bar.addView(okBtn)
        bar.addView(redoBtn)
        root.addView(bar, row)

        val hint = TextView(ctx).apply {
            text = "在字幕出现的位置拖一个框，框住那行字"
            setTextColor(Color.WHITE)
            textSize = 13f
            setPadding(dp(14), dp(8), dp(14), dp(8))
            background = GradientDrawable().apply {
                cornerRadius = dp(8).toFloat()
                setColor(0xCC0B0D11.toInt())
            }
        }
        root.addView(hint, FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
            gravity = Gravity.TOP or Gravity.CENTER_HORIZONTAL
            topMargin = dp(16)
        })

        okBtn.setOnClickListener {
            val rect = rv.rectPx() ?: return@setOnClickListener
            val s = ScreenGeom.screen(wm)
            val r = Prefs.Region(
                rect.left / s.width().toFloat(), rect.top / s.height().toFloat(),
                rect.right / s.width().toFloat(), rect.bottom / s.height().toFloat()
            )
            Prefs.setRegion(ctx, r)
            close(r)
        }
        redoBtn.setOnClickListener {
            rv.reset()
            okBtn.alpha = 0.45f
        }

        try {
            wm.addView(root, lp)
            Bus.log("框选：拖出一个框住字幕的矩形，点「就用这块」保存")
        } catch (e: Exception) {
            Bus.log("框选失败：" + (e.message ?: "拿不到悬浮窗权限"))
        }
    }

    private fun chip(text: String, color: Int) = TextView(ctx).apply {
        this.text = text
        setTextColor(Color.WHITE)
        textSize = 14f
        setPadding(dp(14), dp(9), dp(14), dp(9))
        background = GradientDrawable().apply {
            cornerRadius = dp(18).toFloat()
            setColor(color)
        }
        val m = ViewGroup.MarginLayoutParams(
            ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT)
        m.marginEnd = dp(8)
        layoutParams = m
    }

    private fun close(r: Prefs.Region?) {
        if (closed) return
        closed = true
        try { wm.removeView(root) } catch (_: Exception) {}
        onDone(r)
    }

    fun cancel() = close(null)

    /** 画蒙层 + 选框 */
    private inner class RegionView(c: Context) : View(c) {
        private val dim = Paint().apply { color = 0x99000000.toInt() }
        private val fill = Paint().apply { color = 0x22FFFFFF }
        private val border = Paint().apply {
            color = 0xFF4DA3FF.toInt(); style = Paint.Style.STROKE; strokeWidth = dp(2).toFloat()
            isAntiAlias = true
        }
        private val corner = Paint().apply { color = 0xFF4DA3FF.toInt() }
        private var sx = 0f; private var sy = 0f; private var ex = 0f; private var ey = 0f
        private var drawing = false

        fun rectPx(): Rect? {
            val l = minOf(sx, ex).toInt(); val t = minOf(sy, ey).toInt()
            val r = maxOf(sx, ex).toInt(); val b = maxOf(sy, ey).toInt()
            if (r - l < dp(60) || b - t < dp(20)) return null
            return Rect(l, t, r, b)
        }

        fun reset() { drawing = false; sx = 0f; sy = 0f; ex = 0f; ey = 0f; invalidate() }

        override fun onDraw(canvas: Canvas) {
            canvas.drawPaint(dim)
            val rect = rectPx()
            if (rect != null) {
                canvas.drawRect(rect, fill)
                canvas.drawRect(rect, border)
                val h = dp(6).toFloat()
                for (x in listOf(rect.left.toFloat(), rect.right.toFloat()))
                    for (y in listOf(rect.top.toFloat(), rect.bottom.toFloat()))
                        canvas.drawCircle(x, y, h, corner)
            }
        }

        override fun onTouchEvent(e: MotionEvent): Boolean {
            when (e.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    sx = e.x; sy = e.y; ex = e.x; ey = e.y; drawing = true; invalidate()
                }
                MotionEvent.ACTION_MOVE -> {
                    if (drawing) { ex = e.x; ey = e.y; invalidate() }
                }
                MotionEvent.ACTION_UP -> {
                    if (drawing) {
                        ex = e.x; ey = e.y; drawing = false; invalidate()
                        okBtn.alpha = if (rectPx() != null) 1f else 0.45f
                        Bus.hb(if (rectPx() != null) "框选完成，点「就用这块」" else "框太小，再拖一次")
                    }
                }
            }
            return true
        }
    }
}

/**
 * 框选区域的边框：常驻屏幕，1dp、低透明度，尽量不干扰画面。
 * 按在区域中间 = 整体移动；按在边/角附近 = 改大小（判定范围给得宽，不用精准按线）；
 * 双指捏合 = 等比缩放区域。
 */
class RegionBox(private val ctx: Context, private val wm: WindowManager,
                private val onChange: () -> Unit) {

    private val m = dp(10)                 // 窗口比区域大一圈，按偏一点也算按到了
    private var l = 0; private var t = 0; private var r = 0; private var b = 0
    private var sw = 0; private var sh = 0
    private var attached = false
    private var mode = 0                   // 0 空  1 整体移动  2 左边  3 右边  4 上边  5 下边
    private var pinching = false
    private var dirty = false
    private var downRawX = 0f; private var downRawY = 0f
    private var l0 = 0; private var t0 = 0; private var r0 = 0; private var b0 = 0
    private var edgeL = false; private var edgeR = false
    private var edgeT = false; private var edgeB = false
    private var span0 = 0f; private var cx0 = 0f; private var cy0 = 0f

    private val view = object : View(ctx) {
        override fun onDraw(canvas: Canvas) {
            val inset = m.toFloat()
            canvas.drawRoundRect(RectF(inset, inset, width - inset, height - inset),
                dp(4).toFloat(), dp(4).toFloat(), border)
        }
    }

    private val border = Paint().apply {
        color = 0x4D4DA3FF; style = Paint.Style.STROKE
        strokeWidth = dp(1).toFloat(); isAntiAlias = true
    }

    private val params = WindowManager.LayoutParams(
        10, 10, WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
        WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
                WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN,
        PixelFormat.TRANSLUCENT
    ).apply { gravity = Gravity.TOP or Gravity.START }

    private fun dp(v: Int) = (v * ctx.resources.displayMetrics.density).toInt()

    init {
        view.setOnTouchListener { _, e -> touch(e) }
    }

    fun show() {
        reload()
        if (!attached) {
            try {
                wm.addView(view, params); attached = true
            } catch (e: Exception) {
                Bus.log("边框上屏失败：" + (e.message ?: "无悬浮窗权限"))
            }
        }
        push()
    }

    /** 转屏/改分辨率后重新读一次坐标 */
    fun reload() {
        val s = ScreenGeom.screen(wm)
        sw = s.width(); sh = s.height()
        val reg = ScreenGeom.regionPx(ctx, wm)
        l = reg.left; t = reg.top; r = reg.right; b = reg.bottom
        push()
    }

    fun detach() {
        if (attached) {
            try { wm.removeView(view) } catch (_: Exception) {}
            attached = false
        }
    }

    private fun push() {
        val w = (r - l) + 2 * m
        val h = (b - t) + 2 * m
        params.x = l - m
        params.y = t - m
        params.width = w
        params.height = h
        if (attached) {
            try { wm.updateViewLayout(view, params) } catch (_: Exception) {}
        }
        view.invalidate()
    }

    private fun span(e: MotionEvent): Float {
        val dx = e.getX(0) - e.getX(1)
        val dy = e.getY(0) - e.getY(1)
        return Math.hypot(dx.toDouble(), dy.toDouble()).toFloat()
    }

    private fun midX(e: MotionEvent): Float = params.x + (e.getX(0) + e.getX(1)) / 2f
    private fun midY(e: MotionEvent): Float = params.y + (e.getY(0) + e.getY(1)) / 2f

    /** 按下的点算不算"贴着边"：判定带宽给足，中间留给整体移动 */
    private fun decideEdges(x: Float, y: Float) {
        // 左右各留不超过 1/4、上下各留不超过 1/3，中间那块永远是整体移动
        val hx = minOf(dp(48), (r - l) / 4).coerceAtLeast(1)
        val hy = minOf(dp(44), (b - t) / 3).coerceAtLeast(1)
        edgeL = x <= l + hx
        edgeR = x >= r - hx
        edgeT = y <= t + hy
        edgeB = y >= b - hy
        mode = when {
            edgeL && edgeT -> 2
            edgeR && edgeT -> 3
            edgeL && edgeB -> 4
            edgeR && edgeB -> 5
            edgeL -> 2
            edgeR -> 3
            edgeT -> 4
            edgeB -> 5
            else -> 1                // 中间：整体移动
        }
    }

    private fun touch(e: MotionEvent): Boolean {
        when (e.actionMasked) {
            MotionEvent.ACTION_DOWN -> {
                downRawX = e.rawX; downRawY = e.rawY
                l0 = l; t0 = t; r0 = r; b0 = b
                decideEdges(downRawX, downRawY)
                pinching = false
                dirty = false
                return true
            }
            MotionEvent.ACTION_POINTER_DOWN -> {
                if (e.pointerCount >= 2) {
                    l0 = l; t0 = t; r0 = r; b0 = b
                    span0 = span(e).coerceAtLeast(10f)
                    cx0 = midX(e); cy0 = midY(e)
                    pinching = true
                    dirty = false
                }
                return true
            }
            MotionEvent.ACTION_MOVE -> {
                if (pinching && e.pointerCount >= 2) {
                    val f = (span(e) / span0).coerceIn(0.35f, 3.0f)
                    val minW = dp(120); val minH = dp(36)
                    var nl = (cx0 + (l0 - cx0) * f).toInt().coerceIn(0, sw)
                    var nr = (cx0 + (r0 - cx0) * f).toInt().coerceIn(0, sw)
                    var nt = (cy0 + (t0 - cy0) * f).toInt().coerceIn(0, sh)
                    var nb = (cy0 + (b0 - cy0) * f).toInt().coerceIn(0, sh)
                    if (nr - nl < minW) {
                        val cx = (nl + nr) / 2
                        nl = (cx - minW / 2).coerceAtLeast(0)
                        nr = (nl + minW).coerceAtMost(sw)
                    }
                    if (nb - nt < minH) {
                        val cy = (nt + nb) / 2
                        nt = (cy - minH / 2).coerceAtLeast(0)
                        nb = (nt + minH).coerceAtMost(sh)
                    }
                    l = nl; r = nr; t = nt; b = nb
                    dirty = true
                    push()
                    return true
                }
                val dx = (e.rawX - downRawX).toInt()
                val dy = (e.rawY - downRawY).toInt()
                val minW = dp(120); val minH = dp(36)
                when (mode) {
                    1 -> {                          // 整体移动
                        val nl = (l0 + dx).coerceIn(0, (sw - (r0 - l0)).coerceAtLeast(0))
                        val nt = (t0 + dy).coerceIn(0, (sh - (b0 - t0)).coerceAtLeast(0))
                        l = nl; t = nt; r = nl + (r0 - l0); b = nt + (b0 - t0)
                    }
                    2 -> {
                        l = (l0 + dx).coerceIn(0, r0 - minW)
                        if (edgeT) t = (t0 + dy).coerceIn(0, b0 - minH)
                        if (edgeB) b = (b0 + dy).coerceIn(t0 + minH, sh)
                    }
                    3 -> {
                        r = (r0 + dx).coerceIn(l0 + minW, sw)
                        if (edgeT) t = (t0 + dy).coerceIn(0, b0 - minH)
                        if (edgeB) b = (b0 + dy).coerceIn(t0 + minH, sh)
                    }
                    4 -> t = (t0 + dy).coerceIn(0, b0 - minH)
                    5 -> b = (b0 + dy).coerceIn(t0 + minH, sh)
                }
                dirty = true
                push()
                return true
            }
            MotionEvent.ACTION_POINTER_UP -> {
                // 松一根手指：就地转成单指操作，别跳
                if (e.pointerCount <= 2) {
                    save()
                    l0 = l; t0 = t; r0 = r; b0 = b
                    val idx = if (e.actionIndex == 0) 1 else 0
                    downRawX = params.x + e.getX(idx)
                    downRawY = params.y + e.getY(idx)
                    decideEdges(downRawX, downRawY)
                    pinching = false
                    dirty = false
                }
                return true
            }
            MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                if (mode != 0 || pinching) save()
                mode = 0
                pinching = false
                return true
            }
        }
        return false
    }

    private fun save() {
        if (!dirty) return
        dirty = false
        Prefs.setRegion(ctx, Prefs.Region(
            l.toFloat() / sw, t.toFloat() / sh,
            r.toFloat() / sw, b.toFloat() / sh))
        Bus.log("区域已调整：" + (r - l) + "×" + (b - t))
        onChange()
    }
}

/**
 * 一次性全屏翻译的覆盖层：把每一行的缅文直接盖在原来那行字上，
 * 底衬用采样出来的原背景色，不透明地盖住原文；点屏幕任意处即关闭。
 */
class FullSnapOverlay(private val ctx: Context, private val wm: WindowManager,
                      private val onClose: () -> Unit) {

    /** 一行：screen 像素坐标 + 译文 + 底色 + 字色 */
    data class Item(val box: RectF, val mt: String, val bg: Int, val ink: Int)

    private val view = SnapView(ctx)
    private var attached = false
    private var items: List<Item> = emptyList()
    private var ver = 0
    private var sw = 0
    private var sh = 0

    private fun dp(v: Int) = (v * ctx.resources.displayMetrics.density).toInt()

    private val params = WindowManager.LayoutParams(
        ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT,
        WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
        WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
                WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN or
                WindowManager.LayoutParams.FLAG_LAYOUT_NO_LIMITS,
        PixelFormat.TRANSLUCENT
    ).apply {
        gravity = Gravity.TOP or Gravity.START
        x = 0; y = 0
    }

    fun show(list: List<Item>) {
        items = list
        ver++
        val s = ScreenGeom.screen(wm)
        sw = s.width(); sh = s.height()
        view.invalidate()
        if (!attached) {
            try {
                wm.addView(view, params)
                attached = true
            } catch (e: Exception) {
                Bus.log("全屏译文上屏失败：" + (e.message ?: "无悬浮窗权限"))
            }
        }
    }

    fun close() = detach(true)

    fun detach(notify: Boolean) {
        if (attached) {
            try { wm.removeView(view) } catch (_: Exception) {}
            attached = false
        }
        if (notify) onClose()
    }

    private class SnapDraw(val layout: StaticLayout, val rect: RectF, val bg: Int)

    private inner class SnapView(c: Context) : View(c) {

        private var draws: List<SnapDraw> = emptyList()
        private var builtFor = -1

        private fun build() {
            val list = ArrayList<SnapDraw>(items.size)
            for (it in items) {
                val w = it.box.width()
                val fs = (it.box.height() * 0.92f)
                if (w < dp(24) || fs < dp(8)) continue
                val tp = TextPaint().apply {
                    isAntiAlias = true
                    textSize = fs
                    color = it.ink
                }
                val layout = StaticLayout.Builder
                    .obtain(it.mt, 0, it.mt.length, tp, w.toInt())
                    .setAlignment(Layout.Alignment.ALIGN_CENTER)
                    .setIncludePad(false)
                    .setLineSpacing(0f, 1.05f)
                    .setMaxLines(4)
                    .build()
                val h = layout.height
                // 翻译比原文长的时候往上长，不去压下面一行
                val top = (it.box.bottom - h - dp(3))
                val rect = RectF(
                    (it.box.left - dp(4)).coerceAtLeast(0f),
                    top.coerceAtLeast(0f),
                    (it.box.right + dp(4)).coerceAtMost(sw.toFloat()),
                    (it.box.bottom + dp(2)).coerceAtMost(sh.toFloat())
                )
                list.add(SnapDraw(layout, rect, it.bg))
            }
            draws = list
            builtFor = ver
        }

        private val bgPaint = Paint().apply { isAntiAlias = true; style = Paint.Style.FILL }

        override fun onDraw(canvas: Canvas) {
            if (builtFor != ver) build()
            for (d in draws) {
                bgPaint.color = d.bg
                canvas.drawRoundRect(d.rect, dp(3).toFloat(), dp(3).toFloat(), bgPaint)
                canvas.save()
                canvas.translate(d.rect.left + dp(4), d.rect.top + dp(1))
                d.layout.draw(canvas)
                canvas.restore()
            }
        }

        override fun onTouchEvent(e: MotionEvent): Boolean {
            if (e.actionMasked == MotionEvent.ACTION_UP) {
                Bus.log("全屏翻译：点了一下，关闭")
                close()
            }
            return true
        }
    }
}


