package com.zhmy.dub

import android.app.Activity
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.ComponentCallbacks
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.content.res.Configuration
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.PixelFormat
import android.graphics.Rect
import android.graphics.RectF
import android.hardware.display.DisplayManager
import android.hardware.display.VirtualDisplay
import android.media.Image
import android.media.ImageReader
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.os.IBinder
import android.os.Looper
import android.os.SystemClock
import android.view.WindowManager
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

/**
 * 录屏 -> 裁区域 -> 端侧 OCR -> qwen-mt 翻译 -> 悬浮字幕条
 * 全屏翻译是一次性的：抓当前这一帧，逐行翻，把译文直接盖回原文字位置，点一下退出。
 * Android 14 的规矩：必须先 startForeground(mediaProjection) 再 getMediaProjection，
 * 而且同一个 MediaProjection 只能建一个 VirtualDisplay，所以"停止"只挂监听、不拆虚拟屏。
 */
class CaptureService : Service() {

    companion object {
        const val CH = "cap"
        const val ID = 1001
        const val ACTION_START = "com.zhmy.dub.START"
        const val ACTION_STOP = "com.zhmy.dub.STOP"
        const val ACTION_RESUME = "com.zhmy.dub.RESUME"
        const val ACTION_PICK = "com.zhmy.dub.PICK"
        const val ACTION_TEST = "com.zhmy.dub.TEST"
        const val ACTION_STYLE = "com.zhmy.dub.STYLE"
        const val ACTION_FULL = "com.zhmy.dub.FULL"
        const val ACTION_QUIT = "com.zhmy.dub.QUIT"
        const val EXTRA_CODE = "code"
        const val EXTRA_DATA = "data"

        /** 服务活着 */
        @Volatile var running = false

        /** 正在连续识别（没被"停止翻译"挂起） */
        @Volatile var active = false
    }

    private lateinit var wm: WindowManager
    private lateinit var bar: SubtitleBar
    private lateinit var db: TmDb
    private lateinit var ocr: Ocr
    private var picker: RegionPicker? = null
    private var regionBox: RegionBox? = null
    private var snap: FullSnapOverlay? = null
    private var translatedCount = 0

    private var projection: MediaProjection? = null
    private var vd: VirtualDisplay? = null
    private var reader: ImageReader? = null
    private var capThread: HandlerThread? = null
    private var capHandler: Handler? = null
    private val ui = Handler(Looper.getMainLooper())

    private var fullBmp: Bitmap? = null
    private var cropBmp: Bitmap? = null
    private val paint = Paint()

    private var paused = false
    @Volatile private var snapPending = false
    private var shadeTried = false
    @Volatile private var snapping = false

    private var lastProcAt = 0L
    private var lastHash = 0L
    private var blankStreak = 0
    private var failCount = 0
    private var lastText = ""
    private var prevText = ""
    private var prevT0 = 0L
    private var prevDur = 0L
    private var lastBright = false
    private var testOnce = false

