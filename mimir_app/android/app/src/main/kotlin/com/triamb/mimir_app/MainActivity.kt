package com.triamb.mimir_app

import android.app.AppOpsManager
import android.app.SearchManager
import android.Manifest
import android.provider.MediaStore
import android.app.usage.UsageEvents
import android.app.usage.UsageStatsManager
import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Rect
import android.net.Uri
import android.os.Bundle
import android.os.Process
import android.provider.AlarmClock
import android.provider.ContactsContract
import android.provider.Settings
import android.telephony.SmsManager
import android.util.Xml
import android.view.KeyEvent
import android.content.pm.PackageManager.PERMISSION_GRANTED
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.embedding.android.FlutterActivity
import io.flutter.plugin.common.EventChannel
import io.flutter.plugin.common.MethodChannel
import rikka.shizuku.Shizuku
import java.io.BufferedReader
import java.io.InputStreamReader
import java.io.StringReader

class MainActivity : FlutterActivity() {
    private var voiceWakeChannel: EventChannel.EventSink? = null
    private var pendingVoiceWake = false
    private val phoneTools by lazy { PhoneTools(this) }
    private data class UiNode(
        val label: String?,
        val text: String?,
        val contentDescription: String?,
        val resourceId: String?,
        val className: String?,
        val packageName: String?,
        val clickable: Boolean,
        val enabled: Boolean,
        val bounds: Rect,
    )

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        maybeEmitVoiceWake(intent)
        // Relaunched only to run a phone tool (socket_task launchApp('/bg')): stay behind him.
        if (intent?.getStringExtra("route") == "/bg") moveTaskToBack(true)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        maybeEmitVoiceWake(intent)
        if (intent.getStringExtra("route") == "/bg") moveTaskToBack(true)
    }

    override fun configureFlutterEngine(flutterEngine: FlutterEngine) {
        super.configureFlutterEngine(flutterEngine)

        MethodChannel(
            flutterEngine.dartExecutor.binaryMessenger,
            "mimir/notification_access"
        ).setMethodCallHandler { call, result ->
            when (call.method) {
                "isEnabled" -> result.success(isNotificationListenerEnabled())
                "openSettings" -> {
                    startActivity(Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS))
                    result.success(null)
                }
                else -> result.notImplemented()
            }
        }

        EventChannel(
            flutterEngine.dartExecutor.binaryMessenger,
            "mimir/notifications"
        ).setStreamHandler(MimirNotificationListener.streamHandler)

        MethodChannel(
            flutterEngine.dartExecutor.binaryMessenger,
            "mimir/usage_access"
        ).setMethodCallHandler { call, result ->
            when (call.method) {
                "isEnabled" -> result.success(isUsageAccessEnabled())
                "openSettings" -> {
                    startActivity(Intent(Settings.ACTION_USAGE_ACCESS_SETTINGS))
                    result.success(null)
                }
                "foregroundPackage" -> result.success(currentForegroundPackage())
                else -> result.notImplemented()
            }
        }

        MethodChannel(
            flutterEngine.dartExecutor.binaryMessenger,
            "mimir/operator"
        ).setMethodCallHandler { call, result ->
            when (call.method) {
                "run" -> {
                    val args = call.arguments as? Map<*, *> ?: emptyMap<String, Any?>()
                    val tool = args["tool"]?.toString().orEmpty()
                    val toolArgs = args["args"] as? Map<*, *> ?: emptyMap<String, Any?>()
                    if (tool == "screen.screenshot") {
                        MimirAccessibilityService.takeScreenshot { payload ->
                            result.success(payload)
                        }
                    } else if (!phoneTools.runAsync(tool, toolArgs) { r -> runOnUiThread { result.success(r) } }) {
                        result.success(runOperatorTool(tool, toolArgs))
                    }
                }
                else -> result.notImplemented()
            }
        }

        MethodChannel(
            flutterEngine.dartExecutor.binaryMessenger,
            "mimir/wake_word"
        ).setMethodCallHandler { call, result ->
            when (call.method) {
                "start" -> {
                    // Run the listener inside a mic foreground service so it
                    // keeps working when the app is backgrounded/swiped.
                    if (WakeWordManager.isEnabledPref(applicationContext)) {
                        WakeWordService.start(applicationContext)
                    }
                    result.success(null)
                }
                "stop" -> {
                    WakeWordManager.setEnabledPref(applicationContext, false)
                    WakeWordService.stop(applicationContext)
                    result.success(null)
                }
                "pause" -> {
                    WakeWordManager.pause()
                    result.success(null)
                }
                "resume" -> {
                    WakeWordManager.resume(applicationContext)
                    result.success(null)
                }
                else -> result.notImplemented()
            }
        }

        EventChannel(
            flutterEngine.dartExecutor.binaryMessenger,
            "mimir/voice_wake"
        ).setStreamHandler(object : EventChannel.StreamHandler {
            override fun onListen(arguments: Any?, events: EventChannel.EventSink?) {
                voiceWakeChannel = events
                if (pendingVoiceWake) {
                    voiceWakeChannel?.success(mapOf("type" to "voice_wake"))
                    pendingVoiceWake = false
                } else {
                    maybeEmitVoiceWake(intent)
                }
            }

            override fun onCancel(arguments: Any?) {
                voiceWakeChannel = null
            }
        })
    }

    private fun isNotificationListenerEnabled(): Boolean {
        val enabled = Settings.Secure.getString(
            contentResolver,
            "enabled_notification_listeners"
        ) ?: return false
        return enabled.contains(packageName)
    }

    private fun isUsageAccessEnabled(): Boolean {
        val appOps = getSystemService(Context.APP_OPS_SERVICE) as AppOpsManager
        val mode = appOps.checkOpNoThrow(
            AppOpsManager.OPSTR_GET_USAGE_STATS,
            Process.myUid(),
            packageName
        )
        return mode == AppOpsManager.MODE_ALLOWED
    }

    private fun currentForegroundPackage(): String? {
        if (!isUsageAccessEnabled()) return null
        val usage = getSystemService(Context.USAGE_STATS_SERVICE) as UsageStatsManager
        val end = System.currentTimeMillis()
        val events = usage.queryEvents(end - 120000, end)
        val event = UsageEvents.Event()
        var foreground: String? = null

        while (events.hasNextEvent()) {
            events.getNextEvent(event)
            if (event.eventType == UsageEvents.Event.MOVE_TO_FOREGROUND ||
                event.eventType == UsageEvents.Event.ACTIVITY_RESUMED) {
                foreground = event.packageName
            }
        }
        return foreground
    }

    private fun runOperatorTool(tool: String, args: Map<*, *>): Map<String, Any?> {
        if (tool != "phone.status" && tool != "permission.status") {
            MimirAccessibilityService.lastToolAt = System.currentTimeMillis()
        }
        // Show where it taps: coordinate taps and the Shizuku "input tap X Y" route.
        val tap = when (tool) {
            "input.tap" -> args["x"]?.toString()?.toIntOrNull()?.let { x ->
                args["y"]?.toString()?.toIntOrNull()?.let { y -> x to y } }
            "shizuku.shell" -> Regex("^input tap (\\d+) (\\d+)").find(args["command"]?.toString() ?: "")
                ?.let { it.groupValues[1].toInt() to it.groupValues[2].toInt() }
            else -> null
        }
        tap?.let { MimirAccessibilityService.showTap(it.first, it.second) }
        return when (tool) {
            "phone.status" -> mapOf(
                "ok" to true,
                "package" to packageName,
                "foreground_package" to currentForegroundPackage(),
                "usage_access" to isUsageAccessEnabled(),
                "notification_access" to isNotificationListenerEnabled(),
                "operator_accessibility" to MimirAccessibilityService.isRunning(),
                "operator_last_package" to MimirAccessibilityService.lastPackageName(),
                "shizuku_installed" to isPackageInstalled("moe.shizuku.privileged.api"),
                "operator_backend_status" to shizukuStatus(),
                "device_owner" to DeviceOwner.isOwner(this),
            )
            "phone.release_device_owner" -> {
                val apps = (args["apps"] as? List<*>)?.map { it.toString() }?.toSet()
                    ?: setOf("com.examplesocial", "com.examplesocial.lite", "com.google.android.youtube",
                             "com.twitter.android", "com.zhiliaoapp.musically", "com.reddit.frontpage",
                             "in.mohalla.sharechat", "com.linkedin.android")
                mapOf("ok" to DeviceOwner.release(this, apps))
            }
            "permission.status" -> mapOf(
                "ok" to true,
                "usage_access" to isUsageAccessEnabled(),
                "notification_access" to isNotificationListenerEnabled(),
                "operator_accessibility" to MimirAccessibilityService.isRunning(),
                "overlay_settings" to Settings.canDrawOverlays(this),
            )
            "foreground.app" -> mapOf("ok" to true, "package" to currentForegroundPackage())
            "settings.open" -> openSettings(args["kind"]?.toString())
            "app.info" -> openAppInfo(args["package"]?.toString())
            "app.open" -> openApp(args["package"]?.toString())
            "app.force_stop" -> forceStopApp(args["package"]?.toString())
            "screen.read" -> readScreenGeneric()
            "screen.screenshot" -> mapOf("ok" to false, "error" to "screenshot callback unavailable")
            "screen.tap_text" -> tapTextGeneric(args["text"]?.toString().orEmpty())
            "screen.tap_id" -> tapByIdGeneric(args["id"]?.toString().orEmpty())
            "screen.find_id" -> findByIdGeneric(args["id"]?.toString().orEmpty())
            "intent.view" -> openUrl(args["url"]?.toString(), args["package"]?.toString())
            "contacts.lookup" -> contactLookup(args["name"]?.toString())
            "contacts.request_permission" -> requestContactsPermission()
            "media.play" -> playMedia(args["query"]?.toString(), args["package"]?.toString())
            "alarm.set_timer" -> setTimer(args)
            "screen.find_text" -> findVisibleTextGeneric(args["text"]?.toString().orEmpty())
            "screen.assert_text" -> assertVisibleTextGeneric(args["text"]?.toString().orEmpty())
            "screen.clickable_elements" -> getClickableElementsGeneric()
            "input.tap" -> tapCoordinatesGeneric(
                args["x"]?.toString()?.toIntOrNull() ?: -1,
                args["y"]?.toString()?.toIntOrNull() ?: -1,
            )
            "input.long_press" -> longPressGeneric(
                args["x"]?.toString()?.toIntOrNull() ?: -1,
                args["y"]?.toString()?.toIntOrNull() ?: -1,
            )
            "input.swipe" -> swipeGeneric(
                args["x1"]?.toString()?.toIntOrNull() ?: -1,
                args["y1"]?.toString()?.toIntOrNull() ?: -1,
                args["x2"]?.toString()?.toIntOrNull() ?: -1,
                args["y2"]?.toString()?.toIntOrNull() ?: -1,
                args["duration_ms"]?.toString()?.toLongOrNull() ?: 350L,
            )
            "input.scroll" -> scroll(args["direction"]?.toString())
            "input.type_text" -> inputText(args["text"]?.toString().orEmpty())
            "input.clear_text" -> clearText()
            "input.key" -> pressKey(args["key"]?.toString())
            "nav.back" -> performBackGeneric()
            "nav.home" -> performHome()
            "nav.recents" -> performRecentsGeneric()
            "shizuku.status" -> shizukuStatus()
            "shizuku.request_permission" -> requestShizukuPermission()
            // The phone terminal. The gateway allows only a short list of commands (tools.py _shell_refusal).
            "shizuku.shell" ->
                if (!isShizukuAuthorized()) mapOf("ok" to false, "error" to "Shizuku isn't running or authorized")
                else runShizukuShell(args["command"]?.toString() ?: "", maxStdout = 6000)
            "comm.dial" -> dialNumber(args["phone"]?.toString() ?: args["number"]?.toString())
            "comm.sms_draft" -> draftSms(
                args["phone"]?.toString() ?: args["number"]?.toString(),
                args["body"]?.toString() ?: args["message"]?.toString()
            )
            "comm.sms_send" -> sendSms(
                args["phone"]?.toString() ?: args["number"]?.toString(),
                args["body"]?.toString() ?: args["message"]?.toString()
            )
            "comm.message_app_draft" -> draftMessageApp(
                args["package"]?.toString(),
                args["body"]?.toString() ?: args["message"]?.toString(),
                args["phone"]?.toString() ?: args["number"]?.toString()
            )
            "comm.message_app_send" -> draftMessageApp(
                args["package"]?.toString(),
                args["body"]?.toString() ?: args["message"]?.toString(),
                args["phone"]?.toString() ?: args["number"]?.toString()
            )
            "alarm.set" -> setAlarm(args)
            "phone.open" ->
                if (!args["url"]?.toString().isNullOrBlank()) openUrl(args["url"]?.toString(), args["package"]?.toString())
                else openApp(args["package"]?.toString())
            else -> phoneTools.run(tool, args) ?: mapOf("ok" to false, "error" to "unknown operator tool: $tool")
        }
    }

    private fun openSettings(kind: String?): Map<String, Any?> {
        val action = when (kind) {
            "usage" -> Settings.ACTION_USAGE_ACCESS_SETTINGS
            "notification_listener" -> Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS
            "accessibility" -> Settings.ACTION_ACCESSIBILITY_SETTINGS
            "overlay" -> Settings.ACTION_MANAGE_OVERLAY_PERMISSION
            else -> Settings.ACTION_SETTINGS
        }
        val dataUri = if (kind == "overlay") "package:$packageName" else null
        shizukuAmStart(action, dataUri)?.let { return it + mapOf("kind" to kind) }
        val intent = Intent(action).apply {
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            if (kind == "overlay") data = Uri.parse("package:$packageName")
        }
        return startSafely(intent) + fallbackLaunchWarning() + mapOf("kind" to kind)
    }

    private fun openAppInfo(pkg: String?): Map<String, Any?> {
        val target = pkg?.takeIf { it.isNotBlank() } ?: packageName
        shizukuAmStart(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, "package:$target")?.let {
            return it + mapOf("package" to target)
        }
        val intent = Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS).apply {
            data = Uri.parse("package:$target")
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        return startSafely(intent) + fallbackLaunchWarning() + mapOf("package" to target)
    }

    private fun openApp(pkg: String?): Map<String, Any?> {
        val target = pkg?.takeIf { it.isNotBlank() } ?: return mapOf("ok" to false, "error" to "missing package")
        if (isShizukuAuthorized()) {
            return runShizukuShell(
                "component=\"$(cmd package resolve-activity --brief ${shellQuote(target)} | tail -n 1)\"; " +
                    "case \"${'$'}component\" in " +
                    "\"\"|*\"No activity\"*) echo \"no launch activity for ${shellQuote(target)}\" >&2; exit 7;; " +
                    "esac; " +
                    "am start -n \"${'$'}component\""
            ) +
                mapOf("package" to target, "backend" to "shizuku")
        }
        val intent = packageManager.getLaunchIntentForPackage(target)
            ?: return mapOf("ok" to false, "error" to "no launch intent", "package" to target)
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        return startSafely(intent) + fallbackLaunchWarning() + mapOf("package" to target)
    }

    private fun forceStopApp(pkg: String?): Map<String, Any?> {
        val target = pkg?.takeIf { it.isNotBlank() }
            ?: return mapOf("ok" to false, "error" to "missing package")
        if (target == packageName || target == "moe.shizuku.privileged.api") {
            return mapOf("ok" to false, "error" to "refusing to force-stop protected app", "package" to target)
        }
        val status = shizukuStatus()
        if (status["authorized"] != true) {
            return mapOf(
                "ok" to false,
                "error" to "Shizuku is not authorized",
                "backend" to status,
                "package" to target,
            )
        }
        return runShizukuShell("am force-stop ${shellQuote(target)}") + mapOf("package" to target)
    }

    private fun readScreenGeneric(): Map<String, Any?> {
        val accessibility = MimirAccessibilityService.readScreen()
        if (accessibility["ok"] == true) return accessibility + mapOf("backend" to "accessibility")
        val nodesResult = shizukuUiNodes()
        val nodes = nodesResult.first ?: return nodesResult.second
        return mapOf(
            "ok" to true,
            "backend" to "shizuku",
            "package" to nodes.firstOrNull()?.packageName,
            "text" to nodes.mapNotNull { it.label }.filter { it.isNotBlank() }.distinct().take(100),
            "clickable_elements" to nodes
                .filter { it.clickable || it.enabled }
                .map { uiNodeToMap(it) }
                .take(120),
        )
    }

    private fun getClickableElementsGeneric(): Map<String, Any?> {
        val accessibility = MimirAccessibilityService.getClickableElements()
        if (accessibility["ok"] == true) return accessibility + mapOf("backend" to "accessibility")
        val nodesResult = shizukuUiNodes()
        val nodes = nodesResult.first ?: return nodesResult.second
        return mapOf(
            "ok" to true,
            "backend" to "shizuku",
            "package" to nodes.firstOrNull()?.packageName,
            "elements" to nodes
                .filter { it.clickable || it.enabled }
                .map { uiNodeToMap(it) }
                .take(160),
        )
    }

    private fun findVisibleTextGeneric(text: String): Map<String, Any?> {
        val accessibility = MimirAccessibilityService.findVisibleText(text)
        if (accessibility["ok"] == true) return accessibility + mapOf("backend" to "accessibility")
        val needle = text.lowercase().trim()
        if (needle.isBlank()) return mapOf("ok" to false, "error" to "missing text")
        val nodesResult = shizukuUiNodes()
        val nodes = nodesResult.first ?: return nodesResult.second
        val matches = nodes
            .filter { (it.label ?: "").lowercase().contains(needle) }
            .map { uiNodeToMap(it) }
            .take(80)
        return mapOf("ok" to true, "backend" to "shizuku", "found" to matches.isNotEmpty(), "matches" to matches)
    }

    private fun tapTextGeneric(text: String): Map<String, Any?> {
        val accessibility = MimirAccessibilityService.tapText(text)
        if (accessibility["ok"] == true) return accessibility + mapOf("backend" to "accessibility")
        // Click refused (no clickable node): gesture-tap the visible text's centre.
        gestureTapBounds(MimirAccessibilityService.findVisibleText(text))?.let {
            return it + mapOf("matched" to text, "method" to "gesture")
        }
        if (!isShizukuAuthorized()) return accessibility + mapOf("backend" to "accessibility")
        val needle = text.lowercase().trim()
        if (needle.isBlank()) return mapOf("ok" to false, "error" to "missing text")
        val nodesResult = shizukuUiNodes()
        val nodes = nodesResult.first ?: return nodesResult.second
        val match = nodes
            .filter { (it.label ?: "").lowercase().contains(needle) }
            .sortedWith(
                compareByDescending<UiNode> { it.clickable }
                    .thenBy { it.bounds.top }
                    .thenBy { it.bounds.left }
            )
            .firstOrNull()
            ?: return mapOf("ok" to false, "backend" to "shizuku", "found" to false, "error" to "text not visible")
        val tap = tapCoordinatesGeneric(match.bounds.centerX(), match.bounds.centerY())
        return tap + mapOf(
            "matched" to match.label,
            "bounds" to boundsMap(match.bounds),
            "backend" to "shizuku",
        )
    }

    private fun assertVisibleTextGeneric(text: String): Map<String, Any?> {
        val result = findVisibleTextGeneric(text)
        return result + mapOf("asserted" to (result["found"] == true))
    }

    private fun tapCoordinatesGeneric(x: Int, y: Int): Map<String, Any?> {
        val accessibility = MimirAccessibilityService.tapCoordinates(x, y)
        if (accessibility["ok"] == true) return accessibility + mapOf("backend" to "accessibility")
        if (x < 0 || y < 0) return mapOf("ok" to false, "error" to "invalid coordinates")
        if (!isShizukuAuthorized()) return accessibility + mapOf("backend" to "accessibility")
        return runShizukuShell("input tap $x $y") + mapOf("x" to x, "y" to y, "backend" to "shizuku")
    }

    private fun longPressGeneric(x: Int, y: Int): Map<String, Any?> {
        val accessibility = MimirAccessibilityService.longPress(x, y)
        if (accessibility["ok"] == true) return accessibility + mapOf("backend" to "accessibility")
        if (x < 0 || y < 0) return mapOf("ok" to false, "error" to "invalid coordinates")
        return runShizukuShell("input swipe $x $y $x $y 650") + mapOf("x" to x, "y" to y, "backend" to "shizuku")
    }

    private fun swipeGeneric(x1: Int, y1: Int, x2: Int, y2: Int, durationMs: Long): Map<String, Any?> {
        val accessibility = MimirAccessibilityService.swipe(x1, y1, x2, y2, durationMs)
        if (accessibility["ok"] == true) return accessibility + mapOf("backend" to "accessibility")
        if (x1 < 0 || y1 < 0 || x2 < 0 || y2 < 0) {
            return mapOf("ok" to false, "error" to "invalid coordinates")
        }
        val duration = durationMs.coerceIn(50, 3000)
        return runShizukuShell("input swipe $x1 $y1 $x2 $y2 $duration") +
            mapOf("x1" to x1, "y1" to y1, "x2" to x2, "y2" to y2, "duration_ms" to duration, "backend" to "shizuku")
    }

    private fun performBackGeneric(): Map<String, Any?> {
        if (MimirAccessibilityService.performBack()) {
            return mapOf("ok" to true, "method" to "accessibility")
        }
        return runShizukuShell("input keyevent KEYCODE_BACK") + mapOf("method" to "shizuku")
    }

    private fun performRecentsGeneric(): Map<String, Any?> {
        if (MimirAccessibilityService.performRecents()) {
            return mapOf("ok" to true, "method" to "accessibility")
        }
        return runShizukuShell("input keyevent KEYCODE_APP_SWITCH") + mapOf("method" to "shizuku")
    }

    private fun performHome(): Map<String, Any?> {
        if (MimirAccessibilityService.performHome()) {
            return mapOf("ok" to true, "method" to "accessibility")
        }
        if (isShizukuAuthorized()) {
            val shizuku = runShizukuShell("input keyevent KEYCODE_HOME")
            if (shizuku["ok"] == true) return shizuku + mapOf("method" to "shizuku")
        }
        val intent = Intent(Intent.ACTION_MAIN).apply {
            addCategory(Intent.CATEGORY_HOME)
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        return startSafely(intent) + mapOf("method" to "home_intent")
    }

    private fun scroll(direction: String?): Map<String, Any?> {
        val metrics = resources.displayMetrics
        val width = metrics.widthPixels
        val height = metrics.heightPixels
        return when (direction?.lowercase()) {
            "down" -> MimirAccessibilityService.swipe(width / 2, (height * 0.75).toInt(), width / 2, (height * 0.30).toInt(), 450)
            "up" -> MimirAccessibilityService.swipe(width / 2, (height * 0.30).toInt(), width / 2, (height * 0.75).toInt(), 450)
            "left" -> MimirAccessibilityService.swipe((width * 0.80).toInt(), height / 2, (width * 0.20).toInt(), height / 2, 450)
            "right" -> MimirAccessibilityService.swipe((width * 0.20).toInt(), height / 2, (width * 0.80).toInt(), height / 2, 450)
            else -> mapOf("ok" to false, "error" to "direction must be up, down, left, or right")
        }
    }

    private fun inputText(text: String): Map<String, Any?> {
        if (text.isBlank()) return mapOf("ok" to false, "error" to "missing text")
        return runShizukuShell("input text ${shellQuote(text.replace(" ", "%s"))}")
    }

    private fun clearText(): Map<String, Any?> {
        return runShizukuShell("input keyevent KEYCODE_MOVE_END; for i in ${'$'}(seq 1 80); do input keyevent KEYCODE_DEL; done")
    }

    private fun pressKey(key: String?): Map<String, Any?> {
        val code = when (key?.lowercase()) {
            "enter" -> KeyEvent.KEYCODE_ENTER
            "search" -> KeyEvent.KEYCODE_SEARCH
            "backspace", "delete", "del" -> KeyEvent.KEYCODE_DEL
            "tab" -> KeyEvent.KEYCODE_TAB
            "escape", "esc" -> KeyEvent.KEYCODE_ESCAPE
            "space" -> KeyEvent.KEYCODE_SPACE
            else -> key?.toIntOrNull()
        } ?: return mapOf("ok" to false, "error" to "unsupported key")
        return runShizukuShell("input keyevent $code")
    }

    /**
     * Rung 1 of the escalation ladder: fire ACTION_VIEW at a URI and let Android
     * route it. This is the highest-leverage phone primitive we have — one call
     * replaces an entire screen-driving sequence for any app that registers a
     * scheme (whatsapp://, spotify:, geo:, tel:, https://...). It is *addressed*,
     * so there is nothing to recognise on screen and nothing to mistap.
     */
    private fun openUrl(url: String?, pkg: String?): Map<String, Any?> {
        val target = url?.takeIf { it.isNotBlank() }
            ?: return mapOf("ok" to false, "error" to "missing url")
        val uri = try {
            Uri.parse(target)
        } catch (exc: Exception) {
            return mapOf("ok" to false, "error" to "unparseable url: ${exc.message}")
        }
        if (uri.scheme.isNullOrBlank()) {
            return mapOf(
                "ok" to false,
                "error" to "url needs a scheme (whatsapp://, https://, tel:, geo: ...)"
            )
        }
        // Privileged path first: `am start` works even when Mimir is backgrounded,
        // which Android otherwise blocks outright.
        shizukuAmStart(Intent.ACTION_VIEW, target)?.let { shizuku ->
            if (shizuku["ok"] == true) return shizuku + mapOf("url" to target)
            // Privileged attempt failed — fall through and try the direct intent.
        }
        val intent = Intent(Intent.ACTION_VIEW, uri).apply {
            pkg?.takeIf { it.isNotBlank() }?.let { setPackage(it) }
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        val result = startSafely(intent)
        // A package hint that is not installed, or does not itself handle the
        // scheme, throws ActivityNotFoundException. Retry unrestricted rather
        // than reporting a failure the URI alone would have survived.
        if (result["ok"] != true && !pkg.isNullOrBlank()) {
            val retry = startSafely(
                Intent(Intent.ACTION_VIEW, uri).apply { addFlags(Intent.FLAG_ACTIVITY_NEW_TASK) }
            )
            return retry + fallbackLaunchWarning() + mapOf("url" to target, "package_hint_failed" to true)
        }
        return result + fallbackLaunchWarning() + mapOf("url" to target)
    }

    /** Gesture-tap the first match in a find* result that carries bounds (accessibility). */
    private fun gestureTapBounds(found: Map<String, Any?>): Map<String, Any?>? {
        val b = (found["matches"] as? List<*>)?.firstNotNullOfOrNull { (it as? Map<*, *>)?.get("bounds") as? Map<*, *> }
            ?: return null
        val tap = MimirAccessibilityService.tapCoordinates(
            (b["center_x"] as? Int) ?: return null,
            (b["center_y"] as? Int) ?: return null,
        )
        return if (tap["ok"] == true) tap + mapOf("backend" to "accessibility", "bounds" to b) else null
    }

    /** Accessibility only: ACTION_CLICK on the id's node, else a gesture tap on it. No Shizuku. */
    private fun tapByIdGeneric(viewId: String): Map<String, Any?> {
        val result = MimirAccessibilityService.tapById(viewId)
        if (result["ok"] == true) return result + mapOf("backend" to "accessibility", "method" to "click")
        // Click refused: find the node's label and gesture-tap its on-screen centre.
        val node = (MimirAccessibilityService.findById(viewId)["nodes"] as? List<*>)
            ?.firstOrNull { (it as? Map<*, *>)?.get("visible") == true } as? Map<*, *>
        val label = (node?.get("text") ?: node?.get("content_description"))?.toString()
        if (label != null) {
            gestureTapBounds(MimirAccessibilityService.findVisibleText(label))?.let {
                return it + mapOf("found" to true, "id" to viewId, "method" to "gesture")
            }
        }
        return result + mapOf("backend" to "accessibility")
    }

    private fun findByIdGeneric(viewId: String): Map<String, Any?> {
        val result = MimirAccessibilityService.findById(viewId)
        return if (result["ok"] == true) result + mapOf("backend" to "accessibility") else result
    }

    /**
     * Resolve a contact name to a phone number, so callers can address a person
     * by NUMBER instead of hunting for their name in a list on screen. This is
     * what makes messaging deterministic: you cannot open the wrong chat if you
     * never had to recognise a name to find it.
     */
    private fun contactLookup(name: String?): Map<String, Any?> {
        val needle = name?.trim()?.takeIf { it.isNotEmpty() }
            ?: return mapOf("ok" to false, "error" to "missing name")
        if (checkSelfPermission(Manifest.permission.READ_CONTACTS) != PERMISSION_GRANTED) {
            return mapOf(
                "ok" to false,
                "error" to "READ_CONTACTS is not granted — call phone.request_contacts_permission, " +
                    "then ask Triamb to allow it once",
                "needs_permission" to Manifest.permission.READ_CONTACTS,
            )
        }
        val rows = mutableListOf<Map<String, Any?>>()
        try {
            contentResolver.query(
                ContactsContract.CommonDataKinds.Phone.CONTENT_URI,
                arrayOf(
                    ContactsContract.CommonDataKinds.Phone.DISPLAY_NAME,
                    ContactsContract.CommonDataKinds.Phone.NUMBER,
                ),
                "${ContactsContract.CommonDataKinds.Phone.DISPLAY_NAME} LIKE ?",
                arrayOf("%$needle%"),
                null,
            )?.use { cursor ->
                val nameIdx = cursor.getColumnIndex(ContactsContract.CommonDataKinds.Phone.DISPLAY_NAME)
                val numIdx = cursor.getColumnIndex(ContactsContract.CommonDataKinds.Phone.NUMBER)
                if (nameIdx < 0 || numIdx < 0) return mapOf("ok" to false, "error" to "contacts columns missing")
                val seen = mutableSetOf<String>()
                while (cursor.moveToNext() && rows.size < 25) {
                    val display = cursor.getString(nameIdx) ?: continue
                    val raw = cursor.getString(numIdx) ?: continue
                    // Keep digits and a leading +; WhatsApp deep links reject spaces,
                    // dashes and parentheses that contacts commonly carry.
                    val digits = raw.filterIndexed { i, c -> c.isDigit() || (c == '+' && i == 0) }
                    if (digits.isBlank() || !seen.add("$display|$digits")) continue
                    rows.add(mapOf("name" to display, "number" to digits))
                }
            }
        } catch (exc: Exception) {
            return mapOf("ok" to false, "error" to (exc.message ?: "contacts query failed"))
        }
        // Rank the way a person would: exact name, then prefix, then substring.
        val lower = needle.lowercase()
        fun score(row: Map<String, Any?>): Int {
            val n = (row["name"] as? String)?.lowercase() ?: return 0
            return when {
                n == lower -> 3
                n.startsWith(lower) -> 2
                else -> 1
            }
        }
        val ranked = rows.sortedByDescending { score(it) }
        val best = ranked.firstOrNull()
            ?: return mapOf("ok" to false, "found" to false, "error" to "no contact matching '$needle'")
        val topScore = score(best)
        // Refuse to guess between equally-good matches. A wrongly-addressed
        // message is the worst outcome available, so ask instead.
        val rivals = ranked.filter { score(it) == topScore && it["number"] != best["number"] }
        if (rivals.isNotEmpty()) {
            return mapOf(
                "ok" to false,
                "ambiguous" to true,
                "error" to "more than one contact matches '$needle' equally well — ask which one",
                "matches" to ranked.take(10),
            )
        }
        return mapOf(
            "ok" to true,
            "found" to true,
            "name" to best["name"],
            "number" to best["number"],
            "score" to topScore,
            "matches" to ranked.take(10),
        )
    }

    private fun requestContactsPermission(): Map<String, Any?> {
        if (checkSelfPermission(Manifest.permission.READ_CONTACTS) == PERMISSION_GRANTED) {
            return mapOf("ok" to true, "granted" to true)
        }
        return try {
            requestPermissions(arrayOf(Manifest.permission.READ_CONTACTS), REQUEST_CONTACTS)
            mapOf("ok" to true, "granted" to false, "prompted" to true)
        } catch (exc: Exception) {
            mapOf("ok" to false, "error" to (exc.message ?: "could not prompt for contacts"))
        }
    }

    private fun dialNumber(phone: String?): Map<String, Any?> {
        val target = phone?.takeIf { it.isNotBlank() }
            ?: return mapOf("ok" to false, "error" to "missing phone")
        shizukuAmStart(Intent.ACTION_DIAL, "tel:${Uri.encode(target)}")?.let {
            return it + mapOf("phone" to target, "direct_call" to false)
        }
        val intent = Intent(Intent.ACTION_DIAL).apply {
            data = Uri.parse("tel:${Uri.encode(target)}")
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        return startSafely(intent) + fallbackLaunchWarning() + mapOf("phone" to target, "direct_call" to false)
    }

    private fun draftSms(phone: String?, body: String?): Map<String, Any?> {
        val target = phone?.takeIf { it.isNotBlank() }
            ?: return mapOf("ok" to false, "error" to "missing phone")
        if (isShizukuAuthorized()) {
            return runShizukuShell(
                "am start -a android.intent.action.SENDTO -d ${shellQuote("smsto:${Uri.encode(target)}")} " +
                    "--es sms_body ${shellQuote(body.orEmpty())}"
            ) + mapOf("phone" to target, "draft_only" to true, "backend" to "shizuku")
        }
        val intent = Intent(Intent.ACTION_SENDTO).apply {
            data = Uri.parse("smsto:${Uri.encode(target)}")
            putExtra("sms_body", body.orEmpty())
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        return startSafely(intent) + fallbackLaunchWarning() + mapOf("phone" to target, "draft_only" to true)
    }

    private fun sendSms(phone: String?, body: String?): Map<String, Any?> {
        val target = phone?.takeIf { it.isNotBlank() }
            ?: return mapOf("ok" to false, "error" to "missing phone")
        val message = body?.takeIf { it.isNotBlank() }
            ?: return mapOf("ok" to false, "error" to "missing message")
        if (checkSelfPermission(Manifest.permission.SEND_SMS) != PERMISSION_GRANTED) {
            return mapOf("ok" to false, "error" to "SEND_SMS permission is not granted")
        }
        return try {
            SmsManager.getDefault().sendTextMessage(target, null, message, null, null)
            mapOf("ok" to true, "phone" to target, "sent" to true)
        } catch (exc: Exception) {
            mapOf("ok" to false, "error" to (exc.message ?: exc.javaClass.simpleName), "phone" to target)
        }
    }

    private fun draftMessageApp(pkg: String?, body: String?, phone: String? = null): Map<String, Any?> {
        val message = body?.takeIf { it.isNotBlank() }
            ?: return mapOf("ok" to false, "error" to "missing message")
        if (isShizukuAuthorized()) {
            if (pkg == "com.whatsapp" && !phone.isNullOrBlank()) {
                val digits = phone.filter { it.isDigit() }
                val uri = "https://wa.me/$digits?text=${Uri.encode(message)}"
                return runShizukuShell(
                    "am start -a android.intent.action.VIEW -d ${shellQuote(uri)} -p com.whatsapp"
                ) + mapOf("package" to pkg, "phone" to phone, "draft_only" to true, "backend" to "shizuku")
            }
            val packageArg = pkg?.takeIf { it.isNotBlank() }?.let { "-p ${shellQuote(it)} " } ?: ""
            return runShizukuShell(
                "am start -a android.intent.action.SEND -t text/plain " +
                    "--es android.intent.extra.TEXT ${shellQuote(message)} ${packageArg}"
            ) + mapOf("package" to pkg, "draft_only" to true, "backend" to "shizuku")
        }
        val intent = Intent(Intent.ACTION_SEND).apply {
            type = "text/plain"
            putExtra(Intent.EXTRA_TEXT, message)
            pkg?.takeIf { it.isNotBlank() }?.let { setPackage(it) }
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        return startSafely(intent) + fallbackLaunchWarning() + mapOf("package" to pkg, "draft_only" to true)
    }

    /**
     * Start playback from a spoken query — "play Sunflower on Spotify".
     *
     * MEDIA_PLAY_FROM_SEARCH is the reason this exists rather than a
     * spotify:search: deep link: a search link only opens results and still
     * leaves someone to tap the right row, whereas this actually starts
     * playing. One call, no screen.
     */
    private fun playMedia(query: String?, pkg: String?): Map<String, Any?> {
        val wanted = query?.trim()?.takeIf { it.isNotEmpty() }
            ?: return mapOf("ok" to false, "error" to "missing query")
        val intent = Intent(MediaStore.INTENT_ACTION_MEDIA_PLAY_FROM_SEARCH).apply {
            putExtra(SearchManager.QUERY, wanted)
            pkg?.takeIf { it.isNotBlank() }?.let { setPackage(it) }
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        val result = startSafely(intent)
        // Without a package hint Android may have no default handler at all;
        // with one that is not installed it throws. Either way, retry
        // unrestricted before reporting failure.
        if (result["ok"] != true && !pkg.isNullOrBlank()) {
            val retry = startSafely(
                Intent(MediaStore.INTENT_ACTION_MEDIA_PLAY_FROM_SEARCH).apply {
                    putExtra(SearchManager.QUERY, wanted)
                    addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                }
            )
            return retry + mapOf("query" to wanted, "package_hint_failed" to true)
        }
        return result + mapOf("query" to wanted, "package" to pkg)
    }

    /** Countdown timer in one call. EXTRA_SKIP_UI starts it without a confirm screen. */
    private fun setTimer(args: Map<*, *>): Map<String, Any?> {
        val seconds = args["seconds"]?.toString()?.toIntOrNull()
            ?: args["minutes"]?.toString()?.toIntOrNull()?.times(60)
            ?: return mapOf("ok" to false, "error" to "missing seconds (or minutes)")
        if (seconds !in 1..86_400) {
            return mapOf("ok" to false, "error" to "seconds must be 1..86400")
        }
        val label = args["label"]?.toString()?.takeIf { it.isNotBlank() } ?: "Mimir"
        val skipUi = args["skip_ui"]?.toString()?.toBooleanStrictOrNull() ?: true
        if (isShizukuAuthorized()) {
            val shell = runShizukuShell(
                "am start -a android.intent.action.SET_TIMER " +
                    "--ei android.intent.extra.alarm.LENGTH $seconds " +
                    "--es android.intent.extra.alarm.MESSAGE ${shellQuote(label)} " +
                    "--ez android.intent.extra.alarm.SKIP_UI $skipUi"
            )
            if (shell["ok"] == true) {
                return shell + mapOf("backend" to "shizuku", "seconds" to seconds, "label" to label)
            }
        }
        val intent = Intent(AlarmClock.ACTION_SET_TIMER).apply {
            putExtra(AlarmClock.EXTRA_LENGTH, seconds)
            putExtra(AlarmClock.EXTRA_MESSAGE, label)
            putExtra(AlarmClock.EXTRA_SKIP_UI, skipUi)
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        return startSafely(intent) + fallbackLaunchWarning() + mapOf("seconds" to seconds, "label" to label)
    }

    private fun setAlarm(args: Map<*, *>): Map<String, Any?> {
        val hour = args["hour"]?.toString()?.toIntOrNull()
            ?: return mapOf("ok" to false, "error" to "missing hour")
        val minute = args["minute"]?.toString()?.toIntOrNull() ?: 0
        if (hour !in 0..23 || minute !in 0..59) {
            return mapOf("ok" to false, "error" to "hour must be 0..23 and minute must be 0..59")
        }
        val label = args["label"]?.toString() ?: args["message"]?.toString() ?: "Mimir wake up"
        val skipUi = args["skip_ui"]?.toString()?.toBooleanStrictOrNull() ?: true
        val intent = Intent(AlarmClock.ACTION_SET_ALARM).apply {
            putExtra(AlarmClock.EXTRA_HOUR, hour)
            putExtra(AlarmClock.EXTRA_MINUTES, minute)
            putExtra(AlarmClock.EXTRA_MESSAGE, label)
            putExtra(AlarmClock.EXTRA_SKIP_UI, skipUi)
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        if (isShizukuAuthorized()) {
            return runShizukuShell(
                "am start -a android.intent.action.SET_ALARM " +
                    "--ei android.intent.extra.alarm.HOUR $hour " +
                    "--ei android.intent.extra.alarm.MINUTES $minute " +
                    "--es android.intent.extra.alarm.MESSAGE ${shellQuote(label)} " +
                    "--ez android.intent.extra.alarm.SKIP_UI $skipUi"
            ) + mapOf("hour" to hour, "minute" to minute, "label" to label, "backend" to "shizuku")
        }
        return startSafely(intent) + fallbackLaunchWarning() + mapOf("hour" to hour, "minute" to minute, "label" to label)
    }

    private fun shizukuStatus(): Map<String, Any?> {
        val installed = isPackageInstalled("moe.shizuku.privileged.api")
        if (!installed) {
            return mapOf("ok" to true, "installed" to false, "status" to "unavailable")
        }
        return try {
            if (!Shizuku.pingBinder()) {
                mapOf("ok" to true, "installed" to true, "status" to "installed_not_running")
            } else {
                val permission = Shizuku.checkSelfPermission() == PERMISSION_GRANTED
                val uid = try { Shizuku.getUid() } catch (_: Exception) { -1 }
                val status = when {
                    !permission -> "running_not_authorized"
                    uid == 0 -> "authorized_root"
                    uid == 2000 -> "authorized_adb"
                    else -> "authorized_unknown"
                }
                mapOf(
                    "ok" to true,
                    "installed" to true,
                    "running" to true,
                    "authorized" to permission,
                    "uid" to uid,
                    "status" to status,
                )
            }
        } catch (exc: Throwable) {
            mapOf(
                "ok" to true,
                "installed" to installed,
                "status" to "installed_not_running",
                "error" to (exc.message ?: exc.javaClass.simpleName),
            )
        }
    }

    private fun requestShizukuPermission(): Map<String, Any?> {
        return try {
            val status = shizukuStatus()
            if (status["status"] == "authorized_adb" || status["status"] == "authorized_root") {
                return status + mapOf("requested" to false)
            }
            if (status["status"] != "running_not_authorized") {
                return status + mapOf("requested" to false)
            }
            Shizuku.requestPermission(8601)
            status + mapOf("requested" to true)
        } catch (exc: Throwable) {
            mapOf(
                "ok" to false,
                "status" to "error",
                "error" to (exc.message ?: exc.javaClass.simpleName),
            )
        }
    }

    private fun shizukuUiNodes(): Pair<List<UiNode>?, Map<String, Any?>> {
        if (!isShizukuAuthorized()) {
            return Pair(null, mapOf("ok" to false, "error" to "Shizuku is not authorized", "backend" to "shizuku"))
        }
        val dumpPath = "/sdcard/mimir-window.xml"
        val dump = runShizukuShell(
            "rm -f $dumpPath; " +
                "uiautomator dump $dumpPath >/dev/null; " +
                "cat $dumpPath; " +
                "rm -f $dumpPath",
            maxStdout = 300000,
            maxStderr = 4000,
        )
        if (dump["ok"] != true) return Pair(null, dump)
        val xml = dump["stdout"]?.toString().orEmpty()
        if (!xml.contains("<hierarchy")) {
            return Pair(null, mapOf(
                "ok" to false,
                "backend" to "shizuku",
                "error" to "UI dump unavailable",
                "stdout" to xml.take(1000),
                "stderr" to dump["stderr"],
            ))
        }
        return try {
            Pair(parseUiNodes(xml), emptyMap())
        } catch (exc: Exception) {
            Pair(null, mapOf("ok" to false, "backend" to "shizuku", "error" to (exc.message ?: exc.javaClass.simpleName)))
        }
    }

    private fun parseUiNodes(xml: String): List<UiNode> {
        val parser = Xml.newPullParser()
        parser.setInput(StringReader(xml))
        val nodes = mutableListOf<UiNode>()
        var event = parser.eventType
        while (event != org.xmlpull.v1.XmlPullParser.END_DOCUMENT) {
            if (event == org.xmlpull.v1.XmlPullParser.START_TAG && parser.name == "node") {
                val text = parser.getAttributeValue(null, "text")?.takeIf { it.isNotBlank() }
                val desc = parser.getAttributeValue(null, "content-desc")?.takeIf { it.isNotBlank() }
                val resourceId = parser.getAttributeValue(null, "resource-id")?.takeIf { it.isNotBlank() }
                val className = parser.getAttributeValue(null, "class")?.takeIf { it.isNotBlank() }
                val packageName = parser.getAttributeValue(null, "package")?.takeIf { it.isNotBlank() }
                val bounds = parseBounds(parser.getAttributeValue(null, "bounds"))
                if (bounds != null) {
                    val label = text ?: desc ?: resourceId ?: className
                    nodes.add(
                        UiNode(
                            label = label,
                            text = text,
                            contentDescription = desc,
                            resourceId = resourceId,
                            className = className,
                            packageName = packageName,
                            clickable = parser.getAttributeValue(null, "clickable") == "true",
                            enabled = parser.getAttributeValue(null, "enabled") != "false",
                            bounds = bounds,
                        )
                    )
                }
            }
            event = parser.next()
        }
        return nodes
    }

    private fun parseBounds(value: String?): Rect? {
        if (value.isNullOrBlank()) return null
        val match = Regex("""\[(\d+),(\d+)]\[(\d+),(\d+)]""").find(value) ?: return null
        val (left, top, right, bottom) = match.destructured
        return Rect(left.toInt(), top.toInt(), right.toInt(), bottom.toInt())
    }

    private fun uiNodeToMap(node: UiNode): Map<String, Any?> {
        return mapOf(
            "label" to node.label,
            "class" to node.className,
            "text" to node.text,
            "content_description" to node.contentDescription,
            "resource_id" to node.resourceId,
            "package" to node.packageName,
            "clickable" to node.clickable,
            "enabled" to node.enabled,
            "bounds" to boundsMap(node.bounds),
        )
    }

    private fun boundsMap(rect: Rect): Map<String, Int> {
        return mapOf(
            "left" to rect.left,
            "top" to rect.top,
            "right" to rect.right,
            "bottom" to rect.bottom,
            "center_x" to rect.centerX(),
            "center_y" to rect.centerY(),
        )
    }

    private fun runShizukuShell(command: String, maxStdout: Int = 1000, maxStderr: Int = 1000): Map<String, Any?> {
        return try {
            val method = Shizuku::class.java.getDeclaredMethod(
                "newProcess",
                Array<String>::class.java,
                Array<String>::class.java,
                String::class.java,
            )
            method.isAccessible = true
            val process = method.invoke(
                null,
                arrayOf("sh", "-c", command),
                null,
                null,
            ) as java.lang.Process
            val stdout = BufferedReader(InputStreamReader(process.inputStream)).readText().trim()
            val stderr = BufferedReader(InputStreamReader(process.errorStream)).readText().trim()
            val exitCode = process.waitFor()
            mapOf(
                "ok" to (exitCode == 0),
                "exit_code" to exitCode,
                "stdout" to stdout.take(maxStdout),
                "stderr" to stderr.take(maxStderr),
                "backend" to "shizuku",
            )
        } catch (exc: Throwable) {
            mapOf("ok" to false, "error" to (exc.message ?: exc.javaClass.simpleName), "backend" to "shizuku")
        }
    }

    private fun isShizukuAuthorized(): Boolean {
        return shizukuStatus()["authorized"] == true
    }

    private fun shizukuAmStart(action: String, dataUri: String? = null): Map<String, Any?>? {
        if (!isShizukuAuthorized()) return null
        val dataPart = dataUri?.takeIf { it.isNotBlank() }?.let { " -d ${shellQuote(it)}" } ?: ""
        return runShizukuShell("am start -a ${shellQuote(action)}$dataPart") +
            mapOf("backend" to "shizuku", "action" to action)
    }

    private fun fallbackLaunchWarning(): Map<String, Any?> {
        return mapOf(
            "backend" to "activity",
            "warning" to "Shizuku is unavailable; Android may block this launch if Mimir is in the background",
        )
    }

    private fun shellQuote(value: String): String {
        return "'" + value.replace("'", "'\"'\"'") + "'"
    }

    private fun startSafely(intent: Intent): Map<String, Any?> {
        return try {
            startActivity(intent)
            mapOf("ok" to true)
        } catch (exc: ActivityNotFoundException) {
            mapOf("ok" to false, "error" to (exc.message ?: "activity not found"))
        } catch (exc: Exception) {
            mapOf("ok" to false, "error" to (exc.message ?: exc.javaClass.simpleName))
        }
    }

    private fun isPackageInstalled(pkg: String): Boolean {
        return try {
            packageManager.getPackageInfo(pkg, 0)
            true
        } catch (_: PackageManager.NameNotFoundException) {
            false
        }
    }

    private fun maybeEmitVoiceWake(intent: Intent?) {
        val voiceWake = intent?.getBooleanExtra(EXTRA_VOICE_WAKE, false) == true || intent?.action == ACTION_VOICE_WAKE
        if (!voiceWake) return
        if (voiceWakeChannel == null) {
            pendingVoiceWake = true
        } else {
            voiceWakeChannel?.success(mapOf("type" to "voice_wake"))
            pendingVoiceWake = false
        }
    }

    companion object {
        const val ACTION_VOICE_WAKE = "com.triamb.mimir_app.VOICE_WAKE"
        const val EXTRA_VOICE_WAKE = "voice_wake"
        private const val REQUEST_CONTACTS = 9021
    }
}
