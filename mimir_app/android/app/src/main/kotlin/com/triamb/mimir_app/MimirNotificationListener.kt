package com.triamb.mimir_app

import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import io.flutter.plugin.common.EventChannel

class MimirNotificationListener : NotificationListenerService() {
    override fun onListenerConnected() {
        instance = this
    }

    override fun onListenerDisconnected() {
        if (instance === this) instance = null
    }

    override fun onNotificationPosted(sbn: StatusBarNotification) {
        val extras = sbn.notification.extras
        val title = extras.getCharSequence("android.title")?.toString().orEmpty()
        val text = extras.getCharSequence("android.text")?.toString().orEmpty()
        val subText = extras.getCharSequence("android.subText")?.toString().orEmpty()
        val fingerprint = "${sbn.key}|$title|$text|$subText"
        if (isDuplicate(fingerprint)) return

        val payload = mapOf(
            "package" to sbn.packageName,
            "title" to title,
            "text" to text,
            "subText" to subText,
            "postTime" to sbn.postTime,
        )
        eventSink?.success(payload)
    }

    companion object {
        @Volatile
        var instance: MimirNotificationListener? = null
            private set
        private var eventSink: EventChannel.EventSink? = null
        private val recent = LinkedHashMap<String, Long>()
        private const val DEDUPE_WINDOW_MS = 2500L

        @Synchronized
        private fun isDuplicate(fingerprint: String): Boolean {
            val now = System.currentTimeMillis()
            val last = recent[fingerprint]
            recent.entries.removeIf { now - it.value > DEDUPE_WINDOW_MS }
            recent[fingerprint] = now
            return last != null && now - last < DEDUPE_WINDOW_MS
        }

        val streamHandler = object : EventChannel.StreamHandler {
            override fun onListen(arguments: Any?, events: EventChannel.EventSink?) {
                eventSink = events
            }

            override fun onCancel(arguments: Any?) {
                eventSink = null
            }
        }
    }
}
