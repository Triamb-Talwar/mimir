package com.triamb.mimir_app

import android.Manifest
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.RemoteInput
import android.content.BroadcastReceiver
import android.content.ComponentName
import android.content.ContentUris
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager.PERMISSION_GRANTED
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraManager
import android.media.AudioManager
import android.media.MediaMetadata
import android.media.session.MediaController
import android.media.session.MediaSessionManager
import android.media.session.PlaybackState
import android.net.Uri
import android.os.BatteryManager
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.os.Looper
import android.provider.CalendarContract
import android.provider.Settings
import android.telephony.SmsManager
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.TimeZone
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/** Own subclass so the manifest merger never collides with a plugin's FileProvider. */
class MimirFileProvider : FileProvider()

/**
 * Quick-fire phone tools (plan section 4a). Every call returns proof of what
 * happened: {ok:true, ...facts} or {ok:false, error}.
 */
class PhoneTools(context: Context) {
    private val ctx = context.applicationContext
    private val pkg = ctx.packageName

    // ponytail: mirrors MimirConfig.publicBaseUrl in lib/config.dart; change both together.
    private val apkUrl = "https://your-host.your-tailnet.ts.net/phone/app/apk"

    private fun fail(msg: String, vararg more: Pair<String, Any?>) =
        mapOf("ok" to false, "error" to msg) + more

    private fun granted(perm: String) = ctx.checkSelfPermission(perm) == PERMISSION_GRANTED

    private fun needPerm(perm: String): Map<String, Any?> = fail(
        "$perm is not granted",
        "grant_with" to "adb shell pm grant $pkg $perm",
    )

    private fun int(args: Map<*, *>, key: String) = args[key]?.toString()?.toDoubleOrNull()?.toInt()

    /** Sync tools; null when [tool] is not one of ours. */
    fun run(tool: String, args: Map<*, *>): Map<String, Any?>? = when (tool) {
        "phone.media" -> media(args["action"]?.toString())
        "phone.notifications" -> notifications(args)
        "phone.calendar" -> calendar(args)
        "phone.volume" -> volume(args)
        "phone.dnd" -> dnd(args["on"]?.toString()?.toBooleanStrictOrNull())
        "phone.battery" -> battery()
        "phone.screen_time" -> screenTime(args["package"]?.toString())
        "phone.torch" -> torch(args["on"]?.toString()?.toBooleanStrictOrNull())
        "phone.brightness" -> brightness(int(args, "level"))
        "comm.call" -> call(args["phone"]?.toString() ?: args["number"]?.toString())
        else -> null
    }

    /** Tools that finish later; returns false when [tool] is not one of ours. */
    fun runAsync(tool: String, args: Map<*, *>, done: (Map<String, Any?>) -> Unit): Boolean {
        when (tool) {
            "phone.screenshot" -> captureScreen(720) { b64 ->
                done(
                    if (b64 == null) fail("screenshot failed (accessibility service not running or capture refused)")
                    else mapOf("ok" to true, "jpeg_b64" to b64, "chars" to b64.length)
                )
            }
            "phone.update_app" -> Thread { done(updateApp()) }.start()
            "comm.sms_send" -> sendSms(
                args["phone"]?.toString() ?: args["number"]?.toString(),
                args["body"]?.toString() ?: args["message"]?.toString(),
                done,
            )
            else -> return false
        }
        return true
    }

    // ---- media ----------------------------------------------------------

    private fun controller(): MediaController? {
        val sessions = (ctx.getSystemService(Context.MEDIA_SESSION_SERVICE) as MediaSessionManager)
            .getActiveSessions(ComponentName(ctx, MimirNotificationListener::class.java))
        return sessions.firstOrNull { it.playbackState?.state == PlaybackState.STATE_PLAYING }
            ?: sessions.firstOrNull()
    }

    private fun mediaStatus(c: MediaController): Map<String, Any?> = mapOf(
        "app" to c.packageName,
        "title" to c.metadata?.getString(MediaMetadata.METADATA_KEY_TITLE),
        "artist" to c.metadata?.getString(MediaMetadata.METADATA_KEY_ARTIST),
        "playing" to (c.playbackState?.state == PlaybackState.STATE_PLAYING),
    )

