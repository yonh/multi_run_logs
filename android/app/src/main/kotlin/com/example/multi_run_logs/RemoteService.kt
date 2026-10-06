package com.example.multi_run_logs

import android.app.KeyguardManager
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.app.usage.UsageEvents
import android.app.usage.UsageStatsManager
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import org.json.JSONObject
import java.io.BufferedReader
import java.io.InputStreamReader
import java.io.OutputStreamWriter
import java.net.HttpURLConnection
import java.net.URL
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * 被控端远程指令前台服务（SPEC §6.5）。
 * 闭环完全在 Kotlin 侧：长轮询 GET /devices/{own_id}/commands?wait=25
 * → 锁屏门禁 → 执行 launch/home → UsageStats 复查（~1s/6s/16s）→ ack。
 * device_id / server base 直接读 Dart 侧 shared_preferences 已写的值
 * （文件 FlutterSharedPreferences，key 前缀 flutter.）。
 */
class RemoteService : Service() {

    companion object {
        const val CHANNEL_ID = "remote_service"
        const val NOTIFICATION_ID = 42
        private const val PREFS_FLUTTER = "FlutterSharedPreferences"
        private const val PREFS_SERVICE = "remote_service"
        private const val PREFS_MARKS = "remote_marks"
        private const val DEFAULT_BASE = "http://10.0.2.2:8080"
        private const val WAIT_SECONDS = 25
        // command_id 去重集合的容量上限，超过即清空（指令本身有 5min TTL）。
        private const val MAX_HANDLED = 500

        /** 供 Dart 设置页展示"前台服务运行中"。 */
        @Volatile
        var running = false
            private set

        fun startIntent(context: Context) =
            Intent(context, RemoteService::class.java)

        /**
         * Dart 侧读取并清空远程触发标记（remote_triggered）。
         * 返回 ["YYYY-MM-DD|package_name", ...]。
         */
        fun drainRemoteMarks(context: Context): List<String> {
            val sp = context.getSharedPreferences(PREFS_MARKS, MODE_PRIVATE)
            val marks = sp.getStringSet("marks", emptySet())?.toList() ?: emptyList()
            if (marks.isNotEmpty()) sp.edit().remove("marks").apply()
            return marks
        }
    }

