import 'package:flutter/services.dart';
import 'package:shared_preferences/shared_preferences.dart';

/// Bridges to the native Vosk wake-word detector (WakeWordManager.kt).
///
/// Detection, mic streaming, and the model all live natively (offline, free,
/// no account) so they survive the Flutter isolate. This class just toggles it
/// and relays the enabled flag. When a wake word is heard, the native side
/// launches the voice chat via the existing ACTION_VOICE_WAKE intent — so no
/// Dart callback is needed for the detection itself.
class WakeWordService {
  static const _channel = MethodChannel('mimir/wake_word');
  static const String enabledPref = 'wake_word_enabled';

  /// Start native detection if the user enabled it. Safe to call repeatedly.
  static Future<void> start(void Function() onWake) async {
    try {
      await _channel.invokeMethod('start');
    } catch (_) {}
  }

  static Future<bool> isEnabled() async {
    final prefs = await SharedPreferences.getInstance();
    return prefs.getBool(enabledPref) ?? false;
  }

  static Future<void> setEnabled(bool enabled) async {
    final prefs = await SharedPreferences.getInstance();
    await prefs.setBool(enabledPref, enabled);
    try {
      await _channel.invokeMethod(enabled ? 'start' : 'stop');
    } catch (_) {}
  }

  /// Release the mic so the chat's speech-to-text can use it.
  static Future<void> pause() async {
    try {
      await _channel.invokeMethod('pause');
    } catch (_) {}
  }

  static Future<void> resume() async {
    try {
      await _channel.invokeMethod('resume');
    } catch (_) {}
  }

  static Future<void> stop() async {
    try {
      await _channel.invokeMethod('stop');
    } catch (_) {}
  }

  /// Kept for API compatibility with the Settings screen restart flow.
  static Future<void> restart() async {
    await stop();
    await start(() {});
  }
}