    private fun media(action: String?): Map<String, Any?> {
        val c = try {
            controller()
        } catch (e: SecurityException) {
            return fail("notification access is not granted, so media sessions are hidden", "grant_with" to LISTENER_ADB)
        } ?: return fail("no active media session")
        val t = c.transportControls
        when (action) {
            "status" -> return mapOf("ok" to true) + mediaStatus(c)
            "play" -> t.play()
            "pause" -> t.pause()
            "toggle" -> if (c.playbackState?.state == PlaybackState.STATE_PLAYING) t.pause() else t.play()
            "next" -> t.skipToNext()
            "previous" -> t.skipToPrevious()
            else -> return fail("action must be play|pause|toggle|next|previous|status")
        }
        Thread.sleep(400) // let the player publish its new state
        return mapOf("ok" to true, "action" to action) + mediaStatus(c)
    }

    // ---- notifications ---------------------------------------------------

    private fun notifications(args: Map<*, *>): Map<String, Any?> {
        val l = MimirNotificationListener.instance
            ?: return fail("notification listener not connected", "grant_with" to LISTENER_ADB)
        val action = args["action"]?.toString()
        val key = args["key"]?.toString()
        val sbn = key?.let { k -> l.activeNotifications.firstOrNull { it.key == k } }
        return when (action) {
            "list" -> {
                val rows = l.activeNotifications
                    .filter { it.isClearable && it.packageName != pkg }
                    .sortedByDescending { it.postTime }
                    .take(15)
                    .map {
                        val e = it.notification.extras
                        mapOf(
                            "key" to it.key,
                            "app" to it.packageName,
                            "title" to e.getCharSequence("android.title")?.toString()?.take(80),
                            "text" to e.getCharSequence("android.text")?.toString()?.take(200),
                            "can_reply" to (replyAction(it.notification) != null),
                        )
                    }
                mapOf("ok" to true, "count" to rows.size, "notifications" to rows)
            }
            "dismiss" -> {
                if (sbn == null) return fail("no notification with that key (it may have been cleared)")
                l.cancelNotification(sbn.key)
                Thread.sleep(300)
                mapOf("ok" to true, "key" to sbn.key, "gone" to (l.activeNotifications.none { it.key == sbn.key }))
            }
            "reply" -> {
                val text = args["text"]?.toString()?.takeIf { it.isNotBlank() } ?: return fail("missing text")
                if (sbn == null) return fail("no notification with that key (it may have been cleared)")
                val act = replyAction(sbn.notification) ?: return fail("this notification has no reply action")
                try {
                    val fill = Intent()
                    val bundle = android.os.Bundle()
                    val inputs = act.remoteInputs.filter { it.allowFreeFormInput }.ifEmpty { act.remoteInputs.toList() }
                    inputs.forEach { bundle.putCharSequence(it.resultKey, text) }
                    RemoteInput.addResultsToIntent(act.remoteInputs, fill, bundle)
                    act.actionIntent.send(ctx, 0, fill)
                    mapOf("ok" to true, "key" to sbn.key, "app" to sbn.packageName, "replied" to text)
                } catch (e: Exception) {
                    fail(e.message ?: e.javaClass.simpleName)
                }
            }
            else -> fail("action must be list|reply|dismiss")
        }
    }

    private fun replyAction(n: android.app.Notification): android.app.Notification.Action? =
        n.actions?.firstOrNull { a -> a.remoteInputs?.any { it.allowFreeFormInput } == true }

    // ---- calendar --------------------------------------------------------

    private val isoFmt get() = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss", Locale.US)

    private fun parseLocal(s: String): Long? = try {
        val v = if (s.length == 16) "$s:00" else s.take(19)
        isoFmt.parse(v)?.time
    } catch (e: Exception) { null }

