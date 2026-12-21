import 'dart:async';
import 'dart:convert';
import 'package:flutter_foreground_task/flutter_foreground_task.dart';
import 'package:web_socket_channel/web_socket_channel.dart';
import '../config.dart';

/// Owns the gateway WebSocket inside the foreground-task isolate, which is
/// exempt from Android background throttling. Tool execution still happens in
/// the main isolate (MethodChannels are registered on MainActivity's engine),
/// bridged via sendDataToMain / onMainData.
class SocketTask {
  WebSocketChannel? _channel;
  Timer? _reconnectTimer;
  // A gateway restart leaves the socket half-open through the Funnel proxy: no
  // error, no frames, "connected" to nothing. The gateway pings every 240 s, so
  // ~9 min of silence means the link is dead: drop it and reconnect (2026-11-10).
  Timer? _watchdog;
  static const _silenceLimit = Duration(seconds: 540);
  Duration _backoff = const Duration(seconds: 5);
  bool _running = false;
  bool connected = false;
  // Commands forwarded to the main isolate, awaiting its receipt.
  final Map<String, Map<String, dynamic>> _unacked = {};

  Future<void> start() async {
    _running = true;
    await _connect();
  }

  void stop() {
    _running = false;
    _reconnectTimer?.cancel();
    _watchdog?.cancel();
    _channel?.sink.close();
    _setConnected(false);
  }

  Future<void> _connect() async {
    if (!_running) return;
    _reconnectTimer?.cancel();
    for (final host in MimirConfig.socketUrls) {
      final channel = WebSocketChannel.connect(Uri.parse(host));
      try {
        await channel.ready.timeout(const Duration(seconds: 4));
        _channel = channel;
        channel.sink.add(
          jsonEncode({'type': 'hello', 'token': MimirConfig.sharedToken}),
        );
        _backoff = const Duration(seconds: 5);
        // ignore: avoid_print
        print('[SocketTask] connected to $host');
        _setConnected(true);
        _feedWatchdog();
        channel.stream.listen(
          (raw) {
            _feedWatchdog();
            _onFrame(raw);
          },
          onDone: () {
            if (identical(_channel, channel)) _onDisconnect();
          },
          onError: (_) {
            if (identical(_channel, channel)) _onDisconnect();
          },
          cancelOnError: true,
        );
        return;
      } catch (exc) {
        // ignore: avoid_print
        print('[SocketTask] connect to $host failed: $exc');
        // Fire-and-forget: awaiting close() on a socket that never opened
        // (e.g. an unroutable Tailscale IP) hangs forever and starves the
        // remaining hosts in this loop.
        channel.sink.close().catchError((_) {});
      }
    }
    _onDisconnect();
  }

  void _feedWatchdog() {
    _watchdog?.cancel();
    _watchdog = Timer(_silenceLimit, () {
      // ignore: avoid_print
      print(
        '[SocketTask] no frame for ${_silenceLimit.inSeconds}s: link is dead, reconnecting',
      );
      final dead = _channel;
      _channel = null;
      dead?.sink.close().catchError((_) {});
      _onDisconnect();
    });
  }

  void _onDisconnect() {
    _watchdog?.cancel();
    _setConnected(false);
    if (!_running) return;
    _reconnectTimer?.cancel();
    _reconnectTimer = Timer(_backoff, _connect);
    final next = _backoff * 2;
    // Each failed attempt wakes the cellular radio, so back off to 2 minutes.
    _backoff = next > const Duration(seconds: 120)
        ? const Duration(seconds: 120)
        : next;
  }

  void _setConnected(bool value) {
    connected = value;
    FlutterForegroundTask.sendDataToMain({
      'type': 'ws_event',
      'event': {'type': 'connection_state', 'connected': value},
    });
  }

