import 'package:shared_preferences/shared_preferences.dart';

/// Read-only view of the quota counters.
///
/// **Kotlin owns these counters.** `MimirAccessibilityService.nativeTick()` is
/// the only writer: it counts blocklisted app and site time, and performs the
/// daily reset. It has to be, because it survives the app being swiped from
/// recents while the Flutter isolate does not.
///
/// So this class only reads. The previous version also carried `add`,
/// `addBlocklisted` and `reset`, which had **zero callers** — dead code that
/// nonetheless made it look as though Dart were a second writer.
///
/// The subtler problem it had: every getter called a `_maybeReset` that
/// *deleted every `quota_*` key* when the stored date was stale. That is a
/// destructive write on a read path — merely opening the home screen could
/// clear counters, and a read that mutates is a trap for whoever touches this
/// next. Reads now report zero for a stale day and leave the writing to Kotlin,
/// whose own reset runs within five seconds anyway.
class QuotaTracker {
  static const _prefix = 'quota_';
  static const _dateKey = 'quota_reset_date';
  static const _globalKey = '${_prefix}all_blocklisted';

  /// Matches Kotlin's `todayKey()` exactly — both non-padded, e.g. `2026-9-4`.
  /// If these two ever diverge, each side reads the other's day as stale and
  /// the counters look permanently empty.
  static String _todayKey() {
    final now = DateTime.now().toLocal();
    return '${now.year}-${now.month}-${now.day}';
  }

  /// True when the stored counters belong to an earlier day, so callers should
  /// report zero rather than yesterday's total.
  static bool _isStale(SharedPreferences prefs) =>
      prefs.getString(_dateKey) != _todayKey();

  static Future<Duration> getTotal(String pkg) async {
    final prefs = await SharedPreferences.getInstance();
    await prefs.reload();
    if (_isStale(prefs)) return Duration.zero;
    return Duration(seconds: prefs.getInt('$_prefix$pkg') ?? 0);
  }

  static Future<Duration> getAllBlocklistedTotal(List<String> pkgs) async {
    final prefs = await SharedPreferences.getInstance();
    await prefs.reload();
    if (_isStale(prefs)) return Duration.zero;

    // Kotlin maintains the global counter and it now includes time on blocked
    // SITES too (keyed `quota_web:<domain>`), which summing per-package keys
    // would miss. Prefer it; fall back to a sum only if it is absent.
    final storedGlobal = prefs.getInt(_globalKey);
    if (storedGlobal != null) return Duration(seconds: storedGlobal);

    var total = 0;
    for (final pkg in pkgs) {
      total += prefs.getInt('$_prefix$pkg') ?? 0;
    }
    return Duration(seconds: total);
  }

  /// Per-site totals, for showing where the time actually went. Keys are
  /// written by Kotlin as `quota_web:<domain>`.
  static Future<Map<String, int>> getSiteTotals() async {
    final prefs = await SharedPreferences.getInstance();
    await prefs.reload();
    if (_isStale(prefs)) return const {};
    const sitePrefix = '${_prefix}web:';
    final out = <String, int>{};
    for (final key in prefs.getKeys()) {
      if (!key.startsWith(sitePrefix)) continue;
      final seconds = prefs.getInt(key) ?? 0;
      if (seconds > 0) out[key.substring(sitePrefix.length)] = seconds;
    }
    return out;
  }
}
