import 'dart:async';
import 'dart:convert';
import 'package:flutter/foundation.dart';
import 'package:flutter_foreground_task/flutter_foreground_task.dart';
import 'package:http/http.dart' as http;
import 'package:shared_preferences/shared_preferences.dart';
import '../config.dart';
import 'phone_operator_service.dart';

typedef NudgeCallback = void Function(String message);
typedef JsonCallback = void Function(Map<String, dynamic> payload);
typedef OperatorPromptHandler =
    Future<Map<String, dynamic>> Function(Map<String, dynamic> payload);

class MimirClient {
  static MimirClient? _instance;
  static MimirClient get instance => _instance ??= MimirClient._();

  MimirClient._();

  bool _connected = false;

  bool get connected => _connected;

  final List<VoidCallback> _connectionListeners = [];
  final List<NudgeCallback> _nudgeListeners = [];
  final List<void Function(String)> _chatListeners = [];
  final List<void Function(String)> _chatChunkListeners = [];
  final List<VoidCallback> _chatDoneListeners = [];
  final List<void Function(String)> _audioListeners = [];
  final List<JsonCallback> _importantAlertListeners = [];
  final List<JsonCallback> _pcGameListeners = [];
  final List<void Function(String tool, String status, bool? ok)>
  _toolTraceListeners = [];
  OperatorPromptHandler? _operatorPromptHandler;

  static Map<String, String> get _jsonHeaders => {
    'Content-Type': 'application/json',
    'X-Mimir-Token': MimirConfig.sharedToken,
  };

  void addConnectionListener(VoidCallback cb) => _connectionListeners.add(cb);
  void removeConnectionListener(VoidCallback cb) =>
      _connectionListeners.remove(cb);
  void addNudgeListener(NudgeCallback cb) => _nudgeListeners.add(cb);
  void removeNudgeListener(NudgeCallback cb) => _nudgeListeners.remove(cb);
  void addChatListener(void Function(String) cb) => _chatListeners.add(cb);
  void removeChatListener(void Function(String) cb) =>
      _chatListeners.remove(cb);
  void addChatChunkListener(void Function(String) cb) =>
      _chatChunkListeners.add(cb);
  void removeChatChunkListener(void Function(String) cb) =>
      _chatChunkListeners.remove(cb);
  void addChatDoneListener(VoidCallback cb) => _chatDoneListeners.add(cb);
  void removeChatDoneListener(VoidCallback cb) => _chatDoneListeners.remove(cb);
  void addAudioListener(void Function(String) cb) => _audioListeners.add(cb);
  void removeAudioListener(void Function(String) cb) =>
      _audioListeners.remove(cb);
  void addImportantAlertListener(JsonCallback cb) =>
      _importantAlertListeners.add(cb);
  void removeImportantAlertListener(JsonCallback cb) =>
      _importantAlertListeners.remove(cb);
  void addPcGameListener(JsonCallback cb) => _pcGameListeners.add(cb);
  void removePcGameListener(JsonCallback cb) => _pcGameListeners.remove(cb);
  // Tasks and canvases changed on the Pi (app v2 board): the payload carries the change.
  final List<void Function(Map<String, dynamic>)> _boardListeners = [];
  void addBoardListener(void Function(Map<String, dynamic>) cb) =>
      _boardListeners.add(cb);
  void removeBoardListener(void Function(Map<String, dynamic>) cb) =>
      _boardListeners.remove(cb);

  void addToolTraceListener(
    void Function(String tool, String status, bool? ok) cb,
  ) => _toolTraceListeners.add(cb);
  void removeToolTraceListener(
    void Function(String tool, String status, bool? ok) cb,
  ) => _toolTraceListeners.remove(cb);
  void setOperatorPromptHandler(OperatorPromptHandler handler) =>
      _operatorPromptHandler = handler;

  /// Handles messages bridged from the task isolate. Returns true when consumed.
  bool handleTaskData(Object data) {
    if (data is! Map) return false;
    switch (data['type']) {
      case 'ws_event':
        final event = data['event'];
        if (event is Map) {
          _dispatchServerEvent(Map<String, dynamic>.from(event));
        }
        return true;
      case 'phone_tool_exec':
        // Receipt first, so the task isolate knows this isolate is alive and
        // never re-sends (see SocketTask._forwardToMain).
        FlutterForegroundTask.sendDataToTask({
          'type': 'phone_tool_ack',
          'request_id': data['request_id'],
        });
        _execPhoneTool(Map<String, dynamic>.from(data));
        return true;
      case 'operator_prompt_exec':
        _execOperatorPrompt(Map<String, dynamic>.from(data));
        return true;
    }
    return false;
  }

