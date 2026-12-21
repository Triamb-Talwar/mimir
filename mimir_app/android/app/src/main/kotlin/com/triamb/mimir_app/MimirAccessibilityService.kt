package com.triamb.mimir_app

import android.accessibilityservice.AccessibilityService
import android.content.Context
import android.content.Intent
import android.content.SharedPreferences
import android.graphics.Bitmap
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import java.util.Calendar
import android.util.Base64
import android.util.Log
import android.graphics.Path
import android.graphics.Rect
import android.accessibilityservice.GestureDescription
import android.view.Display
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import java.io.ByteArrayOutputStream
import java.net.HttpURLConnection
import java.net.URL
import org.json.JSONObject

class MimirAccessibilityService : AccessibilityService() {
    private val tickHandler = Handler(Looper.getMainLooper())
    private var lastEnforceAt = 0L
    private var lastBlockReportAt = 0L
    private var lastMirrorAt = 0L
    private var lastTamperReportAt = 0L
    private var lastPollAt = 0L

    // Native quota tick — survives app swipe-away, unlike the Flutter isolate.
    // Counts seconds spent in blocklisted apps and enforces the block itself.
    private val tickRunnable = object : Runnable {
        override fun run() {
            try {
                nativeTick()
            } catch (_: Exception) {}
            tickHandler.postDelayed(this, TICK_MS)
        }
    }

    override fun onServiceConnected() {
        instance = this
        DeviceOwner.harden(this, prefs().getBoolean("flutter.lock_debugging", false))
        tickHandler.removeCallbacks(tickRunnable)
        tickHandler.postDelayed(tickRunnable, TICK_MS)
    }

    private fun prefs(): SharedPreferences =
        getSharedPreferences("FlutterSharedPreferences", Context.MODE_PRIVATE)

    // Flutter may persist an int as Long (int) or Int depending on version;
    // read tolerantly so a type mismatch never crashes the tick.
    private fun longPref(p: SharedPreferences, key: String, def: Long): Long =
        try {
            p.getLong(key, def)
        } catch (_: ClassCastException) {
            try {
                p.getInt(key, def.toInt()).toLong()
            } catch (_: Exception) {
                def
            }
        }

    private fun todayKey(): String {
        val c = Calendar.getInstance()
        return "${c.get(Calendar.YEAR)}-${c.get(Calendar.MONTH) + 1}-${c.get(Calendar.DAY_OF_MONTH)}"
    }

    /**
     * Rules synced from the server, falling back to the compiled defaults only
     * until the first sync has happened.
     *
     * The server owns policy now, so "block LinkedIn too" is a sentence rather
     * than an app release. What has NOT changed is that enforcement reads from
     * local storage: this runs every five seconds and must never wait on a
     * network call, because blocking that fails open when the wifi drops is not
     * blocking. PolicySync writes; this reads; neither knows about the other.
     */
    private fun syncedList(p: SharedPreferences, key: String, fallback: Set<String>): Set<String> {
        // shared_preferences stores a Dart List<String> as a JSON-ish encoded
        // string under a "VGhpcyBpcyB0aGUgcHJlZml4..." marker, and as a StringSet
        // on older versions. Read both shapes rather than assuming one.
        val asSet = try {
            p.getStringSet(key, null)
        } catch (_: ClassCastException) {
            null
        }
        if (asSet != null && asSet.isNotEmpty()) return asSet
        val raw = try {
            p.getString(key, null)
        } catch (_: ClassCastException) {
            null
        } ?: return fallback
        val items = Regex("\"([^\"]+)\"").findAll(raw).map { it.groupValues[1] }.toSet()
        return if (items.isEmpty()) fallback else items
    }

    private fun resolveBlocklist(p: SharedPreferences): Set<String> {
        // Only the server's list: phone-side "disabled" lists were a bypass.
        return syncedList(p, "flutter.policy_blocked_apps", DEFAULT_BLOCKLIST)
    }

    private fun resolveBlockedDomains(p: SharedPreferences): Set<String> {
        return syncedList(p, "flutter.policy_blocked_sites", DEFAULT_BLOCKED_DOMAINS)
    }

    /**
     * Read the site currently open in a browser, by resource id — rung 2 of the
     * ladder, not OCR. The URL bar is a labelled node, so this costs nothing per
     * tick and survives Chrome redesigns and translations. Incognito blocks
     * screenshots but still exposes the URL bar to accessibility, so it is
     * covered too.
     */
    private fun currentBrowserDomain(pkg: String): String? {
        val urlBarId = BROWSER_URL_BARS[pkg] ?: return null
        val root = rootInActiveWindow ?: return null
        val nodes = root.findAccessibilityNodeInfosByViewId(urlBarId)
        val raw = nodes?.firstOrNull { !it.text.isNullOrBlank() }?.text?.toString() ?: return null
        return normaliseDomain(raw)
    }

