import 'dart:async';
import 'dart:convert';

import 'package:flutter/services.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../config.dart';
import 'mimir_client.dart';

class NotificationTriageService {
  static const _access = MethodChannel('mimir/notification_access');
  static const _events = EventChannel('mimir/notifications');
  static const _alertsKey = 'important_alerts';
  static const _unlockUntilKey = 'temporary_unlock_until';
  static const _unlockLogKey = 'temporary_unlock_log';

  static StreamSubscription<dynamic>? _sub;

  static Future<bool> isEnabled() async {
    try {
      return await _access.invokeMethod<bool>('isEnabled') ?? false;
    } catch (_) {
      return false;
    }
  }

  static Future<void> openSettings() async {
    try {
      await _access.invokeMethod<void>('openSettings');
    } catch (_) {}
  }

  static void start() {
    _sub?.cancel();
    _sub = _events.receiveBroadcastStream().listen((raw) async {
      if (raw is! Map) return;
      final packageName = raw['package']?.toString() ?? '';
      if (packageName.isEmpty || packageName == 'com.triamb.mimir_app') {
        return;
      }

      final result = await MimirClient.postNotificationEvent(
        packageName: packageName,
        title: raw['title']?.toString() ?? '',
        text: raw['text']?.toString() ?? '',
        subText: raw['subText']?.toString() ?? '',
        postTime: raw['postTime'] is int ? raw['postTime'] as int : 0,
      );
      if (result == null) return;
      final classification = result['classification']?.toString() ?? 'ignore';
      if (classification == 'show_inside_mimir' ||
          classification == 'temporary_unlock') {
        await saveAlert(result);
      }
      if (classification == 'temporary_unlock') {
        final seconds =
            int.tryParse(result['unlock_seconds']?.toString() ?? '') ??
            MimirConfig.temporaryUnlock.inSeconds;
        await grantTemporaryUnlock(
          Duration(seconds: seconds),
          result['reason']?.toString() ?? 'important notification',
        );
      }
    });
  }

  static Future<void> grantTemporaryUnlock(
    Duration duration,
    String reason,
  ) async {
    final prefs = await SharedPreferences.getInstance();
    final until = DateTime.now().add(duration);
    await prefs.setInt(_unlockUntilKey, until.millisecondsSinceEpoch);
    final log = prefs.getStringList(_unlockLogKey) ?? [];
    await prefs.setStringList(
      _unlockLogKey,
      [
        '${DateTime.now().toIso8601String()}|${duration.inSeconds}|$reason',
        ...log,
      ].take(100).toList(),
    );
  }

  static Future<DateTime?> temporaryUnlockUntil() async {
    final prefs = await SharedPreferences.getInstance();
    final millis = prefs.getInt(_unlockUntilKey);
    if (millis == null) return null;
    final until = DateTime.fromMillisecondsSinceEpoch(millis);
    if (until.isBefore(DateTime.now())) return null;
    return until;
  }

  static Future<void> saveAlert(Map<String, dynamic> alert) async {
    final prefs = await SharedPreferences.getInstance();
    final current = prefs.getStringList(_alertsKey) ?? [];
    final cleanAlert = _sanitizeAlert(alert);
    final encoded = jsonEncode({
      ...cleanAlert,
      'saved_at': DateTime.now().toIso8601String(),
    });
    final fingerprint = _fingerprint(cleanAlert);
    final updated = [
      encoded,
      ...current.where((item) {
        try {
          final existing = _sanitizeAlert(
            jsonDecode(item) as Map<String, dynamic>,
          );
          return _fingerprint(existing) != fingerprint;
        } catch (_) {
          return true;
        }
      }),
    ].take(30).toList();
    await prefs.setStringList(_alertsKey, updated);
  }

  static Future<List<Map<String, dynamic>>> loadAlerts() async {
    final prefs = await SharedPreferences.getInstance();
    final current = prefs.getStringList(_alertsKey) ?? [];
    final seen = <String>{};
    final alerts = <Map<String, dynamic>>[];
    for (final item in current) {
      try {
        final alert = _sanitizeAlert(jsonDecode(item) as Map<String, dynamic>);
        if (alert.isEmpty) continue;
        final fingerprint = _fingerprint(alert);
        if (seen.add(fingerprint)) alerts.add(alert);
      } catch (_) {}
    }
    if (alerts.length != current.length) {
      await prefs.setStringList(
        _alertsKey,
        alerts.map((alert) => jsonEncode(alert)).take(30).toList(),
      );
    }
    return alerts;
  }

  static Future<void> clearAlerts() async {
    final prefs = await SharedPreferences.getInstance();
    await prefs.remove(_alertsKey);
  }

  static Map<String, dynamic> _sanitizeAlert(Map<String, dynamic> alert) {
    return {
      ...alert,
      if (alert['summary'] != null)
        'summary': _cleanText(alert['summary'].toString(), maxLength: 180),
      if (alert['reason'] != null)
        'reason': _cleanText(alert['reason'].toString(), maxLength: 120),
    };
  }

  static String _fingerprint(Map<String, dynamic> alert) {
    final notification = alert['notification'];
    final source = notification is Map ? notification : const {};
    final packageName = source['package']?.toString() ?? '';
    final title = _cleanText(source['title']?.toString() ?? '', maxLength: 80);
    final body = _cleanText(source['text']?.toString() ?? '', maxLength: 120);
    final classification = alert['classification']?.toString() ?? '';
    return '$packageName|$classification|$title|$body'.toLowerCase();
  }

  static String _cleanText(String value, {required int maxLength}) {
    var text = value
        .replaceAll(
          RegExp(r'[\u200B-\u200F\u202A-\u202E\u2060-\u206F\uFEFF]'),
          ' ',
        )
        .replaceAll(RegExp(r'\uFFFD+'), ' ')
        .replaceAll(RegExp(r'(?:\?\s*){3,}'), ' ')
        .replaceAll(RegExp(r'\s+'), ' ')
        .trim();
    if (text.length > maxLength) {
      text = '${text.substring(0, maxLength).trim()}...';
    }
    return text;
  }
}
