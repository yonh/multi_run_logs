package com.example.multi_run_logs

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.AccessibilityServiceInfo
import android.accessibilityservice.GestureDescription
import android.graphics.Path
import android.graphics.Rect
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import org.json.JSONArray
import org.json.JSONObject
import java.util.ArrayDeque
import java.util.concurrent.CountDownLatch
import java.util.concurrent.ThreadLocalRandom
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicLong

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

        /** 当前前台窗口所属包名（由 TYPE_WINDOW_STATE_CHANGED 事件维护）。 */
        @Volatile
        var activePackage: String? = null
            private set

        /** 窗口变化单调递增序号，供 macro 防误触中断检查（SPEC §6.7）。 */
        val windowChangeSeq = AtomicLong(0)

        /** 在 [x,y]（屏幕物理像素坐标）点击。返回手势是否完成。 */
        fun tap(x: Float, y: Float): Boolean =
            instance?.performTap(x, y) ?: false

        /** 从 [x1,y1] 滑动到 [x2,y2]，时长 [durationMs]。 */
        fun swipe(x1: Float, y1: Float, x2: Float, y2: Float, durationMs: Long): Boolean =
            instance?.performSwipe(x1, y1, x2, y2, durationMs) ?: false

        /** 全局按键：back / home / recents。 */
        fun key(key: String): Boolean =
            instance?.performKey(key) ?: false

        /** 采集当前活动窗口的无障碍可见节点树（SPEC §6.7）。 */
        fun dumpUiTree(maxNodes: Int = 150): JSONObject =
            instance?.collectUiTree(maxNodes) ?: JSONObject().apply {
                put("package_name", activePackage ?: JSONObject.NULL)
                put("window_seq", windowChangeSeq.get())
                put("nodes", JSONArray())
            }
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
        if (event?.eventType == AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED) {
            event.packageName?.toString()?.takeIf { it.isNotEmpty() }?.let {
                activePackage = it
            }
            windowChangeSeq.incrementAndGet()
        }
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
        val rng = ThreadLocalRandom.current()
        val durationMs = rng.nextLong(48L, 112L)
        val dx = rng.nextFloat() * 3.0f - 1.5f
        val dy = rng.nextFloat() * 3.0f - 1.5f
        val path = Path().apply {
            moveTo(x.coerceAtLeast(0f), y.coerceAtLeast(0f))
            lineTo((x + dx).coerceAtLeast(0f), (y + dy).coerceAtLeast(0f))
        }
        // 模拟真实手指按压时长（48-111ms）与微小落点滚动偏移，避免固定 1ms 单点指纹。
        return dispatch(GestureDescription.StrokeDescription(path, 0L, durationMs))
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

    // ---------- UI 树采集（BFS，收集可见可交互/有文本/有 id 的节点） ----------

    private fun collectUiTree(maxNodes: Int): JSONObject {
        val root = try {
            rootInActiveWindow
        } catch (_: Exception) {
            null
        }
        val pkgName = activePackage ?: root?.packageName?.toString()
        val nodes = JSONArray()
        if (root != null && maxNodes > 0) {
            val queue = ArrayDeque<AccessibilityNodeInfo>()
            queue.add(root)
            var visited = 0
            val maxVisit = (maxNodes * 10).coerceAtLeast(1000)
            while (queue.isNotEmpty() && nodes.length() < maxNodes && visited < maxVisit) {
                val node = queue.removeFirst()
                visited++
                try {
                    val textStr = node.text?.toString()
                    val descStr = node.contentDescription?.toString()
                    val idStr = node.viewIdResourceName
                    if (node.isVisibleToUser && (
                            node.isClickable ||
                                !textStr.isNullOrEmpty() ||
                                !descStr.isNullOrEmpty() ||
                                !idStr.isNullOrEmpty()
                            )
                    ) {
                        val rect = Rect()
                        node.getBoundsInScreen(rect)
                        nodes.put(
                            JSONObject().apply {
                                put("text", textStr ?: "")
                                put("desc", descStr ?: "")
                                put("id", idStr ?: "")
                                put("cls", node.className?.toString() ?: "")
                                put("clickable", node.isClickable)
                                put(
                                    "bounds",
                                    JSONArray().apply {
                                        put(rect.left)
                                        put(rect.top)
                                        put(rect.right)
                                        put(rect.bottom)
                                    },
                                )
                            },
                        )
                    }
                    if (nodes.length() < maxNodes) {
                        val count = try {
                            node.childCount
                        } catch (_: Exception) {
                            0
                        }
                        for (i in 0 until count) {
                            val child = try {
                                node.getChild(i)
                            } catch (_: Exception) {
                                null
                            }
                            if (child != null) queue.add(child)
                        }
                    }
                } finally {
                    try {
                        @Suppress("DEPRECATION")
                        node.recycle()
                    } catch (_: Exception) {
                    }
                }
            }
            while (queue.isNotEmpty()) {
                val leftover = queue.removeFirst()
                try {
                    @Suppress("DEPRECATION")
                    leftover.recycle()
                } catch (_: Exception) {
                }
            }
        }
        return JSONObject().apply {
            put("package_name", pkgName ?: JSONObject.NULL)
            put("window_seq", windowChangeSeq.get())
            put("nodes", nodes)
        }
    }
}
