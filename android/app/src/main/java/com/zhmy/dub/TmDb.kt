package com.zhmy.dub

import android.content.ContentValues
import android.content.Context
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper

/** 本地翻译库：整句原文 -> 整句译文，只有完全一致才复用（跟电脑版一套规则） */
class TmDb(ctx: Context) : SQLiteOpenHelper(ctx, "tm.db", null, 1) {

    override fun onCreate(db: SQLiteDatabase) {
        db.execSQL("CREATE TABLE tm(src TEXT PRIMARY KEY, mt TEXT NOT NULL, " +
                "dur REAL DEFAULT 0, hits INTEGER DEFAULT 0, ts INTEGER DEFAULT 0)")
    }

    override fun onUpgrade(db: SQLiteDatabase, old: Int, new: Int) {}

    @Synchronized
    fun get(src: String): String? {
        readableDatabase.query("tm", arrayOf("mt"), "src=?", arrayOf(src), null, null, null).use { c ->
            if (c.moveToFirst()) {
                readableDatabase.execSQL("UPDATE tm SET hits=hits+1 WHERE src=?", arrayOf(src))
                return c.getString(0)
            }
        }
        return null
    }

    @Synchronized
    fun put(src: String, mt: String) {
        val cv = ContentValues().apply {
            put("src", src); put("mt", mt); put("ts", System.currentTimeMillis())
        }
        writableDatabase.insertWithOnConflict("tm", null, cv, SQLiteDatabase.CONFLICT_REPLACE)
    }

    @Synchronized
    fun setDur(src: String, sec: Double) {
        writableDatabase.execSQL("UPDATE tm SET dur=? WHERE src=?", arrayOf(sec, src))
    }

    @Synchronized
    fun dur(src: String): Double {
        readableDatabase.query("tm", arrayOf("dur"), "src=?", arrayOf(src), null, null, null).use { c ->
            if (c.moveToFirst()) return c.getDouble(0)
        }
        return 0.0
    }

    @Synchronized
    fun count(): Int {
        readableDatabase.rawQuery("SELECT COUNT(*) FROM tm", null).use { c ->
            if (c.moveToFirst()) return c.getInt(0)
        }
        return 0
    }

    @Synchronized
    fun clear() {
        writableDatabase.execSQL("DELETE FROM tm")
    }
}