    private fun normaliseDomain(raw: String): String? {
        var value = raw.trim().lowercase()
        // A typed search query has spaces and is not a destination yet.
        if (value.isEmpty() || value.contains(' ')) return null
        value = value.removePrefix("https://").removePrefix("http://")
        value = value.substringBefore('/').substringBefore('?')
        value = value.removePrefix("www.")
        return value.takeIf { it.contains('.') }
    }

    /** Match the domain itself and any subdomain of it, never a mere substring. */
    private fun isBlockedDomain(domain: String, blocked: Set<String>): Boolean =
        blocked.any { domain == it || domain.endsWith(".$it") }

    /** Why blocked apps are blocked right now, or null if they are not. */
    private fun blockReason(p: SharedPreferences, used: Long, now: Long): String? {
        if (longPref(p, "flutter.temporary_unlock_until", 0L) > now) return null
        val hour = Calendar.getInstance().get(Calendar.HOUR_OF_DAY)
        val lockStart = longPref(p, "flutter.morning_lockdown_start", 6L).toInt()
        val lockEnd = longPref(p, "flutter.morning_lockdown_end", 8L).toInt()
        // Overnight windows (22 -> 6) wrap midnight; start == end means off.
        val lockdown = if (lockStart < lockEnd) hour in lockStart until lockEnd
            else lockStart > lockEnd && (hour >= lockStart || hour < lockEnd)
        val study = p.getString("flutter.active_focus_mode", null) == "study" &&
            longPref(p, "flutter.active_focus_until", 0L) > now
        return when {
            lockdown -> "lockdown"
            study -> "study"
            used >= longPref(p, "flutter.daily_quota_seconds", 1800L) -> "quota"
            else -> null
        }
    }

    /** Should blocked apps be blocked right now? (Before counting this tick.) */
    private fun rulesBlock(p: SharedPreferences, used: Long, now: Long): Boolean =
        blockReason(p, used, now) != null