  void _dispatchServerEvent(Map<String, dynamic> msg) {
    try {
      final type = msg['type'] as String?;
      final text = msg['text'] as String? ?? '';

      switch (type) {
        case 'connection_state':
          _connected = msg['connected'] == true;
          for (final cb in _connectionListeners) {
            cb();
          }
          break;
        case 'chat_chunk':
          for (final cb in _chatChunkListeners) {
            cb(text);
          }
          break;
        case 'chat_done':
          for (final cb in _chatDoneListeners) {
            cb();
          }
          break;
        case 'chat':
          for (final cb in _chatListeners) {
            cb(text);
          }
          break;
        case 'nudge':
          for (final cb in _nudgeListeners) {
            cb(text);
          }
          final audio = msg['audio'] as String?;
          if (audio != null) {
            for (final cb in _audioListeners) {
              cb(audio);
            }
          }
          break;
        case 'audio':
          final data = msg['data'] as String? ?? '';
          for (final cb in _audioListeners) {
            cb(data);
          }
          break;
        case 'notification_triage':
          for (final cb in _importantAlertListeners) {
            cb(msg);
          }
          break;
        case 'pc_game':
          postPcAlertSeen(msg);
          for (final cb in _pcGameListeners) {
            cb(msg);
          }
          break;
        case 'task':
        case 'canvas':
        case 'approval':
        case 'approval_done':
        case 'takeover':
        case 'stopped':
          for (final cb in List.of(_boardListeners)) {
            cb(msg);
          }
          break;
        case 'tool_trace':
          final tool = msg['tool'] as String? ?? '';
          final status = msg['status'] as String? ?? '';
          final ok = msg['ok'] as bool?;
          for (final cb in _toolTraceListeners) {
            cb(tool, status, ok);
          }
          break;
      }
    } catch (_) {}
  }

  Future<void> _execPhoneTool(Map<String, dynamic> data) async {
    // ignore: avoid_print
    print('[MimirClient] exec ${data['tool']} in main isolate');
    final result = await PhoneOperatorService.run(
      data['tool']?.toString() ?? '',
      args: data['args'] is Map
          ? Map<String, dynamic>.from(data['args'] as Map)
          : <String, dynamic>{},
      confirmed: data['confirmed'] == true,
      source: 'gateway',
    );
    FlutterForegroundTask.sendDataToTask({
      'type': 'phone_tool_done',
      'request_id': data['request_id'],
      'tool': data['tool'],
      'result': result,
    });
  }

  Future<void> _execOperatorPrompt(Map<String, dynamic> msg) async {
    final requestId = msg['request_id']?.toString() ?? '';
    Map<String, dynamic> result;
    try {
      final handler = _operatorPromptHandler;
      if (handler == null) {
        result = {
          'response': '',
          'cancelled': true,
          'error': 'no operator prompt handler',
        };
      } else {
        result = await handler(msg);
      }
    } catch (exc) {
      result = {'response': '', 'cancelled': true, 'error': exc.toString()};
    }
    FlutterForegroundTask.sendDataToTask({
      'type': 'operator_prompt_done',
      'request_id': requestId,
      'response': result['response']?.toString() ?? '',
      'cancelled': result['cancelled'] == true,
      if (result['error'] != null) 'error': result['error'].toString(),
    });
  }

  static Future<void> postDoomscrollEvent({
    required String pkg,
    required int durationSeconds,
    required int dailyTotalSeconds,
    required int dailyQuotaSeconds,
  }) async {
    final body = jsonEncode({
      'app': pkg,
      'duration_seconds': durationSeconds,
      'daily_total_seconds': dailyTotalSeconds,
      'daily_quota_seconds': dailyQuotaSeconds,
    });

    try {
      final url = await _doomscrollEventUrl();
      await http
          .post(Uri.parse(url), headers: _jsonHeaders, body: body)
          .timeout(const Duration(seconds: 5));
    } catch (_) {
      // Companion unreachable is fine; local blocking remains authoritative.
    }
  }

  static Future<Map<String, dynamic>?> postNotificationEvent({
    required String packageName,
    required String title,
    required String text,
    required String subText,
    required int postTime,
  }) async {
    final body = jsonEncode({
      'package': packageName,
      'title': title,
      'text': text,
      'sub_text': subText,
      'post_time': postTime,
    });

    try {
      final baseUrl = await _apiBaseUrl();
      final response = await http
          .post(
            Uri.parse('$baseUrl/events/notification'),
            headers: _jsonHeaders,
            body: body,
          )
          .timeout(const Duration(seconds: 8));
      if (response.statusCode < 200 || response.statusCode >= 300) {
        return null;
      }
      return jsonDecode(response.body) as Map<String, dynamic>;
    } catch (_) {
      return null;
    }
  }

