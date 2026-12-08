package com.antigravity.whatsappcollator.service

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import androidx.core.content.ContextCompat
import com.antigravity.whatsappcollator.data.AppRepository

class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action == Intent.ACTION_BOOT_COMPLETED) {
            val repo = AppRepository(context.applicationContext)
            if (repo.settings.value.autoStartOnBoot) {
                val svcIntent = Intent(context, WhatsAppMonitorService::class.java)
                ContextCompat.startForegroundService(context, svcIntent)
            }
        }
    }
}
