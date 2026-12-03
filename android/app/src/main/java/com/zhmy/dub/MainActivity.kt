package com.zhmy.dub

import android.Manifest
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.drawable.GradientDrawable
import android.media.projection.MediaProjectionManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.text.InputType
import android.view.View
import android.view.ViewGroup
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

class MainActivity : Activity() {

    private lateinit var logView: TextView
    private lateinit var scroll: ScrollView
    private lateinit var status: TextView
    private lateinit var keyEdit: EditText
    private val lines = ArrayList<String>()
    private var fullBtn: Button? = null
    private var sentEdit: EditText? = null
    private var sentOut: TextView? = null
    private var hbLine = ""

    private val REQ_PROJ = 1001
    private val REQ_NOTIF = 1002

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (Build.VERSION.SDK_INT >= 33 &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), REQ_NOTIF)
        }
        setContentView(buildUi())
        refreshStatus()
    }

    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode != REQ_PROJ) return
        if (resultCode == RESULT_OK && data != null) {
            val i = Intent(this, CaptureService::class.java).apply {
                action = CaptureService.ACTION_START
                putExtra(CaptureService.EXTRA_CODE, resultCode)
                putExtra(CaptureService.EXTRA_DATA, data)
            }
            startForegroundService(i)
            toast("已授权，字幕服务启动中")
        } else {
            toast("取消了录屏授权")
        }
    }

    override fun onResume() {
        super.onResume()
        Bus.log = { s -> runOnUiThread { addLine(s) } }
        Bus.state = { s -> runOnUiThread { hbLine = "[心跳] $s"; renderLog() } }
        refreshStatus()
    }

    override fun onPause() {
        super.onPause()
        Bus.log = null
        Bus.state = null
    }

    // ---------------------------------------------------------------- UI
    private fun buildUi(): View {
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(0xFF12161D.toInt())
            setPadding(dp(16), dp(14), dp(16), dp(10))
        }

        root.addView(TextView(this).apply {
            text = "缅语字幕"
            setTextColor(Color.WHITE)
            textSize = 20f
            setTypeface(typeface, android.graphics.Typeface.BOLD)
        })

        status = TextView(this).apply {
            setTextColor(0xFF9DA7B3.toInt())
            textSize = 12f
            setPadding(0, dp(6), 0, dp(6))
        }
        root.addView(status)

        val row1 = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        row1.addView(btn("开始翻译", 0xFF238636.toInt()) { startNow() }, weight())
        row1.addView(btn("停止", 0xFFDA3633.toInt()) { stopNow() }, weight())
        root.addView(row1)

        val row2 = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(0, dp(8), 0, 0)
        }
        row2.addView(btn("框选字幕区域", 0xFF1F6FEB.toInt()) { pick() }, weight())
        row2.addView(btn("抓屏自检", 0xFF3A4250.toInt()) { test() }, weight())
        root.addView(row2)

        val rowFull = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(0, dp(8), 0, 0)
        }
        fullBtn = btn("全屏翻译（一次性）", 0xFF8957E5.toInt()) { toggleFull() }
        rowFull.addView(fullBtn, weight())
        root.addView(rowFull)

        val row3 = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(0, dp(8), 0, 0)
        }
        row3.addView(btn("字号 -", 0xFF3A4250.toInt()) { fontSize(-4) }, weight())
        row3.addView(btn("字号 +", 0xFF3A4250.toInt()) { fontSize(4) }, weight())
        row3.addView(btn("清空翻译库", 0xFF3A4250.toInt()) { clearDb() }, weight())
        root.addView(row3)

        root.addView(TextView(this).apply {
            text = "单句翻译（中文 / 英文 → 缅文）"
            setTextColor(0xFF7D8796.toInt())
            textSize = 11f
            setPadding(0, dp(12), 0, dp(4))
        })

        val rowSent = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        sentEdit = EditText(this).apply {
            hint = "输入一句，回车或点右边按钮"
            setTextColor(0xFFE6EAF0.toInt())
            setHintTextColor(0xFF5C6675.toInt())
            textSize = 13f
            setSingleLine(true)
            setBackgroundColor(0xFF1A1F28.toInt())
            setPadding(dp(10), dp(8), dp(10), dp(8))
        }
        rowSent.addView(sentEdit, LinearLayout.LayoutParams(0,
            ViewGroup.LayoutParams.WRAP_CONTENT, 1f).apply { marginEnd = dp(6) })
        rowSent.addView(btn("翻译", 0xFF1F6FEB.toInt()) { translateOne() },
            LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT,
                ViewGroup.LayoutParams.WRAP_CONTENT))
        root.addView(rowSent)

        sentOut = TextView(this).apply {
            setTextColor(0xFFD7E2EE.toInt())
            textSize = 13f
            setPadding(dp(10), dp(8), dp(10), dp(8))
            setBackgroundColor(0xFF161B23.toInt())
            setTextIsSelectable(true)
            text = ""
        }
        root.addView(sentOut, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
            topMargin = dp(6)
        })

        root.addView(TextView(this).apply {
            text = "阿里百炼 Key（默认已填好，换 key 在这里改）"
            setTextColor(0xFF7D8796.toInt())
            textSize = 11f
            setPadding(0, dp(12), 0, dp(4))
        })

        keyEdit = EditText(this).apply {
            setText(Prefs.apiKey(this@MainActivity))
            setTextColor(0xFFE6EAF0.toInt())
            textSize = 11f
            inputType = InputType.TYPE_CLASS_TEXT
            setSingleLine(false)
            maxLines = 2
            setBackgroundColor(0xFF1A1F28.toInt())
            setPadding(dp(10), dp(8), dp(10), dp(8))
        }
        root.addView(keyEdit, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT))

        root.addView(btn("保存 Key", 0xFF2B313C.toInt()) {
            Prefs.setApiKey(this, keyEdit.text.toString())
            toast("已保存")
        }, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
            topMargin = dp(6)
        })

        scroll = ScrollView(this).apply {
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f)
            setPadding(0, dp(10), 0, 0)
        }
        logView = TextView(this).apply {
            setTextColor(0xFF9DA7B3.toInt())
            textSize = 11f
            typeface = android.graphics.Typeface.MONOSPACE
            setBackgroundColor(0xFF0E1116.toInt())
            setPadding(dp(8), dp(8), dp(8), dp(8))
        }
        scroll.addView(logView)
        root.addView(scroll)
        return root
    }

    private fun weight() = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f).apply {
        marginEnd = dp(6)
    }

    private fun btn(text: String, color: Int, onClick: () -> Unit): Button =
        Button(this).apply {
            setText(text)
            setTextColor(Color.WHITE)
            textSize = 13f
            setAllCaps(false)
            background = GradientDrawable().apply {
                cornerRadius = dp(9).toFloat()
                setColor(color)
            }
            setOnClickListener { onClick() }
            minHeight = dp(42)
        }

    private fun dp(v: Int) = (v * resources.displayMetrics.density).toInt()

    private fun refreshFullBtn() {
        fullBtn?.text = "全屏翻译（一次性）"
    }

    /** 全屏翻译是一次性的：抓当前这一帧、逐行翻、盖回原位，点一下退出 */
    private fun toggleFull() {
        if (CaptureService.running) {
            startService(Intent(this, CaptureService::class.java)
                .setAction(CaptureService.ACTION_FULL))
            toast("全屏翻译：正在取当前画面")
        } else {
            toast("先点「开始翻译」授权录屏，再点全屏翻译")
        }
    }

    private fun translateOne() {
        val text = sentEdit?.text?.toString()?.trim().orEmpty()
        if (text.isEmpty()) {
            toast("先输入一句")
            return
        }
        sentOut?.text = "翻译中…"
        val key = Prefs.apiKey(this)
        val model = Prefs.model(this)
        Thread {
            val db = TmDb(this)
            val r = try {
                Translator.translate(key, text, "Chinese", model, db)
            } finally {
                db.close()
            }
            runOnUiThread {
                sentOut?.text = if (r.ok)
                    r.mt + "\n\n(" + r.ms + "ms" + (if (r.hit == "db") " · 本地库" else "") + ")"
                else
                    "失败：" + r.err
                if (r.ok) addLine("单句：" + text.take(20) + " → " + r.mt.take(30))
            }
        }.start()
    }

    private fun toast(s: String) = Toast.makeText(this, s, Toast.LENGTH_SHORT).show()

    // ---------------------------------------------------------------- 交互
    private fun refreshStatus() {
        val r = Prefs.region(this)
        val regTxt = if (Prefs.hasRegion(this))
            String.format("区域 x %.0f%%~%.0f%%  y %.0f%%~%.0f%%",
                r.l * 100, r.r * 100, r.t * 100, r.b * 100)
        else "区域 未框选"
        val run = if (!CaptureService.running) "未运行"
        else if (CaptureService.active) "翻译中" else "已停止（可继续）"
        val ov = if (Settings.canDrawOverlays(this)) "悬浮窗已授权" else "悬浮窗未授权"
        status.text = "$run  ·  $ov\n$regTxt"
    }

    private fun startNow() {
        if (!Settings.canDrawOverlays(this)) {
            toast("先给「显示在其他应用上层」权限")
            startActivity(Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
                Uri.parse("package:$packageName")))
            return
        }
        // 服务还在、只是被"停止翻译"挂起了：直接续上，不用再授权录屏
        if (CaptureService.running) {
            startService(Intent(this, CaptureService::class.java)
                .setAction(CaptureService.ACTION_RESUME))
            toast("继续翻译")
            refreshStatus()
            return
        }
        val mpm = getSystemService(MediaProjectionManager::class.java)
        startActivityForResult(mpm.createScreenCaptureIntent(), REQ_PROJ)
    }

    private fun stopNow() {
        if (CaptureService.running) {
            startService(Intent(this, CaptureService::class.java)
                .setAction(CaptureService.ACTION_STOP))
            toast("已停止翻译（点开始继续，不用重新授权）")
        } else {
            stopService(Intent(this, CaptureService::class.java))
            toast("已停止")
        }
        hbLine = ""
        refreshStatus()
    }

    private fun pick() {
        if (!CaptureService.running) {
            toast("先点「开始翻译」，再框区域")
            return
        }
        startService(Intent(this, CaptureService::class.java).setAction(CaptureService.ACTION_PICK))
    }

    private fun test() {
        if (!CaptureService.active) {
            toast("先点「开始翻译」")
            return
        }
        startService(Intent(this, CaptureService::class.java).setAction(CaptureService.ACTION_TEST))
    }

    private fun fontSize(d: Int) {
        val v = (Prefs.fontSize(this) + d).coerceIn(16, 76)
        Prefs.setFontSize(this, v)
        startService(Intent(this, CaptureService::class.java).setAction(CaptureService.ACTION_STYLE))
        toast("字号 $v")
    }

    private fun clearDb() {
        val db = TmDb(this)
        db.clear()
        db.close()
        toast("翻译库已清空")
    }

    // ---------------------------------------------------------------- 日志
    private fun addLine(s: String) {
        val ts = SimpleDateFormat("HH:mm:ss", Locale.getDefault()).format(Date())
        lines.add("[$ts] $s")
        if (lines.size > 300) lines.removeAt(0)
        renderLog()
    }

    private fun renderLog() {
        logView.text = if (hbLine.isEmpty()) lines.joinToString("\n")
        else (lines.joinToString("\n") + (if (lines.isEmpty()) "" else "\n") + hbLine)
        scroll.post { scroll.fullScroll(View.FOCUS_DOWN) }
    }
}