  void _onFrame(dynamic raw) {
    Map<String, dynamic> msg;
    try {
      msg = jsonDecode(raw as String) as Map<String, dynamic>;
    } catch (_) {
      return;
    }
    switch (msg['type']) {
      case 'server_ping':
        sendJson({'type': 'server_pong'});
        break;
      case 'phone_tool_request':
        // ignore: avoid_print
        print('[SocketTask] tool_request ${msg['tool']} -> main isolate');
        // Who's on his screen, where he can see it: he couldn't tell which
        // model kept opening his Calendar (2026-11-10).
        if (msg['tool'] != 'phone.status') {
          final t = DateTime.now();
          final by = msg['by']?.toString() ?? 'Mimir';
          FlutterForegroundTask.updateService(
            notificationTitle: by == 'Mimir'
                ? 'Mimir is using your phone'
                : 'Mimir ($by) is using your phone',
            notificationText:
                '${msg['tool']} at ${t.hour}:${t.minute.toString().padLeft(2, '0')}',
          );
        }
        final exec = <String, dynamic>{
          'type': 'phone_tool_exec',
          'request_id': msg['request_id']?.toString() ?? '',
          'tool': msg['tool']?.toString() ?? '',
          'args': msg['args'] is Map
              ? Map<String, dynamic>.from(msg['args'] as Map)
              : <String, dynamic>{},
          'confirmed': msg['confirmed'] == true,
        };
        _forwardToMain(exec);
        break;
      case 'operator_user_prompt':
        FlutterForegroundTask.sendDataToMain({
          'type': 'operator_prompt_exec',
          ...msg,
        });
        break;
      case 'pc_game':
        // Game warnings reached the phone and were acknowledged, then went
        // nowhere: the main isolate appends them to a list inside the home
        // screen, which nobody is looking at while they are playing. A warning
        // you only see by opening an app is not a warning.
        //
        // Handled here for the same reason as nudges — this isolate survives
        // the app being swiped, which is the normal state during a game.
        final payload = msg['payload'];
        final pcText = payload is Map ? payload['message']?.toString() : null;
        if (pcText != null && pcText.isNotEmpty) {
          // ignore: avoid_print
          print('[SocketTask] pc_game: $pcText');
          FlutterForegroundTask.updateService(
            notificationTitle: 'Mimir — game time',
            notificationText: pcText,
          );
        }
        FlutterForegroundTask.sendDataToMain({
          'type': 'ws_event',
          'event': msg,
        });
        break;
      case 'approval':
        // He may not be in the app: say it where he looks.
        final ap = msg['approval'];
        if (ap is Map) {
          FlutterForegroundTask.updateService(
            notificationTitle: 'Mimir needs your OK',
            notificationText: '${ap['title']}',
          );
        }
        FlutterForegroundTask.sendDataToMain({
          'type': 'ws_event',
          'event': msg,
        });
        break;
      case 'nudge':
        // Mimir speaking first. This has to be handled HERE, in the task
        // isolate, rather than only forwarded on: the main isolate is dead
        // whenever the app has been swiped from recents, which is exactly when
        // an unprompted message is worth anything. Forwarding alone meant a
        // nudge was invisible unless Mimir happened to be open — so the server
        // spoke and nobody heard it.
        //
        // updateService rewrites the ongoing foreground notification, which is
        // the one delivery route available from this isolate (plugin
        // MethodChannels are not registered here). Honest limitation: it
        // updates a persistent notification rather than posting a new heads-up
        // one, so it appears in the shade and on the lock screen but does not
        // buzz. Good enough for "who got in touch"; a genuine interrupt would
        // need its own notification channel on the native side.
        final nudgeText = msg['text']?.toString() ?? '';
        if (nudgeText.isNotEmpty) {
          // ignore: avoid_print
          print('[SocketTask] nudge: $nudgeText');
          FlutterForegroundTask.updateService(
            notificationTitle: 'Mimir',
            notificationText: nudgeText,
          );
        }
        // Still forward it, so the chat screen shows and speaks it when open.
        FlutterForegroundTask.sendDataToMain({
          'type': 'ws_event',
          'event': msg,
        });
        break;
      default:
        FlutterForegroundTask.sendDataToMain({
          'type': 'ws_event',
          'event': msg,
        });
    }
  }

  void onMainData(Map data) {
    switch (data['type']) {
      case 'ws_state_query':
        // Main isolate (re)started and wants the current connection state —
        // it may have missed the last connection_state broadcast.
        _setConnected(connected);
        break;
      case 'ws_send':
        final payload = data['payload'];
        if (payload is Map) sendJson(Map<String, dynamic>.from(payload));
        break;
      case 'phone_tool_ack':
        _unacked.remove(data['request_id']);
        break;
      case 'phone_tool_done':
        // ignore: avoid_print
        print('[SocketTask] tool_done ${data['tool']} -> gateway');
        sendJson({
          'type': 'phone_tool_result',
          'request_id': data['request_id'],
          'tool': data['tool'],
          'result': data['result'],
        });
        break;
      case 'operator_prompt_done':
        sendJson({
          'type': 'operator_user_response',
          'request_id': data['request_id'],
          'response': data['response'] ?? '',
          'cancelled': data['cancelled'] == true,
          if (data['error'] != null) 'error': data['error'].toString(),
        });
        break;
    }
  }

  /// Phone tools run in the main isolate, which dies when the app is swiped
  /// from recents. It acks receipt at once; no ack within 2s means it's gone,
  /// so relaunch the app (which revives it) and send once more. Re-sending
  /// only un-acked commands is what keeps a slow tool (a WhatsApp send) from
  /// ever running twice.
  void _forwardToMain(Map<String, dynamic> exec) {
    final id = exec['request_id'] as String;
    _unacked[id] = exec;
    FlutterForegroundTask.sendDataToMain(exec);
    Timer(const Duration(seconds: 2), () {
      if (!_unacked.containsKey(id)) return;
      // A status read isn't worth popping Mimir onto his screen; let it time out.
      if (exec['tool'] == 'phone.status') {
        _unacked.remove(id);
        return;
      }
      // ignore: avoid_print
      print(
        '[SocketTask] main isolate silent; relaunching for ${exec['tool']}',
      );
      // '/bg': MainActivity goes straight behind his app; the engine just needs
      // to be alive, not on top of whatever he's doing.
      FlutterForegroundTask.launchApp('/bg');
      Timer(const Duration(seconds: 5), () {
        final pending = _unacked.remove(id);
        if (pending != null) FlutterForegroundTask.sendDataToMain(pending);
      });
    });
  }

  void sendJson(Map<String, dynamic> msg) {
    try {
      _channel?.sink.add(jsonEncode(msg));
    } catch (_) {}
  }
}