  static Future<void> postPcAlertSeen(Map<String, dynamic> event) async {
    try {
      final baseUrl = await _apiBaseUrl();
      await http
          .post(
            Uri.parse('$baseUrl/events/pc_alert_seen'),
            headers: _jsonHeaders,
            body: jsonEncode({
              'seen_at': DateTime.now().toIso8601String(),
              'event': event['event'],
              'payload': event['payload'],
            }),
          )
          .timeout(const Duration(seconds: 3));
    } catch (_) {}
  }

  static Future<Map<String, dynamic>?> fetchState() async {
    try {
      final baseUrl = await _apiBaseUrl();
      final response = await http
          .get(
            Uri.parse('$baseUrl/state'),
            headers: {'X-Mimir-Token': MimirConfig.sharedToken},
          )
          .timeout(const Duration(seconds: 5));
      if (response.statusCode < 200 || response.statusCode >= 300) {
        return null;
      }
      return jsonDecode(response.body) as Map<String, dynamic>;
    } catch (_) {
      return null;
    }
  }

  static Future<bool> companionHealthy() async {
    for (final host in await companionHosts()) {
      try {
        final response = await http
            .get(Uri.parse(MimirConfig.healthUrl(host)))
            .timeout(const Duration(seconds: 3));
        if (response.statusCode >= 200 && response.statusCode < 300) {
          await setCompanionHost(host);
          // Reconnection is owned by the foreground-task isolate's SocketTask.
          return true;
        }
      } catch (_) {}
    }
    return false;
  }

  static Future<Map<String, dynamic>?> createTodo(String text) async {
    return _postJson('/tools/todo', {'text': text});
  }

  static Future<Map<String, dynamic>?> createReminder(
    String text, {
    String? when,
  }) async {
    return _postJson('/tools/reminder', {'text': text, 'when': when});
  }

  static Future<Map<String, dynamic>?> completeTodo(String id) async {
    return _postJson('/tools/todo/$id/complete', {});
  }

  static Future<Map<String, dynamic>?> runTool(
    String tool,
    Map<String, dynamic> args,
  ) async {
    return _postJson('/tools/${tool.replaceAll('.', '/')}', args);
  }

  static Future<Map<String, dynamic>?> _postJson(
    String path,
    Map<String, dynamic> payload,
  ) async {
    try {
      final baseUrl = await _apiBaseUrl();
      final response = await http
          .post(
            Uri.parse('$baseUrl$path'),
            headers: _jsonHeaders,
            body: jsonEncode(payload),
          )
          .timeout(const Duration(seconds: 8));
      if (response.statusCode < 200 || response.statusCode >= 300) {
        return null;
      }
      return jsonDecode(response.body) as Map<String, dynamic>;
    } catch (_) {
      return null;
    }
  }

  /// His Stop button: ends Mimir's running turn and hands him the phone.
  void sendStop() => _send({'type': 'stop'});

  /// His tap on an approval card: the Pi's first tap anywhere decides.
  void sendApproval(String id, bool allow) =>
      _send({'type': 'approval_response', 'id': id, 'allow': allow});

  void sendChat(String text, {String? sessionId, bool voice = false}) {
    _send({
      'type': 'chat',
      'text': text,
      if (sessionId != null) 'session_id': sessionId,
      'voice': voice,
    });
  }

  void _send(Map<String, dynamic> msg) {
    FlutterForegroundTask.sendDataToTask({'type': 'ws_send', 'payload': msg});
  }

  static Future<String> companionHost() async {
    final prefs = await SharedPreferences.getInstance();
    final host = prefs.getString('companion_host')?.trim();
    if (host == null || host.isEmpty) return MimirConfig.defaultCompanionHost;
    return host;
  }

  static Future<List<String>> companionHosts() async {
    final stored = await companionHost();
    // A host set by hand goes FIRST. It used to be appended last, behind every
    // compiled default, which meant setting one in Settings had almost no
    // effect -- a default would answer before the chosen host was ever tried.
    return [
      stored,
      ...MimirConfig.fallbackCompanionHosts,
    ].where((host) => host.trim().isNotEmpty).toSet().toList();
  }

  static Future<void> setCompanionHost(String host) async {
    final prefs = await SharedPreferences.getInstance();
    await prefs.setString('companion_host', host.trim());
  }

  static Future<String> _apiBaseUrl() async =>
      MimirConfig.apiBaseUrl(await companionHost());

  static Future<String> _doomscrollEventUrl() async =>
      MimirConfig.doomscrollEventUrl(await companionHost());
}