    private fun nativeTick() {
        // Screen off: nothing to count, block or guard, so do no work at all.
        if (!getSystemService(PowerManager::class.java).isInteractive) return
        val p = prefs()
        val blocklist = resolveBlocklist(p)
        val now0 = System.currentTimeMillis()
        // Device owner: keep Android's suspension in step with the rules, every
        // tick, whatever is on screen. A no-op when not device owner.
        DeviceOwner.setBlocked(this, blocklist, rulesBlock(p, counters().getLong("all", 0L), now0))
        // Extra time Mimir grants only reaches the phone in the reply to a
        // report, and a block reports BEFORE he asks, so the grant waited for
        // the next blocked open: on mobile data it looked like it never came
        // (2026-10-26). So for 10 min after a block, while the screen is on
        // and the rules still block, ask the Pi every 20s.
        val recentlyBlocked = now0 - lastBlockReportAt < 10 * 60_000L
        if ((DeviceOwner.isBlocking() || recentlyBlocked) && now0 - lastPollAt > 20_000 &&
            rulesBlock(p, counters().getLong("all", 0L), now0)
        ) {
            lastPollAt = now0
            reportToMimir("poll", null, counters().getLong("all", 0L), p)
        }
        val pkg = lastPackage ?: return
        if (isGuardedPackage(pkg)) guardSelf()

        // Counters live in their own tiny file, not FlutterSharedPreferences:
        // Android rewrites a whole prefs file on every save, and that one is
        // ~700KB, so counting every 5s cost ~400MB/hour of flash writes
        // (measured 2026-10-24). This file is a few hundred bytes.
        val c = counters()
        val today = todayKey()
        if (c.getString("reset_date", "") != today) {
            c.edit().clear().putString("reset_date", today).apply()
        }

        // What is actually being consumed right now: a blocklisted app, or a
        // blocklisted SITE inside a browser. Blocking com.examplesocial
        // while examplesocial.example.com stays one tap away in Chrome blocks nothing, so
        // the browser is checked too -- but only the site, never the browser.
        // Chrome stays completely usable for everything else.
        var blockedKey: String? = null
        var isWeb = false
        if (blocklist.contains(pkg)) {
            blockedKey = pkg
        } else if (BROWSER_URL_BARS.containsKey(pkg)) {
            val domain = currentBrowserDomain(pkg)
            if (domain != null && isBlockedDomain(domain, resolveBlockedDomains(p))) {
                blockedKey = "web:$domain"
                isWeb = true
            }
        }
        if (blockedKey == null) return

        // Accumulate against the SAME counters as apps ('quota_all_blocklisted',
        // 'quota_<key>'), so thirty minutes means thirty minutes of ExampleSocial
        // however it was reached. Otherwise the web is just a way to start the
        // budget over.
        val step = TICK_MS / 1000
        val used = c.getLong("all", 0L) + step
        val perApp = c.getLong("app:$blockedKey", 0L) + step
        c.edit().putLong("all", used).putLong("app:$blockedKey", perApp).apply()
        mirrorForDisplay(c, p, today)

        // One check-in a day when blocklisted time crosses the threshold. Not a
        // block: it asks Mimir to start a conversation, and the quota below
        // stays the backstop for when that conversation never happens.
        val checkin = longPref(p, "flutter.checkin_seconds", 3600L)
        if (used >= checkin && !c.getBoolean("checkin_sent", false)) {
            c.edit().putBoolean("checkin_sent", true).apply()
            reportToMimir("checkin", null, used, p)
        }

        // Flutter's setInt stores as Long on Android — always read as Long.
        val quota = longPref(p, "flutter.daily_quota_seconds", 1800L)
        val now = System.currentTimeMillis()
        val unlockUntil = longPref(p, "flutter.temporary_unlock_until", 0L)
        // A "study" focus session (phone.start_focus_session) blocks the list
        // outright until it ends; it is one of the reasons here.
        val reason = blockReason(p, used, now)
        val blocked = reason != null
        // Only while a blocked app or site is in front, so it costs nothing
        // otherwise. `adb logcat -s MimirTick` shows exactly why it did or
        // didn't block -- the watcher used to be a black box.
        Log.i("MimirTick", "$blockedKey used=${used}s quota=${quota}s unlockUntil=$unlockUntil " +
            "reason=$reason blocked=$blocked")
        if (blocked && now - lastEnforceAt > 3000) {
            lastEnforceAt = now
            // Block first, ask second: enforcement never waits on the network.
            // If Mimir granted an exception, the reply unlocks the next open.
            // 10s, not a minute: this report is also how a fresh exception
            // reaches the phone, so it must not lag behind Mimir's reply.
            if (now - lastBlockReportAt > 10_000) {
                lastBlockReportAt = now
                reportToMimir("blocked", blockedKey, used, p, reason)
            }
            if (isWeb) {
                // Back out of the page, don't kill the browser. The whole point
                // is to block the SITE, not Chrome -- everything else the user
                // had open stays where it was. If they navigate back to it, the
                // next tick pushes them off again.
                performGlobalAction(GLOBAL_ACTION_BACK)
            } else {
                performGlobalAction(GLOBAL_ACTION_HOME)
                try {
                    val intent = Intent(this, MainActivity::class.java).apply {
                        addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
                        putExtra("mimir_block_reason", if (reason == "lockdown") "morning" else reason)
                    }
                    startActivity(intent)
                } catch (_: Exception) {}
            }
        } else if (now - lastPollAt > 2 * 60_000L) {
            // Still inside a blocked app and allowed: a LOWERED limit only
            // reaches the phone in a reply, so ask every 2 min.
            lastPollAt = now
            reportToMimir("poll", blockedKey, used, p)
        }
    }


    private fun counters(): SharedPreferences =
        getSharedPreferences("mimir_counters", Context.MODE_PRIVATE)

    /**
     * The app's screens read usage from FlutterSharedPreferences. Copy it there
     * at most once a minute: one big-file write a minute instead of twelve.
     */
    private fun mirrorForDisplay(c: SharedPreferences, p: SharedPreferences, today: String) {
        val now = System.currentTimeMillis()
        if (now - lastMirrorAt < 60_000) return
        lastMirrorAt = now
        val edit = p.edit()
        if (p.getString("flutter.quota_reset_date", "") != today) {
            for (key in p.all.keys) if (key.startsWith("flutter.quota_")) edit.remove(key)
        }
        edit.putString("flutter.quota_reset_date", today)
            .putLong("flutter.quota_all_blocklisted", c.getLong("all", 0L))
        for ((key, value) in c.all) {
            if (key.startsWith("app:") && value is Long) edit.putLong("flutter.quota_${key.removePrefix("app:")}", value)
        }
        edit.apply()
    }

