package com.triamb.mimir_app

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder

/**
 * Foreground service (type: microphone) that keeps the Vosk wake-word listener
 * alive when the app is backgrounded or swiped away — the same trick Google/
 * Siri use to stay always-on. Android 11+ blocks background mic access unless a
 * microphone-typed foreground service is running, so the wake word only works
 * in the background while this service is up.
 */
class WakeWordService : Service() {
    // Battery: only hold the mic while the screen is on. You don't say the wake
    // word to a phone asleep in your pocket, and the screen is off most of the
    // day — this cuts the always-on cost dramatically.
    private val screenReceiver = object : android.content.BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            when (intent.action) {
                Intent.ACTION_SCREEN_OFF -> WakeWordManager.pause()
                Intent.ACTION_SCREEN_ON -> WakeWordManager.resume(applicationContext)
            }
        }
    }
    private var screenReceiverRegistered = false

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            // User tapped "Stop listening" — turn it off and stay off until
            // they re-enable it in Settings.
            WakeWordManager.setEnabledPref(applicationContext, false)
            WakeWordManager.stop()
            stopForeground(STOP_FOREGROUND_REMOVE)
            stopSelf()
            return START_NOT_STICKY
        }
        try {
            startInForeground()
            if (!screenReceiverRegistered) {
                registerReceiver(
                    screenReceiver,
                    android.content.IntentFilter().apply {
                        addAction(Intent.ACTION_SCREEN_ON)
                        addAction(Intent.ACTION_SCREEN_OFF)
                    },
                )
                screenReceiverRegistered = true
            }
            WakeWordManager.start(applicationContext)
        } catch (t: Throwable) {
            // e.g. mic permission not yet granted for a mic-typed FGS.
            android.util.Log.e("WakeWord", "service start failed: ${t.message}")
            stopSelf()
            return START_NOT_STICKY
        }
        return START_STICKY
    }

    private fun startInForeground() {
        val channelId = "mimir_wake_word"
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
            if (nm.getNotificationChannel(channelId) == null) {
                nm.createNotificationChannel(
                    NotificationChannel(
                        channelId,
                        "Mimir voice wake",
                        NotificationManager.IMPORTANCE_LOW,
                    ).apply { description = "Listening for the wake word" }
                )
            }
        }
        val stopIntent = Intent(this, WakeWordService::class.java).apply {
            action = ACTION_STOP
        }
        val stopPending = PendingIntent.getService(
            this, 0, stopIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        val notification: Notification = Notification.Builder(this, channelId)
            .setContentTitle("Mimir is listening")
            .setContentText("Say \"Mimir\" or \"Jarvis\"")
            .setSmallIcon(android.R.drawable.ic_btn_speak_now)
            .setOngoing(true)
            .addAction(
                android.R.drawable.ic_lock_silent_mode,
                "Stop listening",
                stopPending,
            )
            .build()

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(
                NOTIFICATION_ID,
                notification,
                ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE,
            )
        } else {
            startForeground(NOTIFICATION_ID, notification)
        }
    }

    override fun onDestroy() {
        if (screenReceiverRegistered) {
            try {
                unregisterReceiver(screenReceiver)
            } catch (_: Exception) {}
            screenReceiverRegistered = false
        }
        WakeWordManager.stop()
        super.onDestroy()
    }

    companion object {
        private const val NOTIFICATION_ID = 4711
        const val ACTION_STOP = "com.triamb.mimir_app.STOP_WAKE_WORD"

        fun start(context: Context) {
            val intent = Intent(context, WakeWordService::class.java)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                context.startForegroundService(intent)
            } else {
                context.startService(intent)
            }
        }

        fun stop(context: Context) {
            context.stopService(Intent(context, WakeWordService::class.java))
        }
    }
}
