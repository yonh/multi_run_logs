package com.example.multi_run_logs

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.os.Build

/**
 * 开机拉起 RemoteService（被控端常驻，SPEC §6.5）。
 * Android 12+ 对后台起前台服务有限制，但 BOOT_COMPLETED 在豁免清单内。
 */
class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != Intent.ACTION_BOOT_COMPLETED) return
        val service = RemoteService.startIntent(context)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            context.startForegroundService(service)
        } else {
            @Suppress("DEPRECATION")
            context.startService(service)
        }
    }
}
