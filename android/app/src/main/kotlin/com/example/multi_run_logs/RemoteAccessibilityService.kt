package com.example.multi_run_logs

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.AccessibilityServiceInfo
import android.accessibilityservice.GestureDescription
import android.graphics.Path
import android.view.accessibility.AccessibilityEvent
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

/**
 * 被控端无障碍服务（SPEC §6.6）：把服务端下发的 tap/swipe/key
 * 指令转换为 dispatchGesture / performGlobalAction。
 *
 * 与 RemoteService 同进程，通过 companion [instance] 暴露能力；
 * 用户在系统设置里启用/停用时会走 onServiceConnected/onDestroy。
 */
class RemoteAccessibilityService : AccessibilityService() {

    companion object {
        /** 服务已绑定且可用；null 表示用户未启用（指令回 failed accessibility_off）。 */
        @Volatile
        var instance: RemoteAccessibilityService? = null
            private set

        val isEnabled: Boolean get() = instance != null

        /** 在 [x,y]（屏幕物理像素坐标）点击。返回手势是否完成。 */
        fun tap(x: Float, y: Float): Boolean =
            instance?.performTap(x, y) ?: false

        /** 从 [x1,y1] 滑动到 [x2,y2]，时长 [durationMs]。 */
        fun swipe(x1: Float, y1: Float, x2: Float, y2: Float, durationMs: Long): Boolean =
            instance?.performSwipe(x1, y1, x2, y2, durationMs) ?: false

        /** 全局按键：back / home / recents。 */
        fun key(key: String): Boolean =
            instance?.performKey(key) ?: false
    }

    override fun onServiceConnected() {
        super.onServiceConnected()
        // 保险：确保 config 里的事件类型/手势能力生效（xml 已声明，这里显式兜底）。
        serviceInfo = (serviceInfo ?: AccessibilityServiceInfo()).apply {
            flags = flags or AccessibilityServiceInfo.FLAG_RETRIEVE_INTERACTIVE_WINDOWS
        }
        instance = this
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        // 不消费事件；能力仅为手势注入 + 窗口读取声明。
    }

    override fun onInterrupt() {}

    override fun onDestroy() {
        instance = null
        super.onDestroy()
    }

    override fun onUnbind(intent: android.content.Intent?): Boolean {
        instance = null
        return super.onUnbind(intent)
    }

    // ---------- 手势执行（dispatchGesture 为异步回调，用 latch 拿结果） ----------

    private fun performTap(x: Float, y: Float): Boolean {
        val path = Path().apply { moveTo(x, y) }
        // 时长 1ms 的单点 stroke 即为点击。
        return dispatch(GestureDescription.StrokeDescription(path, 0L, 1L))
    }

    private fun performSwipe(
        x1: Float, y1: Float, x2: Float, y2: Float, durationMs: Long,
    ): Boolean {
        val path = Path().apply {
            moveTo(x1, y1)
            lineTo(x2, y2)
        }
        return dispatch(
            GestureDescription.StrokeDescription(path, 0L, durationMs.coerceAtLeast(1L))
        )
    }

    private fun performKey(key: String): Boolean = when (key) {
        "back" -> performGlobalAction(GLOBAL_ACTION_BACK)
        "home" -> performGlobalAction(GLOBAL_ACTION_HOME)
        "recents" -> performGlobalAction(GLOBAL_ACTION_RECENTS)
        else -> false
    }

    /** dispatchGesture + 等待完成回调（最长 3s），返回是否成功完成。 */
    private fun dispatch(stroke: GestureDescription.StrokeDescription): Boolean {
        val latch = CountDownLatch(1)
        val completed = AtomicBoolean(false)
        val accepted = try {
            dispatchGesture(
                GestureDescription.Builder().addStroke(stroke).build(),
                object : GestureResultCallback() {
                    override fun onCompleted(gestureDescription: GestureDescription?) {
                        completed.set(true)
                        latch.countDown()
                    }

                    override fun onCancelled(gestureDescription: GestureDescription?) {
                        latch.countDown()
                    }
                },
                null,
            )
        } catch (_: Exception) {
            false
        }
        if (!accepted) return false
        latch.await(3, TimeUnit.SECONDS)
        return completed.get()
    }
}
