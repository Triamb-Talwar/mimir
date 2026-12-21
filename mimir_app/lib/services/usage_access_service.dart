import 'package:flutter/services.dart';

class UsageAccessService {
  static const _channel = MethodChannel('mimir/usage_access');

  static Future<bool> isEnabled() async {
    try {
      return await _channel.invokeMethod<bool>('isEnabled') ?? false;
    } catch (_) {
      return false;
    }
  }

  static Future<void> openSettings() async {
    try {
      await _channel.invokeMethod<void>('openSettings');
    } catch (_) {}
  }

  static Future<String?> foregroundPackage() async {
    try {
      final pkg = await _channel.invokeMethod<String>('foregroundPackage');
      if (pkg == null || pkg.isEmpty) return null;
      return pkg;
    } catch (_) {
      return null;
    }
  }
}
