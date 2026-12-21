import 'dart:convert';

import 'package:http/http.dart' as http;
import 'package:shared_preferences/shared_preferences.dart';

import '../config.dart';
import 'mimir_client.dart';

/// Pulls the rules down from the server and caches them where the native
/// enforcement tick already looks.
///
/// The app used to *own* these rules: the blocklist was a Kotlin constant,
/// quota and lockdown hours were local preferences. So "Mimir, block LinkedIn
/// too" required editing Kotlin and shipping a new APK, which is not something
/// an assistant can do on the spot. Policy now lives on the Pi and this class
/// brings it down.
///
/// The part that matters most is what this deliberately does NOT do: it never
/// puts the network on the enforcement path. `MimirAccessibilityService`
/// evaluates the rules every five seconds, and blocking that fails open when
/// the wifi drops is not blocking. So policy is fetched opportunistically,
/// written into SharedPreferences, and read from there by native code that
/// neither knows nor cares that a server was involved. A phone on a plane
/// enforces the last rules it saw, forever, which is the correct behaviour.
class PolicySync {
  static const _versionKey = 'policy_version';
  static const _appsKey = 'policy_blocked_apps';
  static const _sitesKey = 'policy_blocked_sites';
  static const _quotaKey = 'daily_quota_seconds';
  static const _lockStartKey = 'morning_lockdown_start';
  static const _lockEndKey = 'morning_lockdown_end';
  static const _syncedAtKey = 'policy_synced_at';

  /// Fetch once and cache. Returns true when new rules were stored.
  ///
  /// Failure is silent and non-destructive on purpose: an unreachable Pi must
  /// leave the cached rules exactly as they were rather than clearing them,
  /// since "cannot reach the server" is not a reason to stop blocking.
  static Future<bool> syncOnce() async {
    final Map<String, dynamic>? policy = await _fetch();
    if (policy == null) return false;

    final prefs = await SharedPreferences.getInstance();
    final version = (policy['version'] as num?)?.toInt() ?? 0;
    final known = prefs.getInt(_versionKey) ?? -1;
    // Always record the attempt, so staleness is measurable even when nothing
    // changed.
    await prefs.setInt(_syncedAtKey, DateTime.now().millisecondsSinceEpoch);
    // Today's limit includes extra minutes Mimir gave, which change without a
    // new policy version, so it's written on every sync.
    final quota = (policy['daily_quota_seconds'] as num?)?.toInt();
    if (quota != null) await prefs.setInt(_quotaKey, quota);
    if (version == known) return false;

    final apps = (policy['blocked_apps'] as List?)?.cast<String>() ?? const [];
    final sites =
        (policy['blocked_sites'] as List?)?.cast<String>() ?? const [];
    await prefs.setStringList(_appsKey, apps);
    await prefs.setStringList(_sitesKey, sites);

    final lockStart = (policy['lockdown_start_hour'] as num?)?.toInt();
    if (lockStart != null) await prefs.setInt(_lockStartKey, lockStart);
    final lockEnd = (policy['lockdown_end_hour'] as num?)?.toInt();
    if (lockEnd != null) await prefs.setInt(_lockEndKey, lockEnd);

    await prefs.setInt(_versionKey, version);
    return true;
  }

  static Future<Map<String, dynamic>?> _fetch() async {
    for (final host in await MimirClient.companionHosts()) {
      try {
        final response = await http
            .get(
              Uri.parse('${MimirConfig.apiBaseUrl(host)}/policy'),
              headers: {'X-Mimir-Token': MimirConfig.sharedToken},
            )
            .timeout(const Duration(seconds: 5));
        if (response.statusCode < 200 || response.statusCode >= 300) continue;
        final body = jsonDecode(response.body) as Map<String, dynamic>;
        final policy = body['policy'];
        if (policy is Map<String, dynamic>) return policy;
      } catch (_) {
        // Try the next host; an unreachable one is ordinary, not an error.
      }
    }
    return null;
  }

  /// How long ago the rules were last confirmed with the server. Null when they
  /// never have been -- worth surfacing, since silently enforcing month-old
  /// rules is a different thing from enforcing current ones.
  static Future<Duration?> timeSinceSync() async {
    final prefs = await SharedPreferences.getInstance();
    final millis = prefs.getInt(_syncedAtKey);
    if (millis == null) return null;
    return DateTime.now().difference(
      DateTime.fromMillisecondsSinceEpoch(millis),
    );
  }
}
