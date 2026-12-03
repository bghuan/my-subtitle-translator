package com.zhmy.dub

import org.json.JSONArray
import org.json.JSONObject
import java.io.BufferedReader
import java.io.InputStreamReader
import java.net.HttpURLConnection
import java.net.URL

/** 阿里百炼 qwen-mt 专用翻译模型：只吃 user 消息 + translation_options，别塞 system */
object Translator {

    private const val ENDPOINT = "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"

    data class Res(val ok: Boolean, val mt: String = "", val err: String = "",
                   val ms: Long = 0, val hit: String? = null)

    fun translate(key: String, text: String, srcLang: String, model: String, db: TmDb): Res {
        val t0 = System.currentTimeMillis()
        db.get(text)?.let { return Res(true, it, "", 0, "db") }

        val body = JSONObject().apply {
            put("model", model)
            put("messages", JSONArray().put(JSONObject().apply {
                put("role", "user")
                put("content", text)
            }))
            put("translation_options", JSONObject().apply {
                put("source_lang", srcLang)          // Chinese / English
                put("target_lang", "Burmese")
            })
        }.toString()

        return try {
            val conn = (URL(ENDPOINT).openConnection() as HttpURLConnection).apply {
                requestMethod = "POST"
                connectTimeout = 8000
                readTimeout = 12000
                doOutput = true
                setRequestProperty("Content-Type", "application/json")
                setRequestProperty("Authorization", "Bearer $key")
            }
            conn.outputStream.use { it.write(body.toByteArray()) }
            val code = conn.responseCode
            val stream = if (code in 200..299) conn.inputStream else conn.errorStream
            val txt = BufferedReader(InputStreamReader(stream)).use { it.readText() }
            val ms = System.currentTimeMillis() - t0
            if (code !in 200..299) {
                return Res(false, err = "HTTP $code: " + txt.take(220), ms = ms)
            }
            val mt = JSONObject(txt)
                .getJSONArray("choices").getJSONObject(0)
                .getJSONObject("message").getString("content").trim()
            if (mt.isBlank()) return Res(false, err = "返回空译文", ms = ms)
            db.put(text, mt)
            Res(true, mt, "", ms, null)
        } catch (e: Exception) {
            Res(false, err = (e.message ?: e.javaClass.simpleName), ms = System.currentTimeMillis() - t0)
        }
    }
}