    /** 同一段文字、同一个位置，连续停留太久 → 判定成界面固定文字（标题/分类/关注/点赞数…），不翻 */
    private val seenMap = HashMap<String, LongArray>()
    private val uiTexts = HashSet<String>()

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        wm = getSystemService(WindowManager::class.java)
        bar = SubtitleBar(this, wm)
        regionBox = RegionBox(this, wm) { }
        db = TmDb(this)
        ocr = Ocr()
        createChannel()
        registerComponentCallbacks(object : ComponentCallbacks {
            override fun onConfigurationChanged(newConfig: Configuration) {
                if (running) ui.post { rebuildDisplay() }
            }

            override fun onLowMemory() {}
        })
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_START -> {
                startAsForeground()
                @Suppress("DEPRECATION")
                val data = intent.getParcelableExtra(EXTRA_DATA) as? Intent
                val code = intent.getIntExtra(EXTRA_CODE, 0)
                if (data == null || code != Activity.RESULT_OK) {
                    Bus.log("录屏授权无效，退出")
                    stopSelf()
                    return START_NOT_STICKY
                }
                startCapture(code, data)
            }
            ACTION_STOP -> pauseCapture()
            ACTION_RESUME -> resumeCapture()
            ACTION_PICK -> openPicker()
            ACTION_STYLE -> bar.refreshStyle()
            ACTION_FULL -> startSnapshot()
            ACTION_QUIT -> {
                Bus.log("通知里点了退出")
                stopSelf()
            }
            ACTION_TEST -> {
                testOnce = true
                Bus.log("抓屏自检：等下一帧…")
                if (!active) Bus.log("还没开始抓屏，先点「开始翻译」")
            }
        }
        return START_NOT_STICKY
    }

    // ---------------------------------------------------------------- 通知
    private fun createChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val ch = NotificationChannel(CH, "字幕翻译", NotificationManager.IMPORTANCE_LOW)
            ch.setShowBadge(false)
            (getSystemService(NotificationManager::class.java)).createNotificationChannel(ch)
        }
    }

    private fun pi(action: String, code: Int): PendingIntent =
        PendingIntent.getService(this, code,
            Intent(this, CaptureService::class.java).setAction(action),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)

    private fun statusText(): String = when {
        snap != null -> "全屏翻译 · 点屏幕任意处退出"
        paused -> "已停止 · 点开始继续"
        translatedCount <= 0 -> "翻译中 · 等待字幕"
        else -> "翻译中 · 已翻 $translatedCount 句"
    }

    private fun buildNotif(text: String): Notification {
        val startStop = if (paused)
            Notification.Action.Builder(null, "开始翻译", pi(ACTION_RESUME, 11)).build()
        else
            Notification.Action.Builder(null, "停止翻译", pi(ACTION_STOP, 11)).build()
        return Notification.Builder(this, CH)
            .setContentTitle("缅语字幕")
            .setContentText(text.ifBlank { statusText() })
            .setSmallIcon(android.R.drawable.ic_menu_view)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .addAction(startStop)
            .addAction(Notification.Action.Builder(null, "全屏翻译", pi(ACTION_FULL, 12)).build())
            .addAction(Notification.Action.Builder(null, "退出", pi(ACTION_QUIT, 13)).build())
            .build()
    }

    private fun startAsForeground() {
        val n = buildNotif(statusText())
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION)
        } else {
            startForeground(ID, n)
        }
    }

    private fun updateNotif(text: String) {
        try {
            (getSystemService(NotificationManager::class.java)).notify(ID, buildNotif(text))
        } catch (_: Exception) {
        }
    }

    // ---------------------------------------------------------------- 抓屏
    private fun startCapture(code: Int, data: Intent) {
        val mpm = getSystemService(MediaProjectionManager::class.java)
        val p = try {
            mpm.getMediaProjection(code, data)
        } catch (e: Exception) {
            Bus.log("拿不到录屏权限：" + (e.message ?: e.javaClass.simpleName))
            null
        }
        if (p == null) {
            stopSelf()
            return
        }
        projection = p
        p.registerCallback(object : MediaProjection.Callback() {
            override fun onStop() {
                Bus.log("录屏被系统收回（锁屏/切后台常见）")
                stopSelf()
            }
        }, ui)

        capThread = HandlerThread("cap").also { it.start() }
        capHandler = Handler(capThread!!.looper)
        if (!buildDisplay()) {
            stopSelf()
            return
        }
        running = true
        active = true
        paused = false
        Bus.log("开始抓屏（缩放 ${Prefs.captureScale(this)}），本地库 ${db.count()} 条")
        if (!Prefs.hasRegion(this)) {
            Bus.log("还没框选字幕区域，先框一下")
            openPicker()
        } else {
            Bus.hb("等待画面变化")
        }
    }

    private fun buildDisplay(): Boolean {
        val p = projection ?: return false
        val screen = ScreenGeom.screen(wm)
        val scale = Prefs.captureScale(this).coerceIn(0.3f, 1.0f)
        val cw = (screen.width() * scale).toInt().coerceAtLeast(320)
        val chh = (screen.height() * scale).toInt().coerceAtLeast(320)
        val dpi = resources.displayMetrics.densityDpi
        return try {
            reader = ImageReader.newInstance(cw, chh, PixelFormat.RGBA_8888, 2).apply {
                setOnImageAvailableListener({ r -> onFrame(r) }, capHandler)
            }
            vd = p.createVirtualDisplay("zhmy", cw, chh, dpi,
                DisplayManager.VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR,
                reader!!.surface, null, capHandler)
            fullBmp = null
            cropBmp = null
            Bus.log("抓屏 ${cw}×$chh")
            translatedCount = 0
            ui.post {
                bar.show("", false, 0)          // 空字幕也让条常驻，随时能拖
                regionBox?.show()               // 区域边框常驻，可拖可拉
            }
            updateNotif(statusText())
            true
        } catch (e: Exception) {
            Bus.log("建抓屏失败：" + (e.message ?: e.javaClass.simpleName))
            false
        }
    }

    private fun rebuildDisplay() {
        try {
            vd?.release()
            reader?.close()
        } catch (_: Exception) {
        }
        vd = null
        reader = null
        Bus.log("屏幕方向/尺寸变了，重建抓屏")
        if (!buildDisplay()) {
            // 安卓 14 起一个 MediaProjection 只能建一次虚拟屏，转屏后就废了
            paused = true
            active = false
            Bus.log("这台机器不允许重建虚拟屏了，要回 App 重新授权一次")
        }
        ui.post { regionBox?.reload() }
    }

    private fun onFrame(r: ImageReader) {
        val img: Image = try {
            r.acquireLatestImage()
        } catch (e: Exception) {
            return
        } ?: return
        try {
            // 一次性全屏翻译优先：抓这一帧就够
            if (snapPending) {
                snapPending = false
                val shot = cropFrom(img, true)?.copy(Bitmap.Config.ARGB_8888, false) ?: return
                snapping = true
                try {
                    doSnapshot(shot)
                } finally {
                    snapping = false
                    shot.recycle()
                }
                return
            }
            if (paused || snap != null || snapping) return

            val now = SystemClock.elapsedRealtime()
            if (now - lastProcAt < Prefs.frameGapMs(this)) return
            lastProcAt = now
            val crop = cropFrom(img, false) ?: return
            pipeline(crop)
        } catch (e: Throwable) {
            Bus.log("帧处理异常：" + (e.message ?: e.javaClass.simpleName))
        } finally {
            img.close()
        }
    }

    /** ImageReader 给的 buffer 每行有 padding，必须按 rowStride 还原；whole=true 拿整屏 */
    private fun cropFrom(img: Image, whole: Boolean = false): Bitmap? {
        val plane = img.planes[0] ?: return null
        val pix = plane.pixelStride
        val row = plane.rowStride
        val paddedW = img.width + (row - pix * img.width) / pix
        var full = fullBmp
        if (full == null || full.width != paddedW || full.height != img.height) {
            full = Bitmap.createBitmap(paddedW, img.height, Bitmap.Config.ARGB_8888)
            fullBmp = full
        }
        plane.buffer.rewind()
        full.copyPixelsFromBuffer(plane.buffer)

        val src = if (whole) {
            RectF(0f, 0f, img.width.toFloat(), img.height.toFloat())
        } else {
            val reg = Prefs.region(this)
            RectF(
                (reg.l * img.width).coerceIn(0f, img.width - 4f),
                (reg.t * img.height).coerceIn(0f, img.height - 4f),
                (reg.r * img.width).coerceIn(4f, img.width.toFloat()),
                (reg.b * img.height).coerceIn(4f, img.height.toFloat())
            )
        }
        if (src.width() < 4f || src.height() < 4f) return null

        val w = src.width().toInt()
        val h = src.height().toInt()
        var crop = cropBmp
        if (crop == null || crop.width != w || crop.height != h) {
            crop = Bitmap.createBitmap(w, h, Bitmap.Config.ARGB_8888)
            cropBmp = crop
        }
        val srcRect = Rect(src.left.toInt(), src.top.toInt(), src.right.toInt(), src.bottom.toInt())
        Canvas(crop).drawBitmap(full, srcRect, RectF(0f, 0f, w.toFloat(), h.toFloat()), paint)
        if (whole) {
            // 整屏抓屏连自己的字幕条、区域边框都会抓到，先盖掉，免得翻译自己的译文
            val cover = Paint()
            val scr = ScreenGeom.screen(wm)
            val kx = crop.width.toFloat() / scr.width()
            val ky = crop.height.toFloat() / scr.height()
            bar.bounds()?.let {
                cover.color = 0xFF000000.toInt()
                Canvas(crop).drawRect(it.left * kx, it.top * ky,
                    it.right * kx, it.bottom * ky, cover)
            }
            regionBoxPx()?.let { rb ->
                val pad = 6
                cover.color = coverColor(crop, rb, kx, ky, pad)   // 用附近背景色盖，别留一条黑
                Canvas(crop).drawRect((rb.left - pad) * kx, (rb.top - pad) * ky,
                    (rb.right + pad) * kx, (rb.bottom + pad) * ky, cover)
            }
        }
        return crop
    }

    private fun regionBoxPx(): Rect? {
        if (!Prefs.hasRegion(this)) return null
        return ScreenGeom.regionPx(this, wm)
    }

    // ---------------------------------------------------------------- 全屏一次性翻译
    private fun startSnapshot() {
        if (projection == null || reader == null) {
            Bus.log("还没录屏：回 App 点「开始翻译」授权一次，再点全屏翻译")
            Bus.hb("请回 App 授权录屏")
            return
        }
        if (snap != null) {
            Bus.log("全屏译文已经在屏幕上，点一下就退出")
            return
        }
        if (paused) resumeCapture()
        try {
            // 尽力把下拉通知栏收起来（有些系统/机型不认这条广播，后面还有检查兜底）
            sendBroadcast(Intent(Intent.ACTION_CLOSE_SYSTEM_DIALOGS))
        } catch (_: Exception) {
        }
        shadeTried = false
        snapPending = false
        Bus.log("全屏翻译：先收起通知栏，1 秒后抓这一帧")
        Bus.hb("全屏翻译：收起通知栏")
        updateNotif("全屏翻译 · 准备中")
        ui.postDelayed({ snapPending = true }, 1000)
    }

    /** 逐行识别 -> 逐行翻译 -> 把译文按原位置盖回去 */
    private fun doSnapshot(shot: Bitmap) {
        val scr = ScreenGeom.screen(wm)
        val up = if (shot.height < 900)
            Bitmap.createScaledBitmap(shot, shot.width * 2, shot.height * 2, true) else shot

        val found = try {
            ocr.linesWithBox(up)
        } catch (e: Exception) {
            Bus.log("全屏 OCR 出错：" + (e.message ?: e.javaClass.simpleName))
            emptyList()
        }

        // OCR 坐标 -> 整屏像素
        val fx = scr.width().toFloat() / up.width
        val fy = scr.height().toFloat() / up.height
        // 采样背景时用的是 shot 的坐标
        val sx = shot.width.toFloat() / up.width
        val sy = shot.height.toFloat() / up.height

        val cand0 = found.filter {
            !needSkip(it.text) && it.text.length >= 2 && !uiTexts.contains(it.text)
        }
        if (up !== shot) up.recycle()

        // 通知栏没被收走的话，整块面板会被当成画面翻掉，先认出来并放弃这次
        if (found.any {
                it.text.contains("缅语字幕") || it.text.contains("全屏翻译") ||
                        it.text.contains("已翻") || it.text.contains("点开始继续")
            }) {
            if (!shadeTried) {
                shadeTried = true
                Bus.log("全屏翻译：通知栏还在画面里，自动收一下再试")
                Bus.hb("收起通知栏后重试")
                try {
                    startActivity(Intent(this, ShadeCloserActivity::class.java)
                        .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or
                                Intent.FLAG_ACTIVITY_NO_ANIMATION or
                                Intent.FLAG_ACTIVITY_EXCLUDE_FROM_RECENTS))
                } catch (e: Exception) {
                    Bus.log("收起通知栏失败：" + (e.message ?: e.javaClass.simpleName))
                }
                ui.postDelayed({ snapPending = true }, 1400)
                return
            }
            Bus.log("全屏翻译：通知栏还是没收起，上划收起后再点一次")
            Bus.hb("通知栏没收起，先划一下")
            updateNotif(statusText())
            return
        }

        // 只翻"统一风格"的字：明显比主体小一号的界面小字丢掉
        var cand = cand0
        if (cand0.size >= 4) {
            val med = cand0.map { it.box.height() }.sorted()[cand0.size / 2]
            cand = cand0.filter { it.box.height() >= med * 0.55 }
        }
        if (cand.isEmpty()) {
            Bus.log("全屏翻译：这一屏没有认到要翻的字")
            Bus.hb("全屏翻译：没有文字")
            updateNotif(statusText())
            return
        }
        cand = cand.sortedBy { it.box.top }.take(80)

        Bus.log("全屏翻译：识别到 ${cand.size} 行，开始翻译")
        Bus.hb("全屏翻译：${cand.size} 行")

        val key = Prefs.apiKey(this)
        val model = Prefs.model(this)
        val uniq = cand.map { it.text }.distinct()
        val got = ConcurrentHashMap<String, String>()
        val pool = Executors.newFixedThreadPool(4)
        uniq.forEach { t ->
            pool.execute {
                val lang = if (hasHan(t)) "Chinese" else "English"
                val r = Translator.translate(key, t, lang, model, db)
                if (r.ok) got[t] = r.mt
                else Bus.log("全屏翻译失败：" + t.take(14) + " · " + r.err)
            }
        }
        pool.shutdown()
        pool.awaitTermination(30, TimeUnit.SECONDS)

        val items = ArrayList<FullSnapOverlay.Item>(cand.size)
        for (l in cand) {
            val mt = got[l.text] ?: continue
            val bg = sampleBg(shot, l.box, sx, sy)
            val lum = (Color.red(bg) * 299 + Color.green(bg) * 587 + Color.blue(bg) * 114) / 1000
            val ink = if (lum >= 140) Color.BLACK else Color.WHITE
            items.add(FullSnapOverlay.Item(
                RectF(l.box.left * fx, l.box.top * fy, l.box.right * fx, l.box.bottom * fy),
                mt, bg, ink))
        }

        if (items.isEmpty()) {
            Bus.log("全屏翻译：一行都没翻成，看看日志里的失败原因")
            Bus.hb("全屏翻译：失败")
            updateNotif(statusText())
            return
        }

        ui.post {
            bar.detach()                   // 全屏译文期间把字幕条收掉，别压着
            val o = FullSnapOverlay(this, wm) {
                snap = null
                bar.show("", false, 0)     // 退出后字幕条照旧常驻
                Bus.log("全屏翻译已关闭")
                updateNotif(statusText())
            }
            snap = o
            o.show(items)
            updateNotif(statusText())
        }
        Bus.log("全屏翻译完成：${items.size}/${cand.size} 行，点屏幕任意处退出")
        Bus.hb("全屏翻译完成 · 点一下退出")
    }

    /** 取这一行上下的背景色，做为不透明底衬，才能真的盖住原文 */
    private fun sampleBg(b: Bitmap, box: Rect, kx: Float, ky: Float): Int {
        val l = (box.left * kx).toInt().coerceIn(0, b.width - 1)
        val r = (box.right * kx).toInt().coerceIn(0, b.width - 1)
        val t = (box.top * ky).toInt()
        val bt = (box.bottom * ky).toInt()
        var n = 0L
        var rr = 0L
        var gg = 0L
        var bb = 0L
        fun band(y0: Int, y1: Int) {
            val ya = y0.coerceIn(0, b.height - 1)
            val yb = y1.coerceIn(0, b.height - 1)
            if (yb <= ya) return
            var y = ya
            while (y < yb) {
                var x = l
                while (x <= r) {
                    val p = b.getPixel(x, y)
                    rr += Color.red(p); gg += Color.green(p); bb += Color.blue(p); n++
                    x += 4
                }
                y += 2
            }
        }
        band(t - 8, t - 2)
        band(bt + 2, bt + 8)
        if (n == 0L) return 0xFF101010.toInt()
        return Color.rgb((rr / n).toInt(), (gg / n).toInt(), (bb / n).toInt())
    }

    private fun coverColor(b: Bitmap, box: Rect, kx: Float, ky: Float, pad: Int): Int {
        val l = ((box.left - pad) * kx).toInt().coerceIn(0, b.width - 1)
        val r = ((box.right + pad) * kx).toInt().coerceIn(0, b.width - 1)
        val t = ((box.top - pad) * ky).toInt().coerceIn(0, b.height - 1)
        val bt = ((box.bottom + pad) * ky).toInt().coerceIn(0, b.height - 1)
        var n = 0L; var rr = 0L; var gg = 0L; var bb = 0L
        var y = t
        while (y <= bt) {
            var x = l
            while (x <= r) {
                val p = b.getPixel(x, y)
                rr += Color.red(p); gg += Color.green(p); bb += Color.blue(p); n++
                x += 3
            }
            y += 3
        }
        if (n == 0L) return 0xFF000000.toInt()
        return Color.rgb((rr / n).toInt(), (gg / n).toInt(), (bb / n).toInt())
    }

    // ---------------------------------------------------------------- 连续识别
    private fun pipeline(crop: Bitmap) {
        Bus.hb("OCR 识别中")
        val up = if (crop.height < 110) {
            Bitmap.createScaledBitmap(crop, crop.width * 2, crop.height * 2, true)
        } else crop
        val found = try {
            ocr.linesWithBox(up)
        } catch (e: Exception) {
            Bus.log("OCR 出错：" + (e.message ?: e.javaClass.simpleName))
            emptyList()
        }
        if (up !== crop) up.recycle()

        // 只认会变的字幕：一直钉在屏幕上不动的文字（标题、分类、弹幕开关、关注、点赞数…）先剔掉
        val lines = filterStatic(found).map { it.text }
        val picked = pickSubtitle(lines)
        val text = picked.first
        val lang = picked.second
        val bright = meanLum(crop)

        if (testOnce) {
            testOnce = false
            Bus.log("自检：区域 ${crop.width}×${crop.height}，平均亮度 $bright" +
                    "（低于 8 基本是全黑——红果这页可能带防抓）")
            Bus.log("自检识别到：" + if (text.isBlank()) "（没有文字）" else "[$lang] $text")
            return
        }

        lastBright = bright >= 150

        if (text.isBlank()) {
            Bus.hb("OCR 空")
            if (prevText.isNotEmpty() && prevT0 > 0) {
                db.setDur(prevText, (SystemClock.elapsedRealtime() - prevT0) / 1000.0)
                prevT0 = 0
            }
            // 原字幕消失：隔一帧确认就收译文，不让旧译文继续挂着
            blankStreak++
            if (blankStreak >= 2) ui.post { bar.hide() }
            return
        }
        blankStreak = 0

        // 只认"文字是否变了"，不拿画面指纹当门：指纹撞车会让新字幕永远翻不出来
        if (text == lastText) {
            Bus.hb("同一句，跳过")
            return
        }

        if (prevText.isNotEmpty() && prevText != text && prevT0 > 0) {
            prevDur = SystemClock.elapsedRealtime() - prevT0
            db.setDur(prevText, prevDur / 1000.0)
        }

        Bus.log("识别到[$lang]：$text")
        Bus.hb("翻译中：$text")
        val res = Translator.translate(Prefs.apiKey(this), text, lang, Prefs.model(this), db)
        if (!res.ok) {
            failCount++
            Bus.log("翻译失败(" + failCount + "/3)：" + res.err)
            if (failCount >= 3) { lastText = text; failCount = 0 }   // 试满 3 次才放弃这句
            return
        }
        failCount = 0

        // 时长上限 6 秒：旧译文不许长期占屏，正常由"原字幕消失"来收尾
        val showDur = maxOf(prevDur, Prefs.minShowMs(this)).coerceAtMost(6000L)
        translatedCount++
        ui.post { bar.show(res.mt, lastBright, showDur) }
        prevText = text
        prevT0 = SystemClock.elapsedRealtime()
        lastText = text
        updateNotif(statusText())
        Bus.log("译文：${res.mt}  (${res.ms}ms" + (if (res.hit == "db") "，本地库" else "") + ")")
        Bus.hb("已显示译文")
    }

    // ---------------------------------------------------------------- 暂停 / 继续
    /** 停止翻译：只摘监听，虚拟屏留着（安卓 14 一个授权只能建一次虚拟屏） */
    private fun pauseCapture() {
        if (!running) {
            Bus.log("服务没在跑")
            return
        }
        paused = true
        active = false
        try { reader?.setOnImageAvailableListener(null, null) } catch (_: Exception) {}
        ui.post { bar.hide() }
        Bus.log("已停止翻译（点「开始翻译」继续，不用重新授权）")
        Bus.hb("已停止")
        updateNotif(statusText())
    }

    private fun resumeCapture() {
        val rd = reader
        if (rd == null) {
            Bus.log("还没有录屏画面，回 App 点「开始翻译」授权一次")
            Bus.hb("请回 App 授权录屏")
            return
        }
        paused = false
        active = true
        lastText = ""
        lastProcAt = 0
        try {
            rd.setOnImageAvailableListener({ r -> onFrame(r) }, capHandler)
        } catch (e: Exception) {
            Bus.log("恢复抓屏失败：" + (e.message ?: e.javaClass.simpleName))
        }
        Bus.log("继续翻译")
        Bus.hb("继续翻译")
        updateNotif(statusText())
    }

    // ---------------------------------------------------------------- 小工具
    /**
     * 界面固定文字过滤：同一段文字待在同一个位置超过 6 秒、且被认到 6 次以上，
     * 就当它是 UI（标题、分类、弹幕开关、关注、点赞数 999…），以后都不翻。
     * 字幕会换，所以正常不会中招。
     */
    private fun filterStatic(list: List<OcrLine>): List<OcrLine> {
        val now = SystemClock.elapsedRealtime()
        if (seenMap.size > 260) seenMap.clear()
        val out = ArrayList<OcrLine>(list.size)
        for (l in list) {
            val txt = l.text
            if (uiTexts.contains(txt)) continue
            val key = txt + "@" + (l.box.left / 12) + "," + (l.box.top / 12)
            val prev = seenMap[key]
            if (prev == null) {
                seenMap[key] = longArrayOf(1, now, now)
            } else {
                prev[0] += 1
                prev[2] = now
                if (prev[0] >= 6 && prev[2] - prev[1] >= 6000) {
                    uiTexts.add(txt)
                    Bus.log("固定文字，不再翻：" + txt)
                    continue
                }
            }
            out.add(l)
        }
        return out
    }

    private fun meanLum(b: Bitmap): Int {
        val t = Bitmap.createScaledBitmap(b, 48, 24, true)
        val px = IntArray(48 * 24)
        t.getPixels(px, 0, 48, 0, 0, 48, 24)
        var sum = 0L
        for (p in px) {
            sum += ((p shr 16 and 0xFF) * 299 + (p shr 8 and 0xFF) * 587 + (p and 0xFF) * 114) / 1000
        }
        t.recycle()
        return (sum / px.size).toInt()
    }

    private fun openPicker() {
        ui.post {
            if (picker != null) return@post
            if (!android.provider.Settings.canDrawOverlays(this)) {
                Bus.log("没有悬浮窗权限，先在主页给它授权")
                return@post
            }
            picker = RegionPicker(this, wm) { r ->
                picker = null
                if (r != null) {
                    Bus.log(String.format("区域已设置 x %.0f%%~%.0f%%  y %.0f%%~%.0f%%",
                        r.l * 100, r.r * 100, r.t * 100, r.b * 100))
                    Bus.hb("区域已更新，继续识别")
                    lastHash = 0
                    lastText = ""
                    regionBox?.show()
                } else {
                    Bus.log("框选取消，继续用原区域")
                }
            }
        }
    }

    /** 从最近任务里划掉 App 时，连服务、悬浮窗、通知一起收干净 */
    override fun onTaskRemoved(rootIntent: Intent?) {
        Bus.log("最近任务被清掉，退出翻译服务")
        try { picker?.cancel() } catch (_: Exception) {}
        picker = null
        try { snap?.detach(false) } catch (_: Exception) {}
        snap = null
        try {
            stopForeground(true)
        } catch (_: Exception) {
        }
        stopSelf()
        try {
            super.onTaskRemoved(rootIntent)
        } catch (_: Exception) {
        }
    }

    override fun onDestroy() {
        running = false
        active = false
        picker?.cancel()
        picker = null
        snap?.detach(false)
        snap = null
        try {
            vd?.release()
        } catch (_: Exception) {
        }
        try {
            reader?.close()
        } catch (_: Exception) {
        }
        try {
            projection?.stop()
        } catch (_: Exception) {
        }
        capThread?.quitSafely()
        bar.detach()
        regionBox?.detach()
        regionBox = null
        try {
            ocr.close()
        } catch (_: Exception) {
        }
        try {
            db.close()
        } catch (_: Exception) {
        }
        Bus.hb("已停止")
        super.onDestroy()
    }
}

