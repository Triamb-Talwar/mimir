import 'dart:convert';

import 'package:flutter/services.dart';
import 'package:shared_preferences/shared_preferences.dart';

class PhoneOperatorService {
  static const _channel = MethodChannel('mimir/operator');
  // v2 keeps a one-line summary per call. v1 stored every result in full
  // (screen dumps included, 200 of them): ~700KB in SharedPreferences, which
  // Android rewrites whole on every save. main.dart removes the v1 key.
  static const _logKey = 'operator_action_log_v2';
  static const legacyLogKey = 'operator_action_log';

  static const Set<String> safeTools = {
    'phone.status',
    // The only way out of device owner short of a factory reset, so it is only
    // reachable through Mimir (Discord), never from a screen on this phone.
    'phone.release_device_owner',
    'phone.health',
    'permission.status',
    'phone.permission_status',
    'foreground.app',
    'phone.foreground_app',
    'settings.open',
    'phone.open_settings',
    'app.info',
    'phone.app_info',
    'app.open',
    'phone.open_app',
    'app.force_stop',
    'phone.force_stop_app',
    'screen.read',
    'phone.read_screen',
    'screen.screenshot',
    'phone.screenshot',
    'phone.describe_screen',
    'screen.tap_text',
    'phone.tap_text',
    'screen.find_text',
    'phone.find_visible_text',
    'screen.assert_text',
    'phone.assert_visible_text',
    'screen.clickable_elements',
    'phone.get_clickable_elements',
    'input.tap',
    'phone.tap_coordinates',
    'phone.tap_element',
    'input.long_press',
    'phone.long_press',
    'input.swipe',
    'phone.swipe',
    'input.scroll',
    'phone.scroll',
    'input.type_text',
    'phone.type_text',
    'input.clear_text',
    'phone.clear_text_field',
    'input.key',
    'phone.press_key',
    'nav.back',
    'phone.back',
    'nav.home',
    'phone.home',
    'nav.recents',
    'phone.recents',
    'phone.wait',
    'phone.policy_check',
    'phone.confirm_action',
    'phone.require_user_approval',
    'phone.cancel_if_uncertain',
    'phone.audit_log',
    'phone.block_app',
    'phone.start_focus_session',
    'phone.set_lockdown_window',
    'phone.set_alarm',
    'phone.operator_backend_status',
    'shizuku.status',
    'shizuku.request_permission',
    'shizuku.shell', // the gateway allows only its SHELL_OK list
    'phone.request_shizuku_permission',
    'phone.call_draft',
    'phone.call_send',
    'phone.call_contact',
    'phone.sms_draft',
    'phone.sms_send',
    'phone.message_app_draft',
    'phone.message_app_send',
    'phone.open_conversation',
    // Addressable primitives — prefer these over screen driving.
    'phone.open_url',
    'phone.tap_id',
    'phone.find_id',
    'phone.contact_lookup',
    'phone.request_contacts_permission',
    'phone.play_media',
    'phone.set_timer',
    // Quick-fire tools (PhoneTools.kt); names pass through to native as-is.
    'phone.media',
    'phone.notifications',
    'phone.calendar',
    'phone.volume',
    'phone.dnd',
    'phone.battery',
    'phone.screen_time',
    'phone.torch',
    'phone.alarm',
    'phone.timer',
    'phone.open',
    'phone.brightness',
    'phone.update_app',
  };

  // These place a real phone call now (not just the dialer), so Mimir must
  // pass confirmed:true, which it does only when he asked for that call.
  static const Set<String> riskyTools = {
    'phone.call_send',
    'phone.call_contact',
  };