    @Volatile
    private var stopped = false
    private var loopThread: Thread? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        createChannel()
        startForegroundCompat(buildNotification("远程指令服务运行中"))
        running = true
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (loopThread?.isAlive != true) {
            stopped = false
            loopThread = Thread({ pollLoop() }, "RemoteServicePoll").also { it.start() }
        }
        return START_STICKY
    }

    override fun onDestroy() {
        stopped = true
        loopThread?.interrupt()
        running = false
        super.onDestroy()
    }

    // ---------- 前台服务 ----------

    private fun createChannel() {
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        nm.createNotificationChannel(
            NotificationChannel(CHANNEL_ID, "远程指令服务", NotificationManager.IMPORTANCE_LOW)
        )
    }

    private fun buildNotification(text: String): Notification =
        Notification.Builder(this, CHANNEL_ID)
            .setContentTitle("打卡追踪")
            .setContentText(text)
            .setSmallIcon(android.R.drawable.stat_notify_sync)
            .setOngoing(true)
            .build()

    private fun startForegroundCompat(n: Notification) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(
                NOTIFICATION_ID, n,
                ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE,
            )
        } else {
            startForeground(NOTIFICATION_ID, n)
        }
    }

    // ---------- Dart 侧写入的配置 ----------

    private fun deviceId(): String? =
        getSharedPreferences(PREFS_FLUTTER, MODE_PRIVATE)
            .getString("flutter.device_id", null)
            ?.takeIf { it.isNotEmpty() }

    private fun serverBase(): String =
        getSharedPreferences(PREFS_FLUTTER, MODE_PRIVATE)
            .getString("flutter.server_url", null)
            ?.takeIf { it.isNotEmpty() }
            ?.trimEnd('/')
            ?: DEFAULT_BASE

    // ---------- 长轮询主循环 ----------

    private fun pollLoop() {
        // 等待 Dart 侧写过 device_id（首装未启动 Flutter 时为空）。
        while (!stopped && deviceId() == null) {
            Thread.sleep(10_000)
        }
        while (!stopped) {
            try {
                pollOnce()
            } catch (e: InterruptedException) {
                break
            } catch (_: Exception) {
                // 网络错误等：退避后继续（服务常驻，不因为一个失败退出）。
                sleepQuiet(5_000)
            }
        }
    }

    private fun pollOnce() {
        val id = deviceId() ?: return
        val sp = getSharedPreferences(PREFS_SERVICE, MODE_PRIVATE)
        val afterId = sp.getLong("after_id", 0L)
        val url = serverBase() +
            "/api/v1/devices/$id/commands?after_id=$afterId&wait=$WAIT_SECONDS&limit=20"
        val (code, body) = httpGet(url, readTimeoutMs = (WAIT_SECONDS + 10) * 1000)
        if (code !in 200..299) {
            sleepQuiet(if (code == -1) 5_000 else 10_000)
            return
        }
        val commands = JSONObject(body).optJSONArray("commands") ?: return
        var maxId = afterId
        for (i in 0 until commands.length()) {
            if (stopped) break
            val cmd = commands.optJSONObject(i) ?: continue
            val cmdId = cmd.optLong("id", -1)
            if (cmdId > maxId) maxId = cmdId
            if (isHandled(cmdId)) continue // 重投去重（SPEC §6.5）
            markHandled(cmdId)
            processCommand(cmdId, cmd)
        }
        if (maxId != afterId) sp.edit().putLong("after_id", maxId).apply()
    }

    // ---------- 指令执行 ----------

    private fun processCommand(cmdId: Long, cmd: JSONObject) {
        val device = deviceId() ?: return
        val type = cmd.optString("type", "")
        // 锁屏门禁：不执行，直接 ack skipped。
        val km = getSystemService(Context.KEYGUARD_SERVICE) as KeyguardManager
        if (km.isDeviceLocked) {
            ack(device, cmdId, "skipped", "device_locked")
            return
        }
        ack(device, cmdId, "accepted")
        val target = when (type) {
            "home" -> packageName // 拉起自己 MainActivity 回打卡页
            else -> cmd.optString("package_name", "")
        }
        if (target.isEmpty()) {
            ack(device, cmdId, "failed", "missing_package_name")
            return
        }
        val intent = packageManager.getLaunchIntentForPackage(target)
        if (intent == null) {
            ack(device, cmdId, "failed", "no_launch_intent")
            return
        }
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        val startedAt = System.currentTimeMillis()
        try {
            startActivity(intent)
        } catch (e: Exception) {
            ack(device, cmdId, "failed", "launch_exception:${e.message?.take(80)}")
            return
        }
        // UsageStats 复查：~1s / 6s / 16s 命中 ACTIVITY_RESUMED 即 done。
        for (delayMs in longArrayOf(1_000, 6_000, 16_000)) {
            sleepQuiet(delayMs)
            if (stopped) return
            if (sawForeground(target, startedAt - 2_000)) {
                ack(device, cmdId, "done", null,
                    evidence = """{"resumed_at_least_ms":${System.currentTimeMillis() - startedAt}}""")
                if (type == "launch") writeRemoteMark(target)
                return
            }
        }
        ack(device, cmdId, "failed", "no_foreground_event")
    }

    /** [sinceMs] 之后 target 是否出现过 ACTIVITY_RESUMED。 */
    private fun sawForeground(target: String, sinceMs: Long): Boolean {
        val usm = getSystemService(Context.USAGE_STATS_SERVICE) as UsageStatsManager
        val events = try {
            usm.queryEvents(sinceMs, System.currentTimeMillis())
        } catch (_: Exception) {
            return false
        } ?: return false
        val ev = UsageEvents.Event()
        while (events.hasNextEvent()) {
            events.getNextEvent(ev)
            if (ev.eventType == UsageEvents.Event.ACTIVITY_RESUMED &&
                ev.packageName == target
            ) {
                return true
            }
        }
        return false
    }

    /**
     * 远程触发标记（SPEC §6.5 remote_triggered）：写入独立 prefs 文件，
     * Dart 侧下次轮询时经 MethodChannel consumeRemoteMarks 取走并落入当日记录。
     */
    private fun writeRemoteMark(pkg: String) {
        val date = SimpleDateFormat("yyyy-MM-dd", Locale.US).format(Date())
        val sp = getSharedPreferences(PREFS_MARKS, MODE_PRIVATE)
        val marks = sp.getStringSet("marks", emptySet())?.toMutableSet() ?: mutableSetOf()
        marks.add("$date|$pkg")
        sp.edit().putStringSet("marks", marks).apply()
    }

    // ---------- command_id 持久去重 ----------

    private fun isHandled(cmdId: Long): Boolean =
        getSharedPreferences(PREFS_SERVICE, MODE_PRIVATE)
            .getStringSet("handled_ids", emptySet())
            ?.contains(cmdId.toString()) == true

    private fun markHandled(cmdId: Long) {
        val sp = getSharedPreferences(PREFS_SERVICE, MODE_PRIVATE)
        val set = sp.getStringSet("handled_ids", emptySet())?.toMutableSet() ?: mutableSetOf()
        if (set.size > MAX_HANDLED) set.clear()
        set.add(cmdId.toString())
        sp.edit().putStringSet("handled_ids", set).apply()
    }

    // ---------- HTTP（原生 HttpURLConnection，不经 Dart） ----------

    private fun httpGet(url: String, readTimeoutMs: Int): Pair<Int, String> {
        val conn = URL(url).openConnection() as HttpURLConnection
        return try {
            conn.requestMethod = "GET"
            conn.connectTimeout = 10_000
            conn.readTimeout = readTimeoutMs
            conn.setRequestProperty("X-Device-Id", deviceId() ?: "")
            conn.responseCode to readBody(conn)
        } catch (_: Exception) {
            -1 to ""
        } finally {
            conn.disconnect()
        }
    }

    private fun ack(
        device: String,
        cmdId: Long,
        status: String,
        detail: String? = null,
        evidence: String? = null,
    ) {
        val body = JSONObject().apply {
            put("status", status)
            if (detail != null) put("detail", detail)
            if (evidence != null) put("evidence", evidence)
        }.toString()
        val url = "${serverBase()}/api/v1/devices/$device/commands/$cmdId/ack"
        val conn = URL(url).openConnection() as HttpURLConnection
        try {
            conn.requestMethod = "POST"
            conn.connectTimeout = 10_000
            conn.readTimeout = 10_000
            conn.doOutput = true
            conn.setRequestProperty("Content-Type", "application/json")
            conn.setRequestProperty("X-Device-Id", device)
            OutputStreamWriter(conn.outputStream).use { it.write(body) }
            conn.responseCode // 触发请求；ack 失败不重试（下次重投会被去重拦住终态）
        } catch (_: Exception) {
        } finally {
            conn.disconnect()
        }
    }

    private fun readBody(conn: HttpURLConnection): String {
        val stream = try {
            conn.inputStream
        } catch (_: Exception) {
            conn.errorStream
        } ?: return ""
        return BufferedReader(InputStreamReader(stream)).use { it.readText() }
    }

    private fun sleepQuiet(ms: Long) {
        try {
            Thread.sleep(ms)
        } catch (_: InterruptedException) {
            stopped = true
        }
    }
}
