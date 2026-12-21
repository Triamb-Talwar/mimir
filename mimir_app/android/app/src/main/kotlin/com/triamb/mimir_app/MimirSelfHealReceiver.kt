package com.triamb.mimir_app

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.provider.Settings

/**
 * An app update switches the accessibility service off. If WRITE_SECURE_SETTINGS
 * was granted over ADB, switch it back on; without it this does nothing.
 */
class MimirSelfHealReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        try {
            val svc = "com.triamb.mimir_app/com.triamb.mimir_app.MimirAccessibilityService"
            val cr = context.contentResolver
            val cur = Settings.Secure.getString(cr, Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES) ?: ""
            if (cur.split(':').contains(svc)) return
            Settings.Secure.putString(
                cr, Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES,
                if (cur.isEmpty()) svc else "$cur:$svc"
            )
            Settings.Secure.putInt(cr, Settings.Secure.ACCESSIBILITY_ENABLED, 1)
        } catch (_: Exception) {}
    }
}