    /** Primary Google calendar: isPrimary=1, else owner==account, else any writable. */
    private fun primaryCalendar(): Pair<Long, String>? {
        ctx.contentResolver.query(
            CalendarContract.Calendars.CONTENT_URI,
            arrayOf(CalendarContract.Calendars._ID, CalendarContract.Calendars.ACCOUNT_NAME,
                CalendarContract.Calendars.OWNER_ACCOUNT, "isPrimary"),
            "${CalendarContract.Calendars.CALENDAR_ACCESS_LEVEL} >= ? AND ${CalendarContract.Calendars.ACCOUNT_TYPE} = ?",
            arrayOf("500", "com.google"), null
        )?.use { c ->
            var primary: Pair<Long, String>? = null
            var owner: Pair<Long, String>? = null
            var any: Pair<Long, String>? = null
            while (c.moveToNext()) {
                val row = c.getLong(0) to (c.getString(1) ?: "")
                any = any ?: row
                if (c.getString(1) == c.getString(2)) owner = owner ?: row
                if (c.getInt(3) == 1) primary = primary ?: row
            }
            return primary ?: owner ?: any
        }
        return null
    }

    private fun calendar(args: Map<*, *>): Map<String, Any?> {
        val action = args["action"]?.toString()
        val perm = if (action == "add") Manifest.permission.WRITE_CALENDAR else Manifest.permission.READ_CALENDAR
        if (!granted(perm)) return needPerm(perm)
        val cr = ctx.contentResolver
        return when (action) {
            "list" -> {
                val days = (int(args, "days") ?: 7).coerceIn(1, 60)
                val from = System.currentTimeMillis()
                val b = CalendarContract.Instances.CONTENT_URI.buildUpon()
                ContentUris.appendId(b, from)
                ContentUris.appendId(b, from + days * 86_400_000L)
                val rows = mutableListOf<Map<String, Any?>>()
                cr.query(
                    b.build(),
                    arrayOf("title", "begin", "end", "eventLocation", "allDay"),
                    null, null, "begin ASC"
                )?.use { c ->
                    while (c.moveToNext() && rows.size < 50) {
                        val allDay = c.getInt(4) == 1
                        val f = if (allDay) SimpleDateFormat("yyyy-MM-dd", Locale.US).apply { timeZone = TimeZone.getTimeZone("UTC") } else isoFmt
                        rows.add(mapOf(
                            "title" to c.getString(0),
                            "start" to f.format(Date(c.getLong(1))),
                            "end" to f.format(Date(c.getLong(2))),
                            "location" to c.getString(3)?.takeIf { it.isNotBlank() },
                            "all_day" to allDay,
                        ))
                    }
                }
                mapOf("ok" to true, "days" to days, "count" to rows.size, "events" to rows)
            }
            "add" -> {
                val title = args["title"]?.toString()?.takeIf { it.isNotBlank() } ?: return fail("missing title")
                val start = parseLocal(args["start"]?.toString().orEmpty()) ?: return fail("start must be local ISO like 2026-10-28T15:00")
                val end = args["end"]?.toString()?.takeIf { it.isNotBlank() }?.let { parseLocal(it) ?: return fail("end must be local ISO") }
                    ?: (start + 3_600_000L)
                if (end <= start) return fail("end must be after start")
                val (calId, account) = primaryCalendar() ?: return fail("no writable Google calendar found")
                val v = ContentValues().apply {
                    put(CalendarContract.Events.CALENDAR_ID, calId)
                    put(CalendarContract.Events.TITLE, title)
                    put(CalendarContract.Events.DTSTART, start)
                    put(CalendarContract.Events.DTEND, end)
                    put(CalendarContract.Events.EVENT_TIMEZONE, TimeZone.getDefault().id)
                    args["location"]?.toString()?.takeIf { it.isNotBlank() }?.let { put(CalendarContract.Events.EVENT_LOCATION, it) }
                }
                val uri = cr.insert(CalendarContract.Events.CONTENT_URI, v) ?: return fail("calendar insert returned nothing")
                val id = ContentUris.parseId(uri)
                // Proof: read the row back.
                cr.query(uri, arrayOf("title", "dtstart", "dtend", "eventLocation"), null, null, null)?.use { c ->
                    if (c.moveToFirst()) return mapOf(
                        "ok" to true, "event_id" to id, "calendar" to account,
                        "title" to c.getString(0), "start" to isoFmt.format(Date(c.getLong(1))),
                        "end" to isoFmt.format(Date(c.getLong(2))), "location" to c.getString(3),
                    )
                }
                fail("inserted event $id but could not read it back")
            }
            else -> fail("action must be list|add")
        }
    }

    // ---- volume / dnd / battery / torch / brightness ---------------------