    /**
     * Tell the Pi something happened, and apply what it answers. Moments only,
     * never a timer: the tick above already enforces on its own, offline.
     * Runs off the main thread with short timeouts; any failure is silent and
     * leaves enforcement exactly as it was (fails closed).
     */
    private fun reportToMimir(kind: String, target: String?, used: Long, p: SharedPreferences, reason: String? = null) {
        val urls = (p.getString("flutter.mimir_base_urls", "") ?: "").split(',').filter { it.isNotBlank() }
        val token = p.getString("flutter.mimir_token", "") ?: ""
        if (urls.isEmpty() || token.isEmpty()) return
        val apps = JSONObject()
        for ((key, value) in counters().all) {
            if (key.startsWith("app:") && value is Long) apps.put(key.removePrefix("app:"), value)
        }
        val body = JSONObject()
            .put("kind", kind)
            .put("target", target ?: JSONObject.NULL)
            .put("reason", reason ?: JSONObject.NULL)
            .put("usage", JSONObject().put("total_seconds", used).put("apps", apps))
            .toString()
        Thread {
            for (base in urls) {
                try {
                    val conn = URL("$base/phone/event").openConnection() as HttpURLConnection
                    conn.connectTimeout = 3000
                    conn.readTimeout = 5000
                    conn.requestMethod = "POST"
                    conn.doOutput = true
                    conn.setRequestProperty("Content-Type", "application/json")
                    conn.setRequestProperty("X-Mimir-Token", token)
                    conn.outputStream.use { it.write(body.toByteArray()) }
                    if (conn.responseCode != 200) continue
                    val reply = JSONObject(conn.inputStream.bufferedReader().readText())
                    val edit = p.edit()
                    val until = reply.optLong("exception_until", 0L) * 1000
                    if (until > System.currentTimeMillis()) edit.putLong("flutter.temporary_unlock_until", until)
                    if (reply.has("daily_quota_seconds")) edit.putLong("flutter.daily_quota_seconds", reply.getLong("daily_quota_seconds"))
                    if (reply.has("checkin_seconds")) edit.putLong("flutter.checkin_seconds", reply.getLong("checkin_seconds"))
                    // shared_preferences_android stores a JSON List<String> as this
                    // prefix + "!" + the array. Without the "!" it tries to decode an
                    // old binary format, throws, and the app hangs on a black screen
                    // before its first frame (2026-10-27). syncedList reads both.
                    for ((field, key) in listOf("blocked_apps" to "policy_blocked_apps", "blocked_sites" to "policy_blocked_sites")) {
                        reply.optJSONArray(field)?.let {
                            edit.putString("flutter.$key", "$LIST_PREFIX!$it")
                        }
                    }
                    if (reply.has("lockdown_start_hour")) edit.putLong("flutter.morning_lockdown_start", reply.getLong("lockdown_start_hour"))
                    if (reply.has("lockdown_end_hour")) edit.putLong("flutter.morning_lockdown_end", reply.getLong("lockdown_end_hour"))
                    if (reply.has("policy_version")) edit.putLong("flutter.policy_version", reply.getLong("policy_version"))
                    if (reply.has("lock_debugging")) {
                        val lock = reply.getBoolean("lock_debugging")
                        edit.putBoolean("flutter.lock_debugging", lock)
                        DeviceOwner.harden(this, lock)
                    }
                    edit.apply()
                    return@Thread
                } catch (_: Exception) {
                    // next address; an unreachable Pi is ordinary
                }
            }
        }.start()
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        val pkg = event?.packageName?.toString() ?: return
        if (pkg.isBlank()) return
        // In memory only. This used to be written to SharedPreferences on every
        // app switch (a whole-file rewrite) for the old Flutter watcher, which
        // no longer exists.
        lastPackage = pkg
        // He tapped something while Mimir was mid-job (its last action 3-25 s ago, so
        // not the echo of Mimir's own tap): he's taking over, so Mimir must stop and ask.
        if (event.eventType == AccessibilityEvent.TYPE_VIEW_CLICKED &&
            pkg != packageName && pkg != "com.android.systemui"
        ) {
            val now = System.currentTimeMillis()
            if (now - lastToolAt in 3000L..25000L && now - lastTakeoverAt > 15000L) {
                lastTakeoverAt = now
                reportToMimir("takeover", pkg, counters().getLong("all", 0L), prefs())
            }
        }
        // Force stop is two taps away, so the guard can't wait for the 5s tick.
        // Settings pages fill in after the window event, hence the re-checks.
        if (isGuardedPackage(pkg)) {
            for (delay in longArrayOf(0L, 400L, 1200L)) tickHandler.postDelayed({ guardSelf() }, delay)
        }
    }

    private fun isGuardedPackage(pkg: String): Boolean =
        pkg == "com.android.settings" || pkg.contains("packageinstaller")

