package com.example.multi_run_logs

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.graphics.Bitmap
import android.graphics.PixelFormat
import android.hardware.display.DisplayManager
import android.hardware.display.VirtualDisplay
import android.media.ImageReader
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.os.IBinder
import java.io.ByteArrayOutputStream
import java.io.OutputStream
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

/**
 * 被控端截屏推流前台服务（SPEC §6.6）。
 *
 * MediaProjection token 只能由 MainActivity 经 createScreenCaptureIntent
 * 授权获得（进程内存活，存 companion）。启动后用 ImageReader 虚拟显示
 * 抓帧（宽 ≤720 等比缩放，RGBA_8888 → Bitmap → JPEG q70），
 * ~3fps 节流 POST /api/v1/devices/{id}/frames?w=&h=。
 *
 * 配置（device_id / server_url）与 RemoteService 相同，
 * 直接读 FlutterSharedPreferences（key 前缀 flutter.）。
 */
class CaptureService : Service() {

    companion object {
        private const val CHANNEL_ID = "screen_capture"
        private const val NOTIFICATION_ID = 43
        private const val PREFS_FLUTTER = "FlutterSharedPreferences"
        private const val DEFAULT_BASE = "http://10.0.2.2:8080"
        private const val MAX_WIDTH = 720
        private const val JPEG_QUALITY = 70
        private const val FRAME_INTERVAL_MS = 330L // ~3fps

        /** MediaProjection 授权结果（由 MainActivity.onActivityResult 写入）。 */
        @Volatile
        var projectionResultCode: Int = 0

        @Volatile
        var projectionData: Intent? = null

        /** 是否持有可用的授权 token（进程重启后失效需重新授权）。 */
        val hasToken: Boolean get() = projectionData != null

        /** 投流运行中（供 Dart 设置页展示）。 */
        @Volatile
        var running = false
            private set

        /** 已发出的帧数（诊断/meta 用）。 */
        @Volatile
        var framesSent: Long = 0
            private set

        /**
         * 由 RemoteService 在启动前替换：首帧成功 POST 后 countDown，
         * 使 view_start 的 ack 等到"画面真的开始推了"再回 done。
         */
        @Volatile
        var firstFrameLatch: CountDownLatch = CountDownLatch(0)

        fun startIntent(context: Context) =
            Intent(context, CaptureService::class.java)
    }

    private var projection: MediaProjection? = null
    private var reader: ImageReader? = null
    private var virtualDisplay: VirtualDisplay? = null
    private var readerThread: HandlerThread? = null
    private val uploader = Executors.newSingleThreadExecutor()

