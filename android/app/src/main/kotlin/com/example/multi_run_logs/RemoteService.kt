package com.example.multi_run_logs

import android.app.KeyguardManager
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.app.usage.UsageEvents
import android.app.usage.UsageStatsManager
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import android.provider.Settings
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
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
        private const val CONSENT_NOTIFICATION_ID = 44
        private const val PREFS_FLUTTER = "FlutterSharedPreferences"
        private const val PREFS_SERVICE = "remote_service"
        private const val PREFS_MARKS = "remote_marks"
        private const val DEFAULT_BASE = "http://10.0.2.2:8080"
        private const val WAIT_SECONDS = 25
        /** meta 强制重报间隔：覆盖服务端重启后内存 meta 丢失的场景。 */
        private const val META_REFRESH_MS = 60_000L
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
        reportMetaIfChanged(force = true) // 启动即上报一次能力快照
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
        reportMetaIfChanged()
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

    // ---------- meta 上报（SPEC §6.6：分辨率/无障碍/投屏状态） ----------

    @Volatile
    private var lastMetaSignature: String? = null

    @Volatile
    private var lastMetaReportAt = 0L

    /** 屏幕能力快照变化时 POST /devices/{id}/meta（启动时强制一次）。
     *  meta 只存服务端内存，服务重启即丢；即使签名没变也按
     *  META_REFRESH_MS 周期重报，保证主控端坐标换算尽快恢复。 */
    private fun reportMetaIfChanged(force: Boolean = false) {
        val id = deviceId() ?: return
        val metrics = resources.displayMetrics
        val accessibility = RemoteAccessibilityService.isEnabled
        val capture = CaptureService.running
        val overlay = Settings.canDrawOverlays(this)
        val activePackage = RemoteAccessibilityService.activePackage
        val windowSeq = RemoteAccessibilityService.windowChangeSeq.get()
        val signature =
            "${metrics.widthPixels}x${metrics.heightPixels}|$accessibility|$capture|$overlay|${activePackage ?: ""}|$windowSeq"
        val now = System.currentTimeMillis()
        val stale = now - lastMetaReportAt > META_REFRESH_MS
        if (!force && !stale && signature == lastMetaSignature) return
        lastMetaSignature = signature
        lastMetaReportAt = now
        val body = JSONObject().apply {
            put("screen_w", metrics.widthPixels)
            put("screen_h", metrics.heightPixels)
            put("accessibility", accessibility)
            put("capture", capture)
            put("overlay", overlay)
            if (activePackage != null) put("active_package", activePackage)
            put("window_seq", windowSeq)
            put("capabilities", JSONArray(listOf("macro", "ui_dump")))
        }.toString()
        httpPostJson("${serverBase()}/api/v1/devices/$id/meta", body)
    }

    // ---------- 指令执行 ----------

    /** 指令参数：优先取 args 子对象，缺省退回顶层字段（兼容透传实现）。 */
    private fun argsOf(cmd: JSONObject): JSONObject =
        cmd.optJSONObject("args") ?: cmd

    private fun processCommand(cmdId: Long, cmd: JSONObject) {
        val device = deviceId() ?: return
        val type = cmd.optString("type", "")
        // 锁屏门禁：不执行，直接 ack skipped。
        val km = getSystemService(Context.KEYGUARD_SERVICE) as KeyguardManager
        if (km.isDeviceLocked) {
            ack(device, cmdId, "skipped", "device_locked")
            return
        }
        // §6.6/§6.7 实时控制与快速远控指令先分流；launch/home 走原有路径。
        when (type) {
            "tap", "swipe" -> {
                processGesture(device, cmdId, type, argsOf(cmd))
                return
            }
            "key" -> {
                processKey(device, cmdId, argsOf(cmd))
                return
            }
            "view_start" -> {
                processViewStart(device, cmdId)
                return
            }
            "view_stop" -> {
                processViewStop(device, cmdId)
                return
            }
            "ui_dump" -> {
                processUiDump(device, cmdId)
                return
            }
            "macro" -> {
                processMacro(device, cmdId, argsOf(cmd))
                return
            }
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
            // 优先借道无障碍服务 context 启动，绕过 Android 12+ 后台启动限制（BAL）。
            (RemoteAccessibilityService.instance ?: this).startActivity(intent)
        } catch (e: Exception) {
            ack(device, cmdId, "failed", "launch_exception:${e.message?.take(80)}")
            return
        }
        // UsageStats 复查：~1s / 6s / 16s 命中 ACTIVITY_RESUMED 即 done。
        for ((idx, delayMs) in longArrayOf(1_000, 6_000, 16_000).withIndex()) {
            sleepQuiet(delayMs)
            if (stopped) return
            if (sawForeground(target, startedAt - 2_000)) {
                ack(device, cmdId, "done", null,
                    evidence = """{"resumed_at_least_ms":${System.currentTimeMillis() - startedAt}}""")
                if (type == "launch") writeRemoteMark(target)
                return
            }
            // 若全屏游戏内首次拉起 1s 未生效，先回桌面清掉全屏占位再重试拉起一次。
            if (idx == 0 && RemoteAccessibilityService.isEnabled) {
                RemoteAccessibilityService.key("home")
                sleepQuiet(350)
                if (stopped) return
                try {
                    (RemoteAccessibilityService.instance ?: this).startActivity(intent)
                } catch (_: Exception) {
                }
            }
        }
        ack(device, cmdId, "failed", "no_foreground_event")
    }

    // ---------- §6.6 手势/按键/投屏指令 ----------

    /** tap {x,y} / swipe {x1,y1,x2,y2,duration_ms} → 无障碍手势注入。 */
    private fun processGesture(
        device: String,
        cmdId: Long,
        type: String,
        args: JSONObject,
    ) {
        if (!RemoteAccessibilityService.isEnabled) {
            ack(device, cmdId, "failed", "accessibility_off")
            return
        }
        ack(device, cmdId, "accepted")
        val ok = if (type == "tap") {
            val x = args.optDouble("x", Double.NaN)
            val y = args.optDouble("y", Double.NaN)
            if (x.isNaN() || y.isNaN()) {
                ack(device, cmdId, "failed", "bad_args")
                return
            }
            RemoteAccessibilityService.tap(x.toFloat(), y.toFloat())
        } else {
            val x1 = args.optDouble("x1", Double.NaN)
            val y1 = args.optDouble("y1", Double.NaN)
            val x2 = args.optDouble("x2", Double.NaN)
            val y2 = args.optDouble("y2", Double.NaN)
            if (x1.isNaN() || y1.isNaN() || x2.isNaN() || y2.isNaN()) {
                ack(device, cmdId, "failed", "bad_args")
                return
            }
            val durationMs = args.optLong("duration_ms", 300L)
            RemoteAccessibilityService.swipe(
                x1.toFloat(), y1.toFloat(), x2.toFloat(), y2.toFloat(), durationMs
            )
        }
        if (ok) {
            ack(device, cmdId, "done")
        } else {
            ack(device, cmdId, "failed", "gesture_cancelled")
        }
    }

    /** key {key:"back"|"home"|"recents"} → performGlobalAction。 */
    private fun processKey(device: String, cmdId: Long, args: JSONObject) {
        if (!RemoteAccessibilityService.isEnabled) {
            ack(device, cmdId, "failed", "accessibility_off")
            return
        }
        val key = args.optString("key", "")
        if (key !in setOf("back", "home", "recents")) {
            ack(device, cmdId, "failed", "bad_args")
            return
        }
        ack(device, cmdId, "accepted")
        val ok = RemoteAccessibilityService.key(key)
        ack(device, cmdId, if (ok) "done" else "failed", if (ok) null else "global_action_failed")
    }

    /** view_start：已有 MediaProjection token → 启 CaptureService，首帧发出后 ack done。 */
    private fun processViewStart(device: String, cmdId: Long) {
        if (!CaptureService.hasToken) {
            // token 只在 App 内经系统授权框获得；通知引导用户打开 App 授权。
            ack(device, cmdId, "skipped", "need_consent")
            notifyConsentNeeded()
            return
        }
        ack(device, cmdId, "accepted")
        if (!CaptureService.running) {
            CaptureService.firstFrameLatch = CountDownLatch(1)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                startForegroundService(CaptureService.startIntent(this))
            } else {
                @Suppress("DEPRECATION")
                startService(CaptureService.startIntent(this))
            }
        }
        val firstFrame = CaptureService.firstFrameLatch.await(10, TimeUnit.SECONDS)
        reportMetaIfChanged()
        if (firstFrame) {
            ack(device, cmdId, "done")
        } else {
            ack(device, cmdId, "failed", "no_frame")
        }
    }

    /** view_stop：停止投屏。 */
    private fun processViewStop(device: String, cmdId: Long) {
        ack(device, cmdId, "accepted")
        if (CaptureService.running) {
            stopService(CaptureService.startIntent(this))
            // 等 onDestroy 落 running=false（最长 2s），保证 meta 准确。
            val deadline = System.currentTimeMillis() + 2_000
            while (CaptureService.running && System.currentTimeMillis() < deadline) {
                sleepQuiet(100)
            }
        }
        reportMetaIfChanged()
        ack(device, cmdId, "done")
    }

    /** ui_dump：采集当前界面无障碍树并上报 POST /devices/{id}/ui（SPEC §6.7）。 */
    private fun processUiDump(device: String, cmdId: Long) {
        if (!RemoteAccessibilityService.isEnabled) {
            ack(device, cmdId, "failed", "accessibility_off")
            return
        }
        ack(device, cmdId, "accepted")
        val dump = RemoteAccessibilityService.dumpUiTree()
        val code = httpPostJson(
            "${serverBase()}/api/v1/devices/$device/ui",
            dump.toString(),
        )
        if (code in 200..299) {
            ack(device, cmdId, "done")
        } else {
            ack(device, cmdId, "failed", "ui_upload_failed:$code")
        }
    }

    /** macro：顺序执行多步手势/等待，支持锁屏/切包/窗口变化安全中断（SPEC §6.7）。 */
    private fun processMacro(device: String, cmdId: Long, args: JSONObject) {
        if (!RemoteAccessibilityService.isEnabled) {
            ack(device, cmdId, "failed", "accessibility_off")
            return
        }
        val steps = args.optJSONArray("steps")
        if (steps == null || steps.length() == 0) {
            ack(device, cmdId, "failed", "bad_args")
            return
        }
        ack(device, cmdId, "accepted")
        val startWindowSeq = RemoteAccessibilityService.windowChangeSeq.get()
        val expectPkg = args.optString("expect_package", "").trim()
        val abortOnWindowChange = args.optBoolean("abort_on_window_change", false)
        val km = getSystemService(Context.KEYGUARD_SERVICE) as KeyguardManager

        for (idx in 0 until steps.length()) {
            if (stopped) return
            if (km.isDeviceLocked) {
                ack(
                    device,
                    cmdId,
                    "skipped",
                    "device_locked",
                    evidence = """{"completed_steps":$idx}""",
                )
                return
            }
            val activePkg = RemoteAccessibilityService.activePackage
            if (expectPkg.isNotEmpty() && activePkg != null && activePkg != expectPkg) {
                ack(
                    device,
                    cmdId,
                    "done",
                    "interrupted_package_changed:$activePkg",
                    evidence = """{"completed_steps":$idx}""",
                )
                return
            }
            if (abortOnWindowChange &&
                RemoteAccessibilityService.windowChangeSeq.get() != startWindowSeq
            ) {
                ack(
                    device,
                    cmdId,
                    "done",
                    "interrupted_window_changed",
                    evidence = """{"completed_steps":$idx}""",
                )
                return
            }

            val step = steps.optJSONObject(idx)
            if (step == null) {
                ack(
                    device,
                    cmdId,
                    "failed",
                    "bad_step:$idx",
                    evidence = """{"completed_steps":$idx}""",
                )
                return
            }
            val stepErr = executeMacroStep(step, idx)
            if (stepErr != null) {
                ack(
                    device,
                    cmdId,
                    "failed",
                    stepErr,
                    evidence = """{"completed_steps":$idx}""",
                )
                return
            }
            val delayMs = step.optLong("delay_ms", 0L)
            if (delayMs > 0L) {
                sleepQuiet(delayMs)
                if (stopped) return
            }
        }
        ack(
            device,
            cmdId,
            "done",
            null,
            evidence = """{"completed_steps":${steps.length()}}""",
        )
    }

    /** 执行单步 macro 动作，成功返回 null，失败返回 detail 字符串。 */
    private fun executeMacroStep(step: JSONObject, idx: Int): String? =
        when (step.optString("type", "")) {
            "tap" -> {
                val x = step.optDouble("x", Double.NaN)
                val y = step.optDouble("y", Double.NaN)
                if (x.isNaN() || y.isNaN()) {
                    "bad_step:$idx"
                } else if (RemoteAccessibilityService.tap(x.toFloat(), y.toFloat())) {
                    null
                } else {
                    "gesture_cancelled:$idx"
                }
            }
            "swipe" -> {
                val x1 = step.optDouble("x1", Double.NaN)
                val y1 = step.optDouble("y1", Double.NaN)
                val x2 = step.optDouble("x2", Double.NaN)
                val y2 = step.optDouble("y2", Double.NaN)
                if (x1.isNaN() || y1.isNaN() || x2.isNaN() || y2.isNaN()) {
                    "bad_step:$idx"
                } else {
                    val durationMs = step.optLong("duration_ms", 300L)
                    if (RemoteAccessibilityService.swipe(
                            x1.toFloat(),
                            y1.toFloat(),
                            x2.toFloat(),
                            y2.toFloat(),
                            durationMs,
                        )
                    ) {
                        null
                    } else {
                        "gesture_cancelled:$idx"
                    }
                }
            }
            "key" -> {
                val key = step.optString("key", "")
                if (key !in setOf("back", "home", "recents")) {
                    "bad_step:$idx"
                } else if (RemoteAccessibilityService.key(key)) {
                    null
                } else {
                    "global_action_failed:$idx"
                }
            }
            "wait" -> {
                val ms = step.optLong("ms", -1L)
                if (ms < 0L) {
                    "bad_step:$idx"
                } else {
                    if (ms > 0L) sleepQuiet(ms)
                    null
                }
            }
            else -> "bad_step:$idx"
        }

    /** view_start 无 token 时发本地通知，引导用户在 App 内完成投屏授权。 */
    private fun notifyConsentNeeded() {
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        val launch = packageManager.getLaunchIntentForPackage(packageName)
            ?.apply { addFlags(Intent.FLAG_ACTIVITY_NEW_TASK) }
            ?: return
        val pi = PendingIntent.getActivity(
            this, 0, launch,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        val n = Notification.Builder(this, CHANNEL_ID)
            .setContentTitle("打卡追踪需要投屏授权")
            .setContentText("远程查看屏幕须在 App 内授权，点击打开后在设置页开启实时投屏")
            .setSmallIcon(android.R.drawable.stat_notify_sync)
            .setContentIntent(pi)
            .setAutoCancel(true)
            .build()
        try {
            nm.notify(CONSENT_NOTIFICATION_ID, n)
        } catch (_: Exception) {
        }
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
        httpPostJson(
            "${serverBase()}/api/v1/devices/$device/commands/$cmdId/ack",
            body,
        )
        // ack 失败不重试（下次重投会被去重拦住终态）
    }

    /** 简单 POST JSON（返回 HTTP 状态码，异常返回 -1）。 */
    private fun httpPostJson(url: String, body: String): Int {
        val conn = URL(url).openConnection() as HttpURLConnection
        return try {
            conn.requestMethod = "POST"
            conn.connectTimeout = 10_000
            conn.readTimeout = 10_000
            conn.doOutput = true
            conn.setRequestProperty("Content-Type", "application/json")
            conn.setRequestProperty("X-Device-Id", deviceId() ?: "")
            OutputStreamWriter(conn.outputStream).use { it.write(body) }
            conn.responseCode
        } catch (_: Exception) {
            -1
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