    /**
     * Turning the watcher off is the cheapest bypass there is: Force stop,
     * the accessibility toggle, or uninstall, three or four taps each. So the
     * watcher guards its own off switches and sends him home from them. The
     * way to turn it off is to ask Mimir, whose exception unlocks this too.
     * Only reads the screen while Settings or the package installer is open.
     */
    private fun guardSelf() {
        val pkg = lastPackage ?: return
        if (!isGuardedPackage(pkg)) return
        val now = System.currentTimeMillis()
        val p = prefs()
        // Opt-in (his call, 2026-12-21): it also blocked the app's own Enable
        // buttons, so setup was impossible. Guarded only in protection mode
        // (lock_debugging, which he turns on via Mimir with his tap).
        if (!p.getBoolean("flutter.lock_debugging", false)) return
        // When on, always guarded. It used to stand down during any unlock, and an
        // "important notification" grants one automatically: a free pass.
        val root = rootInActiveWindow ?: return
        val texts = mutableListOf<String>()
        collectText(root, texts)
        val screen = texts.joinToString(" ")
        val mimirPage = screen.contains(getString(R.string.accessibility_service_description)) ||
            screen.contains(getString(R.string.operator_accessibility_service_description)) ||
            (screen.contains("Mimir") && (pkg.contains("packageinstaller") ||
                screen.contains("Force stop") || screen.contains("Uninstall") ||
                screen.contains("Deactivate")))
        if (!mimirPage) return
        performGlobalAction(GLOBAL_ACTION_HOME)
        if (now - lastTamperReportAt > 60_000) {
            lastTamperReportAt = now
            reportToMimir("tamper", pkg, counters().getLong("all", 0L), p)
        }
    }

    private fun drawTap(x: Int, y: Int) {
        val wm = getSystemService(Context.WINDOW_SERVICE) as android.view.WindowManager
        val d = resources.displayMetrics.density
        val size = (56 * d).toInt()
        val ring = android.view.View(this).apply {
            background = android.graphics.drawable.GradientDrawable().apply {
                shape = android.graphics.drawable.GradientDrawable.OVAL
                setColor(0x338AB4FF) // the app's "working" blue, faint fill
                setStroke((3 * d).toInt(), 0xFF8AB4FF.toInt())
            }
        }
        val lp = android.view.WindowManager.LayoutParams(
            size, size,
            android.view.WindowManager.LayoutParams.TYPE_ACCESSIBILITY_OVERLAY,
            android.view.WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
                android.view.WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE or
                android.view.WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN or
                android.view.WindowManager.LayoutParams.FLAG_LAYOUT_NO_LIMITS,
            android.graphics.PixelFormat.TRANSLUCENT,
        ).apply {
            gravity = android.view.Gravity.TOP or android.view.Gravity.START
            this.x = x - size / 2
            this.y = y - size / 2
        }
        try { wm.addView(ring, lp) } catch (_: Exception) { return }
        ring.scaleX = 0.6f
        ring.scaleY = 0.6f
        ring.animate().scaleX(1.3f).scaleY(1.3f).alpha(0f).setDuration(650)
            .setInterpolator(android.view.animation.DecelerateInterpolator(2f))
            .withEndAction { try { wm.removeView(ring) } catch (_: Exception) {} }
            .start()
    }

    override fun onUnbind(intent: Intent?): Boolean {
        // Fail closed: switching the watcher off suspends every blocked app
        // (device owner only), rather than freeing them.
        DeviceOwner.setBlocked(this, resolveBlocklist(prefs()), true)
        // Accessibility switched off anyway (safe mode, ADB, or a path the
        // guard missed). Say so on the way down so Mimir can ask about it.
        reportToMimir("watcher_off", null, counters().getLong("all", 0L), prefs())
        return super.onUnbind(intent)
    }

    override fun onInterrupt() {}

    override fun onDestroy() {
        tickHandler.removeCallbacks(tickRunnable)
        if (instance === this) instance = null
        super.onDestroy()
    }

