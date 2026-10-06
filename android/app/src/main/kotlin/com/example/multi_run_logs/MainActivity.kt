package com.example.multi_run_logs

import android.app.AppOpsManager
import android.app.usage.UsageEvents
import android.app.usage.UsageStatsManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.drawable.BitmapDrawable
import android.graphics.drawable.Drawable
import android.media.projection.MediaProjectionManager
import android.net.Uri
import android.os.Build
import android.os.Process
import android.provider.Settings
import io.flutter.embedding.android.FlutterActivity
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.plugin.common.MethodCall
import io.flutter.plugin.common.MethodChannel
import java.io.ByteArrayOutputStream

class MainActivity : FlutterActivity() {
    private val channelName = "com.example.multi_run_logs/native"

    override fun configureFlutterEngine(flutterEngine: FlutterEngine) {
        super.configureFlutterEngine(flutterEngine)
        MethodChannel(flutterEngine.dartExecutor.binaryMessenger, channelName)
            .setMethodCallHandler { call, result ->
                try {
                    handle(call, result)
                } catch (e: Exception) {
                    result.error("native_error", e.message, null)
                }
            }
    }

    private fun handle(call: MethodCall, result: MethodChannel.Result) {
        when (call.method) {
            "getInstalledApps" -> result.success(installedApps())
            "getAppIcon" -> {
                val pkg = call.argument<String>("packageName")
                result.success(pkg?.let { appIconPng(it) })
            }
            "launchApp" -> {
                val pkg = call.argument<String>("packageName")
                result.success(pkg != null && launchApp(pkg))
            }
            "hasUsageAccess" -> result.success(hasUsageAccess())
            "openUsageAccessSettings" -> {
                startActivity(Intent(Settings.ACTION_USAGE_ACCESS_SETTINGS))
                result.success(true)
            }
            "queryForegroundEvents" -> {
                val start = call.argument<Long>("startMs") ?: 0L
                val end = call.argument<Long>("endMs") ?: System.currentTimeMillis()
                val packages = call.argument<List<String>>("packages")?.toSet()
                result.success(foregroundEvents(start, end, packages))
            }
            // ---------- 远程指令（SPEC §6.5） ----------
            "canDrawOverlays" -> result.success(Settings.canDrawOverlays(this))
            "openOverlaySettings" -> {
                startActivity(
                    Intent(
                        Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
                        Uri.parse("package:$packageName"),
                    )
                )
                result.success(true)
            }
            "hasNotificationPermission" -> result.success(hasNotificationPermission())
            "requestNotificationPermission" -> {
                result.success(requestNotificationPermission())
            }
            "startRemoteService" -> result.success(startRemote())
            "stopRemoteService" -> {
                stopService(RemoteService.startIntent(this))
                result.success(true)
            }
            "isRemoteServiceRunning" -> result.success(RemoteService.running)
            "consumeRemoteMarks" -> result.success(RemoteService.drainRemoteMarks(this))
            // ---------- 实时远控（SPEC §6.6） ----------
            "isAccessibilityEnabled" -> result.success(isAccessibilityEnabled())
            "openAccessibilitySettings" -> {
                startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS))
                result.success(true)
            }
            "requestScreenCapture" -> requestScreenCapture(result)
            "isScreenCaptureGranted" -> result.success(CaptureService.hasToken)
            "isCapturing" -> result.success(CaptureService.running)
            "stopScreenCapture" -> {
                stopService(CaptureService.startIntent(this))
                result.success(true)
            }
            else -> result.notImplemented()
        }
    }

    /** 所有带 launcher 入口的已安装应用。 */
    private fun installedApps(): List<Map<String, String>> {
        val intent = Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER)
        val resolved = packageManager.queryIntentActivities(intent, 0)
        return resolved
            .map { ri ->
                mapOf(
                    "packageName" to ri.activityInfo.packageName,
                    "label" to ri.loadLabel(packageManager).toString(),
                )
            }
            .sortedBy { it["label"]!!.lowercase() }
    }

    private fun appIconPng(packageName: String): ByteArray? {
        val drawable: Drawable = try {
            packageManager.getApplicationIcon(packageName)
        } catch (e: PackageManager.NameNotFoundException) {
            return null
        }
        val bitmap = when (drawable) {
            is BitmapDrawable -> drawable.bitmap
            else -> {
                val b = Bitmap.createBitmap(96, 96, Bitmap.Config.ARGB_8888)
                val canvas = Canvas(b)
                drawable.setBounds(0, 0, canvas.width, canvas.height)
                drawable.draw(canvas)
                b
            }
        }
        val out = ByteArrayOutputStream()
        bitmap.compress(Bitmap.CompressFormat.PNG, 100, out)
        return out.toByteArray()
    }

    private fun launchApp(packageName: String): Boolean {
        val intent = packageManager.getLaunchIntentForPackage(packageName) ?: return false
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        startActivity(intent)
        return true
    }

    /** 是否已授予"使用情况访问"权限。 */
    private fun hasUsageAccess(): Boolean {
        val appOps = getSystemService(Context.APP_OPS_SERVICE) as AppOpsManager
        // checkOpNoThrow 在 API 29 标记废弃但全版本可用；unsafeCheckOpNoThrow 需 API 29+。
        @Suppress("DEPRECATION")
        val mode = appOps.checkOpNoThrow(
            AppOpsManager.OPSTR_GET_USAGE_STATS,
            Process.myUid(),
            packageName,
        )
        if (mode == AppOpsManager.MODE_DEFAULT) {
            // 部分 ROM 不走 appops，退化为实际查询探测。
            val usm = getSystemService(Context.USAGE_STATS_SERVICE) as UsageStatsManager
            val now = System.currentTimeMillis()
            return !usm.queryUsageStats(UsageStatsManager.INTERVAL_DAILY, now - 60_000, now)
                .isNullOrEmpty()
        }
        return mode == AppOpsManager.MODE_ALLOWED
    }

    // ---------- 远程指令辅助 ----------

    /** Android 13+ 需运行时申请 POST_NOTIFICATIONS；低版本恒为已授予。 */
    private fun hasNotificationPermission(): Boolean =
        Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU ||
            checkSelfPermission(android.Manifest.permission.POST_NOTIFICATIONS) ==
                PackageManager.PERMISSION_GRANTED

    /** 申请通知权限（仅 API 33+ 有效，其余版本直接返回 true）。 */
    private fun requestNotificationPermission(): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return true
        if (hasNotificationPermission()) return true
        requestPermissions(
            arrayOf(android.Manifest.permission.POST_NOTIFICATIONS),
            REQUEST_POST_NOTIFICATIONS,
        )
        return true
    }

    private fun startRemote(): Boolean {
        val intent = RemoteService.startIntent(this)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            startForegroundService(intent)
        } else {
            @Suppress("DEPRECATION")
            startService(intent)
        }
        return true
    }

    // ---------- 实时远控（SPEC §6.6） ----------

    /**
     * 无障碍服务是否已被用户启用：查 Settings.Secure.enabled_accessibility_services
     * 是否包含本服务的 "package/ClassName" 条目；同进程时 companion
     * instance 非空也可直接判定。
     */
    private fun isAccessibilityEnabled(): Boolean {
        if (RemoteAccessibilityService.isEnabled) return true
        val enabled = Settings.Secure.getString(
            contentResolver,
            Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES,
        ) ?: return false
        val self = "$packageName/${RemoteAccessibilityService::class.java.name}"
        return enabled.split(':').any { it.equals(self, ignoreCase = true) }
    }

    /**
     * 发起 MediaProjection 系统授权框；结果在 onActivityResult 回传。
     * 授权成功后 token 存 CaptureService companion 并顺带直接开始投屏。
     */
    private var pendingCaptureResult: MethodChannel.Result? = null

    private fun requestScreenCapture(result: MethodChannel.Result) {
        if (pendingCaptureResult != null) {
            result.error("busy", "screen capture request already in flight", null)
            return
        }
        pendingCaptureResult = result
        val mpm = getSystemService(Context.MEDIA_PROJECTION_SERVICE)
                as MediaProjectionManager
        startActivityForResult(mpm.createScreenCaptureIntent(), REQUEST_SCREEN_CAPTURE)
    }

    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode != REQUEST_SCREEN_CAPTURE) return
        val pending = pendingCaptureResult
        pendingCaptureResult = null
        if (resultCode == RESULT_OK && data != null) {
            CaptureService.projectionResultCode = resultCode
            CaptureService.projectionData = data
            // 顺带直接启动投屏（用户点"开启实时投屏"的预期行为）。
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                startForegroundService(CaptureService.startIntent(this))
            } else {
                @Suppress("DEPRECATION")
                startService(CaptureService.startIntent(this))
            }
            pending?.success(true)
        } else {
            pending?.success(false)
        }
    }

    companion object {
        private const val REQUEST_POST_NOTIFICATIONS = 7001
        private const val REQUEST_SCREEN_CAPTURE = 7002
    }

    /**
     * 当日 MOVE_TO_FOREGROUND（API 29+ 名为 ACTIVITY_RESUMED，值同为 1）事件。
     * 返回 [{packageName, timeMs}, ...]，由 Dart 侧聚合计数。
     */
    private fun foregroundEvents(
        startMs: Long,
        endMs: Long,
        packages: Set<String>?,
    ): List<Map<String, Any>> {
        if (!hasUsageAccess()) return emptyList()
        val usm = getSystemService(Context.USAGE_STATS_SERVICE) as UsageStatsManager
        val events = usm.queryEvents(startMs, endMs) ?: return emptyList()
        val out = mutableListOf<Map<String, Any>>()
        val event = UsageEvents.Event()
        while (events.hasNextEvent()) {
            events.getNextEvent(event)
            // ACTIVITY_RESUMED 与旧名 MOVE_TO_FOREGROUND 同为常量 1，
            // 编译期内联，API 26+ 运行时使用无兼容性问题。
            if (event.eventType == UsageEvents.Event.ACTIVITY_RESUMED) {
                val pkg = event.packageName ?: continue
                if (packages == null || packages.contains(pkg)) {
                    out.add(mapOf("packageName" to pkg, "timeMs" to event.timeStamp))
                }
            }
        }
        return out
    }
}