    private fun volume(args: Map<*, *>): Map<String, Any?> {
        val name = args["stream"]?.toString() ?: "media"
        val stream = when (name) {
            "media" -> AudioManager.STREAM_MUSIC
            "ring" -> AudioManager.STREAM_RING
            "alarm" -> AudioManager.STREAM_ALARM
            else -> return fail("stream must be media|ring|alarm")
        }
        val am = ctx.getSystemService(Context.AUDIO_SERVICE) as AudioManager
        val max = am.getStreamMaxVolume(stream)
        val pct = { raw: Int -> Math.round(raw * 100f / max) }
        val target = int(args, "level")?.let { Math.round(it.coerceIn(0, 100) * max / 100f) }
            ?: int(args, "delta")?.let { (am.getStreamVolume(stream) + Math.round(it * max / 100f)).coerceIn(0, max) }
            ?: return fail("give level (0-100) or delta")
        return try {
            am.setStreamVolume(stream, target, 0)
            val now = am.getStreamVolume(stream)
            mapOf("ok" to (now == target), "stream" to name, "level" to pct(now), "raw" to now, "max" to max)
        } catch (e: SecurityException) {
            fail("Android refused (ring volume needs Do Not Disturb access)", "grant_with" to DND_ADB)
        }
    }

    private fun dnd(on: Boolean?): Map<String, Any?> {
        if (on == null) return fail("on must be true or false")
        val nm = ctx.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        if (!nm.isNotificationPolicyAccessGranted) {
            return fail("Do Not Disturb access is not granted", "grant_with" to DND_ADB)
        }
        nm.setInterruptionFilter(if (on) NotificationManager.INTERRUPTION_FILTER_PRIORITY else NotificationManager.INTERRUPTION_FILTER_ALL)
        val now = nm.currentInterruptionFilter
        return mapOf("ok" to true, "on" to (now != NotificationManager.INTERRUPTION_FILTER_ALL), "filter" to now)
    }

    /** Android's own on-screen minutes per app since midnight (Digital
     *  Wellbeing's source). Evidence Mimir can't be argued out of: on
     *  2026-10-28 he said "I didn't even use it" and Mimir took his word. */
    private fun screenTime(pkg: String?): Map<String, Any?> {
        val usm = ctx.getSystemService(android.app.usage.UsageStatsManager::class.java)
        val start = java.util.Calendar.getInstance().apply {
            set(java.util.Calendar.HOUR_OF_DAY, 0); set(java.util.Calendar.MINUTE, 0)
            set(java.util.Calendar.SECOND, 0); set(java.util.Calendar.MILLISECOND, 0)
        }.timeInMillis
        val stats = usm.queryAndAggregateUsageStats(start, System.currentTimeMillis())
        if (stats.isEmpty()) return fail("no usage data (usage access not granted?)")
        val minutes = stats.mapValues { it.value.totalTimeInForeground / 60_000 }.filterValues { it > 0 }
        if (pkg != null) return mapOf("ok" to true, "package" to pkg, "minutes_today" to (minutes[pkg] ?: 0L),
            "last_used" to stats[pkg]?.lastTimeUsed?.let { java.util.Date(it).toString() })
        return mapOf("ok" to true, "top_today_minutes" to minutes.entries.sortedByDescending { it.value }
            .take(8).associate { it.key to it.value })
    }