  static Future<Map<String, dynamic>> run(
    String tool, {
    Map<String, dynamic> args = const {},
    bool confirmed = false,
    String source = 'app',
  }) async {
    if (!safeTools.contains(tool)) {
      final result = {'ok': false, 'error': 'unknown operator tool: $tool'};
      await _log(tool, args, confirmed, source, result);
      return result;
    }
    final prefs = await SharedPreferences.getInstance();
    if (!(prefs.getBool('operator_enabled') ?? true)) {
      final result = {'ok': false, 'error': 'operator tools disabled'};
      await _log(tool, args, confirmed, source, result);
      return result;
    }
    if (riskyTools.contains(tool) && !confirmed) {
      final result = {
        'ok': false,
        'requires_confirmation': true,
        'error': 'confirmation required',
      };
      await _log(tool, args, confirmed, source, result);
      return result;
    }

    final local = await _runLocalTool(tool, args);
    if (local != null) {
      await _log(tool, args, confirmed, source, local);
      return local;
    }

    try {
      final raw = await _channel.invokeMethod<Map<dynamic, dynamic>>('run', {
        'tool': _nativeToolName(tool),
        'args': args,
      });
      final result = Map<String, dynamic>.from(raw ?? const {});
      await _log(tool, args, confirmed, source, result);
      return result;
    } catch (exc) {
      final result = {'ok': false, 'error': exc.toString()};
      await _log(tool, args, confirmed, source, result);
      return result;
    }
  }

  static String _nativeToolName(String tool) {
    return switch (tool) {
      'phone.health' => 'phone.status',
      'phone.permission_status' => 'permission.status',
      'phone.foreground_app' => 'foreground.app',
      'phone.open_settings' => 'settings.open',
      'phone.app_info' => 'app.info',
      'phone.open_app' => 'app.open',
      'phone.force_stop_app' => 'app.force_stop',
      'phone.read_screen' => 'screen.read',
      'phone.describe_screen' => 'screen.read',
      'phone.tap_text' => 'screen.tap_text',
      'phone.tap_id' => 'screen.tap_id',
      'phone.find_id' => 'screen.find_id',
      'phone.open_url' => 'intent.view',
      'phone.contact_lookup' => 'contacts.lookup',
      'phone.request_contacts_permission' => 'contacts.request_permission',
      'phone.play_media' => 'media.play',
      'phone.set_timer' => 'alarm.set_timer',
      'phone.find_visible_text' => 'screen.find_text',
      'phone.assert_visible_text' => 'screen.assert_text',
      'phone.get_clickable_elements' => 'screen.clickable_elements',
      'phone.tap_coordinates' => 'input.tap',
      'phone.long_press' => 'input.long_press',
      'phone.swipe' => 'input.swipe',
      'phone.scroll' => 'input.scroll',
      'phone.type_text' => 'input.type_text',
      'phone.clear_text_field' => 'input.clear_text',
      'phone.press_key' => 'input.key',
      'phone.back' => 'nav.back',
      'phone.home' => 'nav.home',
      'phone.recents' => 'nav.recents',
      'phone.operator_backend_status' => 'shizuku.status',
      'phone.request_shizuku_permission' => 'shizuku.request_permission',
      'phone.call_draft' => 'comm.dial',
      'phone.call_send' => 'comm.call',
      'phone.call_contact' => 'comm.call',
      'phone.sms_draft' => 'comm.sms_draft',
      'phone.sms_send' => 'comm.sms_send',
      'phone.message_app_draft' => 'comm.message_app_draft',
      'phone.message_app_send' => 'comm.message_app_draft',
      'phone.open_conversation' => 'comm.message_app_draft',
      'phone.set_alarm' || 'phone.alarm' => 'alarm.set',
      'phone.timer' => 'alarm.set_timer',
      _ => tool,
    };
  }