    companion object {
        private const val TICK_MS = 5000L
        private const val LIST_PREFIX = "VGhpcyBpcyB0aGUgcHJlZml4IGZvciBhIGxpc3Qu"
        private val DEFAULT_BLOCKLIST = setOf(
            "com.examplesocial",
            "com.google.android.youtube",
            "com.twitter.android",
            "com.zhiliaoapp.musically",
            "com.reddit.frontpage",
            "in.mohalla.sharechat",
        )

        // The same places, reached through a browser. Mirrors DEFAULT_BLOCKLIST
        // so uninstalling an app or blocking it cannot simply be routed around
        // by opening the website instead.
        private val DEFAULT_BLOCKED_DOMAINS = setOf(
            "examplesocial.example.com",
            "youtube.com",
            "youtu.be",
            "twitter.com",
            "x.com",
            "tiktok.com",
            "reddit.com",
            "sharechat.com",
        )

        // Browser package -> the resource id of its URL bar. Only these apps are
        // inspected, and only their address bar is read; nothing else about a
        // browsing session is touched.
        private val BROWSER_URL_BARS = mapOf(
            "com.android.chrome" to "com.android.chrome:id/url_bar",
            "com.chrome.beta" to "com.chrome.beta:id/url_bar",
            "com.brave.browser" to "com.brave.browser:id/url_bar",
            "com.microsoft.emmx" to "com.microsoft.emmx:id/url_bar",
            "com.sec.android.app.sbrowser" to
                "com.sec.android.app.sbrowser:id/location_bar_edit_text",
            "org.mozilla.firefox" to
                "org.mozilla.firefox:id/mozac_browser_toolbar_url_view",
        )
        private var instance: MimirAccessibilityService? = null
        // When Mimir last acted on the phone (MainActivity stamps it), to tell
        // his taps from Mimir's own.
        @Volatile @JvmStatic var lastToolAt = 0L
        private var lastTakeoverAt = 0L
        private var lastPackage: String? = null

        fun isRunning(): Boolean = instance != null

        fun lastPackageName(): String? = lastPackage

        fun performBack(): Boolean =
            instance?.performGlobalAction(GLOBAL_ACTION_BACK) ?: false

        fun performHome(): Boolean =
            instance?.performGlobalAction(GLOBAL_ACTION_HOME) ?: false

        fun performRecents(): Boolean =
            instance?.performGlobalAction(GLOBAL_ACTION_RECENTS) ?: false

        fun readScreen(): Map<String, Any?> {
            val service = instance ?: return mapOf(
                "ok" to false,
                "error" to "operator accessibility is not enabled"
            )
            val root = service.rootInActiveWindow ?: return mapOf(
                "ok" to false,
                "error" to "no active window"
            )
            val items = mutableListOf<String>()
            collectText(root, items)
            return mapOf(
                "ok" to true,
                "package" to root.packageName?.toString(),
                "text" to items.distinct().take(80),
                "clickable_elements" to clickableElements(root).take(80),
            )
        }

        fun getClickableElements(): Map<String, Any?> {
            val service = instance ?: return mapOf(
                "ok" to false,
                "error" to "operator accessibility is not enabled"
            )
            val root = service.rootInActiveWindow ?: return mapOf(
                "ok" to false,
                "error" to "no active window"
            )
            return mapOf(
                "ok" to true,
                "package" to root.packageName?.toString(),
                "elements" to clickableElements(root).take(120),
            )
        }

        fun findVisibleText(needle: String): Map<String, Any?> {
            val service = instance ?: return mapOf(
                "ok" to false,
                "error" to "operator accessibility is not enabled"
            )
            val root = service.rootInActiveWindow ?: return mapOf(
                "ok" to false,
                "error" to "no active window"
            )
            val matches = mutableListOf<Map<String, Any?>>()
            collectMatchingText(root, needle.lowercase(), matches)
            return mapOf("ok" to true, "found" to matches.isNotEmpty(), "matches" to matches.take(40))
        }

        fun tapText(needle: String): Map<String, Any?> {
            val service = instance ?: return mapOf(
                "ok" to false,
                "error" to "operator accessibility is not enabled"
            )
            val root = service.rootInActiveWindow ?: return mapOf(
                "ok" to false,
                "error" to "no active window"
            )
            val node = findClickableText(root, needle.lowercase())
            val clicked = node?.performAction(AccessibilityNodeInfo.ACTION_CLICK) ?: false
            return mapOf("ok" to clicked, "matched" to (node?.text?.toString() ?: node?.contentDescription?.toString()))
        }

        /**
         * Rung 2 of the escalation ladder: tap a node by its resource id
         * (e.g. "com.whatsapp:id/send"). Stable across app updates, themes and
         * locales in a way that matching displayed text is not — a resource id
         * does not get translated and does not move when a layout reflows.
         * Requires flagReportViewIds, which operator_accessibilityservice.xml sets.
         */
        fun tapById(viewId: String): Map<String, Any?> {
            val service = instance ?: return mapOf(
                "ok" to false,
                "error" to "operator accessibility is not enabled"
            )
            if (viewId.isBlank()) return mapOf("ok" to false, "error" to "missing id")
            val root = service.rootInActiveWindow ?: return mapOf(
                "ok" to false,
                "error" to "no active window"
            )
            val nodes = root.findAccessibilityNodeInfosByViewId(viewId)
            if (nodes.isNullOrEmpty()) {
                return mapOf("ok" to false, "found" to false, "id" to viewId, "error" to "no node with id $viewId")
            }
            // Prefer a node the user can actually see, then walk up to the nearest
            // clickable ancestor — the node carrying the id is often an icon inside
            // the real touch target rather than the target itself.
            val target = nodes.firstOrNull { it.isVisibleToUser } ?: nodes.first()
            var candidate: AccessibilityNodeInfo? = target
            while (candidate != null && !candidate.isClickable) {
                candidate = candidate.parent
            }
            val clicked = candidate?.performAction(AccessibilityNodeInfo.ACTION_CLICK) ?: false
            return mapOf(
                "ok" to clicked,
                "found" to true,
                "id" to viewId,
                "match_count" to nodes.size,
                "used_ancestor" to (candidate != null && candidate !== target),
                "error" to if (clicked) null else "found $viewId but no clickable ancestor accepted the click",
            )
        }

        /** Read-only counterpart to [tapById] — verify a node exists without touching it. */
        fun findById(viewId: String): Map<String, Any?> {
            val service = instance ?: return mapOf(
                "ok" to false,
                "error" to "operator accessibility is not enabled"
            )
            if (viewId.isBlank()) return mapOf("ok" to false, "error" to "missing id")
            val root = service.rootInActiveWindow ?: return mapOf(
                "ok" to false,
                "error" to "no active window"
            )
            val nodes = root.findAccessibilityNodeInfosByViewId(viewId).orEmpty()
            return mapOf(
                "ok" to true,
                "found" to nodes.isNotEmpty(),
                "id" to viewId,
                "match_count" to nodes.size,
                "nodes" to nodes.take(10).map {
                    mapOf(
                        "text" to it.text?.toString(),
                        "content_description" to it.contentDescription?.toString(),
                        "visible" to it.isVisibleToUser,
                        "clickable" to it.isClickable,
                    )
                },
            )
        }

        /** A ring where Mimir just tapped, so he (and the demo camera) can see it act. */
        fun showTap(x: Int, y: Int) {
            val svc = instance ?: return
            Handler(Looper.getMainLooper()).post { svc.drawTap(x, y) }
        }

        fun tapCoordinates(x: Int, y: Int): Map<String, Any?> =
            gesture("tap", x, y, x, y, 1)

        fun longPress(x: Int, y: Int): Map<String, Any?> =
            gesture("long_press", x, y, x, y, 650)

        fun swipe(x1: Int, y1: Int, x2: Int, y2: Int, durationMs: Long): Map<String, Any?> =
            gesture("swipe", x1, y1, x2, y2, durationMs.coerceIn(50, 3000))

        private fun gesture(kind: String, x1: Int, y1: Int, x2: Int, y2: Int, durationMs: Long): Map<String, Any?> {
            val service = instance ?: return mapOf(
                "ok" to false,
                "error" to "operator accessibility is not enabled"
            )
            if (Build.VERSION.SDK_INT < Build.VERSION_CODES.N) {
                return mapOf("ok" to false, "error" to "gestures require Android 7+")
            }
            val path = Path().apply {
                moveTo(x1.toFloat(), y1.toFloat())
                if (x1 != x2 || y1 != y2) lineTo(x2.toFloat(), y2.toFloat())
            }
            val stroke = GestureDescription.StrokeDescription(path, 0, durationMs)
            val dispatched = service.dispatchGesture(
                GestureDescription.Builder().addStroke(stroke).build(),
                null,
                null
            )
            return mapOf("ok" to dispatched, "gesture" to kind)
        }

        /** JPEG (q60) of the screen scaled to maxWidth, base64; null on any failure. */
        fun captureScreen(maxWidth: Int, cb: (String?) -> Unit) {
            val service = instance
            if (service == null || Build.VERSION.SDK_INT < Build.VERSION_CODES.R) { cb(null); return }
            service.takeScreenshot(Display.DEFAULT_DISPLAY, service.mainExecutor,
                object : TakeScreenshotCallback {
                    override fun onSuccess(result: ScreenshotResult) {
                        val out = try {
                            val hw = Bitmap.wrapHardwareBuffer(result.hardwareBuffer, result.colorSpace)
                            val soft = hw?.copy(Bitmap.Config.ARGB_8888, false)
                            if (soft == null) null else {
                                val w = minOf(maxWidth, soft.width)
                                val scaled = Bitmap.createScaledBitmap(soft, w, soft.height * w / soft.width, true)
                                val bos = ByteArrayOutputStream()
                                scaled.compress(Bitmap.CompressFormat.JPEG, 60, bos)
                                Base64.encodeToString(bos.toByteArray(), Base64.NO_WRAP)
                            }
                        } catch (_: Exception) { null } finally { result.hardwareBuffer.close() }
                        cb(out)
                    }

                    override fun onFailure(errorCode: Int) = cb(null)
                })
        }

        fun takeScreenshot(callback: (Map<String, Any?>) -> Unit) {
            val service = instance
            if (service == null) {
                callback(mapOf("ok" to false, "error" to "operator accessibility is not enabled"))
                return
            }
            if (Build.VERSION.SDK_INT < Build.VERSION_CODES.R) {
                callback(mapOf("ok" to false, "error" to "accessibility screenshot requires Android 11+"))
                return
            }
            service.takeScreenshot(
                Display.DEFAULT_DISPLAY,
                service.mainExecutor,
                object : TakeScreenshotCallback {
                    override fun onSuccess(result: ScreenshotResult) {
                        try {
                            val bitmap = Bitmap.wrapHardwareBuffer(
                                result.hardwareBuffer,
                                result.colorSpace
                            )
                            if (bitmap == null) {
                                callback(mapOf("ok" to false, "error" to "screenshot bitmap unavailable"))
                                return
                            }
                            val out = ByteArrayOutputStream()
                            val readable = bitmap.copy(Bitmap.Config.ARGB_8888, false)
                            readable.compress(Bitmap.CompressFormat.PNG, 80, out)
                            val encoded = Base64.encodeToString(out.toByteArray(), Base64.NO_WRAP)
                            callback(
                                mapOf(
                                    "ok" to true,
                                    "mime" to "image/png",
                                    "base64" to encoded,
                                    "width" to bitmap.width,
                                    "height" to bitmap.height,
                                )
                            )
                        } catch (exc: Exception) {
                            callback(mapOf("ok" to false, "error" to (exc.message ?: exc.javaClass.simpleName)))
                        } finally {
                            result.hardwareBuffer.close()
                        }
                    }

                    override fun onFailure(errorCode: Int) {
                        callback(mapOf("ok" to false, "error" to "screenshot failed", "code" to errorCode))
                    }
                }
            )
        }

        private fun collectText(node: AccessibilityNodeInfo, out: MutableList<String>) {
            node.text?.toString()?.takeIf { it.isNotBlank() }?.let(out::add)
            node.contentDescription?.toString()?.takeIf { it.isNotBlank() }?.let(out::add)
            for (i in 0 until node.childCount) {
                node.getChild(i)?.let { child ->
                    collectText(child, out)
                    child.recycle()
                }
            }
        }

        private fun clickableElements(node: AccessibilityNodeInfo): List<Map<String, Any?>> {
            val out = mutableListOf<Map<String, Any?>>()
            collectClickableElements(node, out)
            return out
        }

        private fun collectClickableElements(node: AccessibilityNodeInfo, out: MutableList<Map<String, Any?>>) {
            if (node.isClickable || node.isLongClickable || node.isEditable || node.isFocusable) {
                val rect = Rect()
                node.getBoundsInScreen(rect)
                val label = node.text?.toString()?.takeIf { it.isNotBlank() }
                    ?: node.contentDescription?.toString()?.takeIf { it.isNotBlank() }
                    ?: node.viewIdResourceName
                    ?: node.className?.toString()
                out.add(
                    mapOf(
                        "label" to label,
                        "class" to node.className?.toString(),
                        "text" to node.text?.toString(),
                        "content_description" to node.contentDescription?.toString(),
                        "clickable" to node.isClickable,
                        "editable" to node.isEditable,
                        "bounds" to mapOf(
                            "left" to rect.left,
                            "top" to rect.top,
                            "right" to rect.right,
                            "bottom" to rect.bottom,
                            "center_x" to rect.centerX(),
                            "center_y" to rect.centerY(),
                        ),
                    )
                )
            }
            for (i in 0 until node.childCount) {
                val child = node.getChild(i) ?: continue
                collectClickableElements(child, out)
                child.recycle()
            }
        }

        private fun collectMatchingText(node: AccessibilityNodeInfo, needle: String, out: MutableList<Map<String, Any?>>) {
            val text = node.text?.toString()
            val desc = node.contentDescription?.toString()
            val haystack = listOfNotNull(text, desc).joinToString(" ").lowercase()
            if (needle.isNotBlank() && haystack.contains(needle)) {
                val rect = Rect()
                node.getBoundsInScreen(rect)
                out.add(
                    mapOf(
                        "text" to text,
                        "content_description" to desc,
                        "class" to node.className?.toString(),
                        "bounds" to mapOf(
                            "left" to rect.left,
                            "top" to rect.top,
                            "right" to rect.right,
                            "bottom" to rect.bottom,
                            "center_x" to rect.centerX(),
                            "center_y" to rect.centerY(),
                        ),
                    )
                )
            }
            for (i in 0 until node.childCount) {
                val child = node.getChild(i) ?: continue
                collectMatchingText(child, needle, out)
                child.recycle()
            }
        }

        private fun findClickableText(node: AccessibilityNodeInfo, needle: String): AccessibilityNodeInfo? {
            val text = node.text?.toString()?.lowercase()
            val desc = node.contentDescription?.toString()?.lowercase()
            val matches = (text?.contains(needle) == true) || (desc?.contains(needle) == true)
            if (matches) {
                var candidate: AccessibilityNodeInfo? = node
                while (candidate != null) {
                    if (candidate.isClickable) return candidate
                    candidate = candidate.parent
                }
            }
            for (i in 0 until node.childCount) {
                val child = node.getChild(i) ?: continue
                val found = findClickableText(child, needle)
                if (found != null) return found
                child.recycle()
            }
            return null
        }
    }
}