    @Volatile
    private var lastFrameAt = 0L

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        createChannel()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (running) return START_STICKY
        val data = projectionData
        if (data == null) {
            stopSelf()
            return START_NOT_STICKY
        }
        // Android 14+：必须先以 mediaProjection 类型进入前台，再取 token。
        startForegroundCompat(buildNotification())
        try {
            val mpm = getSystemService(Context.MEDIA_PROJECTION_SERVICE)
                    as MediaProjectionManager
            projection = mpm.getMediaProjection(projectionResultCode, data)
        } catch (_: Exception) {
            stopSelf()
            return START_NOT_STICKY
        }
        // Android 14+ 强制：createVirtualDisplay 前必须注册回调，否则抛
        // IllegalStateException("Must register a callback before starting capture")。
        // 用户从通知栏停止投屏时回调 onStop，服务随之退出。
        projection?.registerCallback(object : MediaProjection.Callback() {
            override fun onStop() {
                stopSelf()
            }
        }, Handler(mainLooper))
        try {
            startCapture()
        } catch (_: Exception) {
            stopSelf()
            return START_NOT_STICKY
        }
        running = true
        return START_STICKY
    }

    private fun startCapture() {
        val metrics = resources.displayMetrics
        // 宽 ≤720 等比缩放；逻辑分辨率（meta/frames w/h）仍报物理像素。
        val scale = if (metrics.widthPixels > MAX_WIDTH) {
            MAX_WIDTH.toFloat() / metrics.widthPixels
        } else {
            1f
        }
        val w = (metrics.widthPixels * scale).toInt().coerceAtLeast(1)
        val h = (metrics.heightPixels * scale).toInt().coerceAtLeast(1)

        val ht = HandlerThread("CaptureReader").also { it.start() }
        readerThread = ht
        val r = ImageReader.newInstance(w, h, PixelFormat.RGBA_8888, 2)
        reader = r
        r.setOnImageAvailableListener({ onFrame(it) }, Handler(ht.looper))
        virtualDisplay = projection?.createVirtualDisplay(
            "remote_capture",
            w, h, metrics.densityDpi,
            DisplayManager.VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR,
            r.surface, null, Handler(ht.looper),
        )
    }

    /** ImageReader 回调：节流 ~3fps，取最新帧转 JPEG 后投递到上传线程。 */
    private fun onFrame(r: ImageReader) {
        val image = try {
            r.acquireLatestImage()
        } catch (_: Exception) {
            null
        } ?: return
        try {
            val now = System.currentTimeMillis()
            if (now - lastFrameAt < FRAME_INTERVAL_MS) return
            lastFrameAt = now

            val plane = image.planes[0]
            val buffer = plane.buffer
            val pixelStride = plane.pixelStride
            val rowStride = plane.rowStride
            val rowPadding = rowStride - pixelStride * image.width
            // buffer 行宽可能大于图像宽，先按 rowStride 建宽图再裁剪。
            val padded = Bitmap.createBitmap(
                image.width + rowPadding / pixelStride,
                image.height,
                Bitmap.Config.ARGB_8888,
            )
            padded.copyPixelsFromBuffer(buffer)
            val jpeg = ByteArrayOutputStream(image.width * image.height / 4)
            Bitmap.createBitmap(padded, 0, 0, image.width, image.height)
                .compress(Bitmap.CompressFormat.JPEG, JPEG_QUALITY, jpeg)
            padded.recycle()
            postFrame(jpeg.toByteArray())
        } catch (_: Exception) {
            // 单帧失败不致命，下一帧继续。
        } finally {
            image.close()
        }
    }

    private fun postFrame(bytes: ByteArray) {
        uploader.execute {
            val id = deviceId() ?: return@execute
            val metrics = resources.displayMetrics
            val url = serverBase() +
                "/api/v1/devices/$id/frames" +
                "?w=${metrics.widthPixels}&h=${metrics.heightPixels}"
            val conn = URL(url).openConnection() as HttpURLConnection
            try {
                conn.requestMethod = "POST"
                conn.connectTimeout = 5_000
                conn.readTimeout = 5_000
                conn.doOutput = true
                conn.setRequestProperty("Content-Type", "image/jpeg")
                conn.setRequestProperty("X-Device-Id", id)
                conn.setFixedLengthStreamingMode(bytes.size)
                val out: OutputStream = conn.outputStream
                out.write(bytes)
                out.flush()
                out.close()
                if (conn.responseCode in 200..299) {
                    framesSent++
                    firstFrameLatch.countDown()
                }
            } catch (_: Exception) {
            } finally {
                conn.disconnect()
            }
        }
    }

    // ---------- Dart 侧写入的配置（与 RemoteService 相同来源） ----------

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

    // ---------- 前台服务 / 清理 ----------

    private fun createChannel() {
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        nm.createNotificationChannel(
            NotificationChannel(CHANNEL_ID, "实时投屏", NotificationManager.IMPORTANCE_LOW)
        )
    }

    private fun buildNotification(): Notification =
        Notification.Builder(this, CHANNEL_ID)
            .setContentTitle("打卡追踪")
            .setContentText("实时投屏中")
            .setSmallIcon(android.R.drawable.stat_notify_sync)
            .setOngoing(true)
            .build()

    private fun startForegroundCompat(n: Notification) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(
                NOTIFICATION_ID, n,
                ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION,
            )
        } else {
            startForeground(NOTIFICATION_ID, n)
        }
    }

    override fun onDestroy() {
        running = false
        try {
            virtualDisplay?.release()
        } catch (_: Exception) {
        }
        virtualDisplay = null
        try {
            reader?.close()
        } catch (_: Exception) {
        }
        reader = null
        try {
            projection?.stop()
        } catch (_: Exception) {
        }
        projection = null
        // MediaProjection token 一次性：stop 后同一份 resultData 无法再次
        // getMediaProjection（实测 logcat "Reusing token: invalid projection"）。
        // 清空使 hasToken=false，view_start 回 need_consent 引导重新授权，
        // 而不是静默启动后 no_frame 失败。
        projectionData = null
        projectionResultCode = 0
        readerThread?.quitSafely()
        readerThread = null
        uploader.shutdown()
        try {
            uploader.awaitTermination(2, TimeUnit.SECONDS)
        } catch (_: InterruptedException) {
        }
        super.onDestroy()
    }
}