    private fun battery(): Map<String, Any?> {
        val i = ctx.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
            ?: return fail("battery state unavailable")
        val level = i.getIntExtra(BatteryManager.EXTRA_LEVEL, -1) * 100 / i.getIntExtra(BatteryManager.EXTRA_SCALE, 100)
        val status = i.getIntExtra(BatteryManager.EXTRA_STATUS, -1)
        return mapOf(
            "ok" to true, "level" to level,
            "charging" to (status == BatteryManager.BATTERY_STATUS_CHARGING || status == BatteryManager.BATTERY_STATUS_FULL),
            "plugged" to (i.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0) != 0),
        )
    }

    private fun torch(on: Boolean?): Map<String, Any?> {
        if (on == null) return fail("on must be true or false")
        val cm = ctx.getSystemService(Context.CAMERA_SERVICE) as CameraManager
        val id = cm.cameraIdList.firstOrNull {
            val ch = cm.getCameraCharacteristics(it)
            ch.get(CameraCharacteristics.FLASH_INFO_AVAILABLE) == true &&
                ch.get(CameraCharacteristics.LENS_FACING) == CameraCharacteristics.LENS_FACING_BACK
        } ?: return fail("no flash unit")
        // Proof: wait for the system's own torch callback (background looper, so main is not blocked).
        val thread = HandlerThread("torch").apply { start() }
        val latch = CountDownLatch(1)
        val cb = object : CameraManager.TorchCallback() {
            override fun onTorchModeChanged(cameraId: String, enabled: Boolean) {
                if (cameraId == id && enabled == on) latch.countDown()
            }
        }
        return try {
            cm.registerTorchCallback(cb, Handler(thread.looper))
            cm.setTorchMode(id, on)
            val confirmed = latch.await(1500, TimeUnit.MILLISECONDS)
            mapOf("ok" to confirmed, "on" to on, "camera" to id) + if (confirmed) emptyMap() else mapOf("error" to "torch did not confirm (camera busy?)")
        } catch (e: Exception) {
            fail(e.message ?: e.javaClass.simpleName)
        } finally {
            cm.unregisterTorchCallback(cb)
            thread.quitSafely()
        }
    }

    private fun brightness(level: Int?): Map<String, Any?> {
        if (level == null) return fail("missing level (0-100)")
        if (!Settings.System.canWrite(ctx)) {
            return fail("WRITE_SETTINGS is not granted", "grant_with" to "adb shell appops set $pkg WRITE_SETTINGS allow")
        }
        val raw = Math.round(level.coerceIn(0, 100) * 255 / 100f)
        val cr = ctx.contentResolver
        Settings.System.putInt(cr, Settings.System.SCREEN_BRIGHTNESS_MODE, Settings.System.SCREEN_BRIGHTNESS_MODE_MANUAL)
        Settings.System.putInt(cr, Settings.System.SCREEN_BRIGHTNESS, raw)
        val now = Settings.System.getInt(cr, Settings.System.SCREEN_BRIGHTNESS, -1)
        return mapOf("ok" to (now == raw), "level" to Math.round(now * 100 / 255f), "raw" to now)
    }

    // ---- calls and sms -----------------------------------------------------

    private fun call(phone: String?): Map<String, Any?> {
        val target = phone?.takeIf { it.isNotBlank() } ?: return fail("missing phone")
        if (!granted(Manifest.permission.CALL_PHONE)) return needPerm(Manifest.permission.CALL_PHONE)
        return try {
            ctx.startActivity(
                Intent(Intent.ACTION_CALL, Uri.parse("tel:${Uri.encode(target)}")).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            )
            mapOf("ok" to true, "phone" to target, "call_started" to true)
        } catch (e: Exception) {
            fail(e.message ?: e.javaClass.simpleName, "phone" to target)
        }
    }

    private fun sendSms(phone: String?, body: String?, done: (Map<String, Any?>) -> Unit) {
        val target = phone?.takeIf { it.isNotBlank() } ?: return done(fail("missing phone"))
        val text = body?.takeIf { it.isNotBlank() } ?: return done(fail("missing message"))
        if (!granted(Manifest.permission.SEND_SMS)) return done(needPerm(Manifest.permission.SEND_SMS))
        val sms = if (Build.VERSION.SDK_INT >= 31) ctx.getSystemService(SmsManager::class.java) else @Suppress("DEPRECATION") SmsManager.getDefault()
        val parts = sms.divideMessage(text)
        val action = "$pkg.SMS_SENT.${System.nanoTime()}"
        val main = Handler(Looper.getMainLooper())
        var left = parts.size
        var finished = false
        lateinit var rx: BroadcastReceiver
        fun finish(r: Map<String, Any?>) {
            if (finished) return
            finished = true
            try { ctx.unregisterReceiver(rx) } catch (_: Exception) {}
            done(r + mapOf("phone" to target, "parts" to parts.size))
        }
        rx = object : BroadcastReceiver() {
            override fun onReceive(c: Context, i: Intent) {
                if (resultCode != android.app.Activity.RESULT_OK) finish(fail("carrier/radio rejected the SMS (code $resultCode)"))
                else if (--left == 0) finish(mapOf("ok" to true, "sent" to true))
            }
        }
        ContextCompat.registerReceiver(ctx, rx, IntentFilter(action), ContextCompat.RECEIVER_NOT_EXPORTED)
        main.postDelayed({ finish(fail("no send confirmation within 20s")) }, 20_000)
        try {
            val pi = PendingIntent.getBroadcast(ctx, 0, Intent(action).setPackage(pkg), PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_ONE_SHOT)
            sms.sendMultipartTextMessage(target, null, parts, ArrayList(parts.map { pi }), null)
        } catch (e: Exception) {
            finish(fail(e.message ?: e.javaClass.simpleName))
        }
    }

    // ---- self update ---------------------------------------------------------

    private fun updateApp(): Map<String, Any?> {
        if (!ctx.packageManager.canRequestPackageInstalls()) {
            return fail(
                "installing apps is not allowed for Mimir",
                "grant_with" to "adb shell appops set $pkg REQUEST_INSTALL_PACKAGES allow",
            )
        }
        val prefs = ctx.getSharedPreferences("FlutterSharedPreferences", Context.MODE_PRIVATE)
        val token = prefs.getString("flutter.mimir_token", null) ?: return fail("no mimir_token saved in the app yet")
        // Public Funnel address first, then the Pi's LAN address: his home
        // router can't resolve the Funnel name.
        val urls = (prefs.getString("flutter.mimir_base_urls", null)?.split(',')
            ?.map { "${it.trim()}/phone/app/apk" } ?: emptyList()).ifEmpty { listOf(apkUrl) }
        val dir = File(ctx.cacheDir, "update").apply { mkdirs() }
        val apk = File(dir, "mimir.apk")
        return try {
            var lastError = "no address worked"
            val got = urls.any { url ->
                try {
                    val conn = URL(url).openConnection() as HttpURLConnection
                    conn.setRequestProperty("X-Mimir-Token", token)
                    conn.connectTimeout = 15_000
                    conn.readTimeout = 60_000
                    if (conn.responseCode != 200) { lastError = "HTTP ${conn.responseCode} from $url"; false }
                    else { conn.inputStream.use { i -> apk.outputStream().use { o -> i.copyTo(o) } }; true }
                } catch (e: Exception) { lastError = "${e.javaClass.simpleName} for $url"; false }
            }
            if (!got) return fail("download failed: $lastError")
            val bytes = apk.length()
            val magic = apk.inputStream().use { ByteArray(2).also { b -> it.read(b) } }
            if (bytes < 1_000_000 || magic[0] != 'P'.code.toByte() || magic[1] != 'K'.code.toByte()) {
                return fail("downloaded file is not an APK ($bytes bytes)")
            }
            val uri = FileProvider.getUriForFile(ctx, "$pkg.fileprovider", apk)
            val install = Intent(Intent.ACTION_VIEW)
                .setDataAndType(uri, "application/vnd.android.package-archive")
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
            // Android blocks a background app from opening the installer over
            // another app (he was on a call, 2026-10-27), so also post a
            // notification he can tap.
            val nm = ctx.getSystemService(NotificationManager::class.java)
            nm.createNotificationChannel(android.app.NotificationChannel(
                "mimir_update", "Mimir updates", NotificationManager.IMPORTANCE_HIGH))
            nm.notify(4711, android.app.Notification.Builder(ctx, "mimir_update")
                .setSmallIcon(android.R.drawable.stat_sys_download_done)
                .setContentTitle("Mimir update ready")
                .setContentText("Tap to install")
                .setAutoCancel(true)
                .setContentIntent(PendingIntent.getActivity(ctx, 4711, install,
                    PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT))
                .build())
            val shown = try { ctx.startActivity(install); true } catch (_: Exception) { false }
            mapOf("ok" to true, "bytes" to bytes, "installer_shown" to shown,
                "notification" to "\"Mimir update ready\" posted: tap it if the installer didn't open")
        } catch (e: Exception) {
            fail(e.message ?: e.javaClass.simpleName)
        }
    }

    private companion object {
        const val LISTENER_ADB = "adb shell cmd notification allow_listener com.triamb.mimir_app/com.triamb.mimir_app.MimirNotificationListener"
        const val DND_ADB = "adb shell cmd notification allow_dnd com.triamb.mimir_app"
    }
}