  static Future<Map<String, dynamic>?> _runLocalTool(
    String tool,
    Map<String, dynamic> args,
  ) async {
    if (tool == 'phone.block_app') {
      final pkg = args['package']?.toString();
      if (pkg == null || pkg.trim().isEmpty) {
        return {'ok': false, 'error': 'missing package'};
      }
      final prefs = await SharedPreferences.getInstance();
      final custom = prefs.getStringList('custom_blocklist') ?? [];
      final label = args['label']?.toString() ?? pkg.split('.').last;
      final entry = '$pkg|$label';
      if (!custom.contains(entry)) {
        await prefs.setStringList('custom_blocklist', [entry, ...custom]);
      }
      return {'ok': true, 'package': pkg, 'label': label};
    }
    if (tool == 'phone.start_focus_session') {
      final prefs = await SharedPreferences.getInstance();
      final minutes = int.tryParse(args['minutes']?.toString() ?? '') ?? 60;
      final mode = args['mode']?.toString() ?? 'study';
      final until = DateTime.now().add(Duration(minutes: minutes));
      await prefs.setString('active_focus_mode', mode);
      // Millis, not ISO text: the native watcher reads it every tick.
      await prefs.setInt('active_focus_until', until.millisecondsSinceEpoch);
      await prefs.setString(
        'active_focus_started_at',
        DateTime.now().toIso8601String(),
      );
      return {
        'ok': true,
        'mode': mode,
        'minutes': minutes,
        'until': until.toIso8601String(),
      };
    }
    if (tool == 'phone.set_lockdown_window') {
      final start = int.tryParse(args['start_hour']?.toString() ?? '');
      final end = int.tryParse(args['end_hour']?.toString() ?? '');
      if (start == null ||
          end == null ||
          start < 0 ||
          start > 23 ||
          end < 0 ||
          end > 23) {
        return {'ok': false, 'error': 'start_hour and end_hour must be 0..23'};
      }
      final prefs = await SharedPreferences.getInstance();
      await prefs.setInt('morning_lockdown_start', start);
      await prefs.setInt('morning_lockdown_end', end);
      return {
        'ok': true,
        'start_hour': start,
        'end_hour': end,
        'note':
            'lockdown applies daily while current hour is in the configured window',
      };
    }
    if (tool == 'phone.wait') {
      final ms = int.tryParse(args['ms']?.toString() ?? '') ?? 500;
      await Future<void>.delayed(Duration(milliseconds: ms.clamp(50, 10000)));
      return {'ok': true, 'waited_ms': ms.clamp(50, 10000)};
    }
    if (tool == 'phone.policy_check') {
      return {
        'ok': true,
        'allowed': true,
        'requires_confirmation': false,
        'note':
            'local policy placeholder; companion enforces sensitive actions',
      };
    }
    if (tool == 'phone.confirm_action' ||
        tool == 'phone.require_user_approval') {
      return {
        'ok': false,
        'requires_confirmation': true,
        'summary': args['summary']?.toString() ?? 'Confirm action',
      };
    }
    if (tool == 'phone.cancel_if_uncertain') {
      return {'ok': false, 'cancelled': true, 'reason': args['reason']};
    }
    if (tool == 'phone.audit_log') {
      return {'ok': true, 'logged': true};
    }
    return null;
  }

  static Future<List<Map<String, dynamic>>> loadLog() async {
    final prefs = await SharedPreferences.getInstance();
    return (prefs.getStringList(_logKey) ?? [])
        .map((entry) {
          try {
            return jsonDecode(entry) as Map<String, dynamic>;
          } catch (_) {
            return <String, dynamic>{};
          }
        })
        .where((entry) => entry.isNotEmpty)
        .toList();
  }

  static Future<void> _log(
    String tool,
    Map<String, dynamic> args,
    bool confirmed,
    String source,
    Map<String, dynamic> result,
  ) async {
    final prefs = await SharedPreferences.getInstance();
    final log = prefs.getStringList(_logKey) ?? [];
    final error = result['error']?.toString();
    final event = jsonEncode({
      'created_at': DateTime.now().toIso8601String(),
      'tool': tool,
      'source': source,
      'ok': result['ok'],
      if (error != null)
        'error': error.length > 120 ? error.substring(0, 120) : error,
    });
    await prefs.setStringList(_logKey, [event, ...log].take(50).toList());
  }
}
