package com.triamb.mimir_app

import android.app.admin.DeviceAdminReceiver
import android.app.admin.DevicePolicyManager
import android.content.ComponentName
import android.content.Context
import android.os.UserManager
import android.util.Log

/** Needed for device owner; all the work happens in [DeviceOwner]. */
class MimirAdminReceiver : DeviceAdminReceiver()

/**
 * Device-owner powers, used only when Mimir IS the device owner (set once with
 * `adb shell dpm set-device-owner com.triamb.mimir_app/.MimirAdminReceiver`).
 * Otherwise every call is a no-op and the accessibility watcher works as
 * before.
 *
 * Why: an accessibility-only blocker can always be switched off (Samsung's
 * "Active apps" Stop button, Force stop, the accessibility toggle, safe mode,
 * ADB). As device owner, Android itself removes Mimir's Stop button, refuses to
 * uninstall it, and enforces suspended apps even if Mimir isn't running.
 */
object DeviceOwner {
    private var suspended: Set<String>? = null

    private fun dpm(ctx: Context) = ctx.getSystemService(DevicePolicyManager::class.java)
    private fun admin(ctx: Context) = ComponentName(ctx, MimirAdminReceiver::class.java)

    fun isOwner(ctx: Context): Boolean =
        try { dpm(ctx).isDeviceOwnerApp(ctx.packageName) } catch (_: Exception) { false }

    /** Uninstall blocked, no safe mode; ADB locked when the Pi says so. */
    fun harden(ctx: Context, lockDebugging: Boolean) {
        if (!isOwner(ctx)) return
        try {
            val d = dpm(ctx)
            val a = admin(ctx)
            d.setUninstallBlocked(a, ctx.packageName, true)
            d.addUserRestriction(a, UserManager.DISALLOW_SAFE_BOOT)
            if (lockDebugging) d.addUserRestriction(a, UserManager.DISALLOW_DEBUGGING_FEATURES)
            else d.clearUserRestriction(a, UserManager.DISALLOW_DEBUGGING_FEATURES)
        } catch (e: Exception) {
            Log.w("MimirOwner", "harden failed: $e")
        }
    }

    /**
     * Suspend (Android shows "App paused") or release the blocked apps. Calls
     * the system only when something changed. The suspension is the SYSTEM's
     * state, so it holds even if Mimir is killed: the blocker fails closed.
     */
    fun setBlocked(ctx: Context, apps: Set<String>, blocked: Boolean) {
        if (!isOwner(ctx)) return
        val want = if (blocked) apps else emptySet()
        if (want == suspended) return
        try {
            val d = dpm(ctx)
            val a = admin(ctx)
            val release = (suspended ?: apps) - want
            if (release.isNotEmpty()) d.setPackagesSuspended(a, release.toTypedArray(), false)
            if (want.isNotEmpty()) d.setPackagesSuspended(a, want.toTypedArray(), true)
            suspended = want
            Log.i("MimirOwner", "suspended=$want")
        } catch (e: Exception) {
            Log.w("MimirOwner", "suspend failed: $e")
        }
    }

    fun isBlocking(): Boolean = !suspended.isNullOrEmpty()

    /** Undo everything and stop being device owner: the exit that isn't a
     *  factory reset. Only Mimir can trigger it (phone.release_device_owner). */
    fun release(ctx: Context, apps: Set<String>): Boolean {
        val d = dpm(ctx)
        val a = admin(ctx)
        // Plain device admin (what the phone has: 23 accounts rule out owner)
        // only hides the Stop button and greys out Force stop; drop that.
        if (!isOwner(ctx)) {
            if (!d.isAdminActive(a)) return false
            d.removeActiveAdmin(a)
            return true
        }
        d.setPackagesSuspended(a, apps.toTypedArray(), false)
        suspended = emptySet()
        d.setUninstallBlocked(a, ctx.packageName, false)
        d.clearUserRestriction(a, UserManager.DISALLOW_SAFE_BOOT)
        d.clearUserRestriction(a, UserManager.DISALLOW_DEBUGGING_FEATURES)
        @Suppress("DEPRECATION") d.clearDeviceOwnerApp(ctx.packageName)
        return true
    }
}
