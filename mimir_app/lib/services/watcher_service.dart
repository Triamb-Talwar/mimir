import 'package:flutter_foreground_task/flutter_foreground_task.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'socket_task.dart';

// This used to be a second blocker: a 5s Dart tick that read the foreground
// app (via its own 5s usage-stats poll and the Flutter accessibility stream)
// and enforced the same limits as the native watcher. It never asked the Pi,
// so it ignored exceptions Mimir granted, and it raced the native watcher to
// the block (docs/RCA_PHONE_TEST_2026-10-24.md). It also woke the CPU and
// rewrote SharedPreferences every 5 seconds, all day.
//
// MimirAccessibilityService is now the ONLY counter and enforcer. This
// foreground service just holds the live WebSocket to the Pi (phone tools,
// in-app chat): no tick, no timers, no blocking.

@pragma('vm:entry-point')
void startCallback() {
  FlutterForegroundTask.setTaskHandler(WatcherTaskHandler());
}

class WatcherTaskHandler extends TaskHandler {
  final SocketTask _socket = SocketTask();

  static const _lastStopKey = 'watcher_last_stop';
  static const _slipLogKey = 'watcher_slip_log';

  @override
  Future<void> onStart(DateTime timestamp, TaskStarter starter) async {
    // ignore: avoid_print
    print('[Watcher] onStart ${timestamp.toIso8601String()}');
    // Never let socket setup take the service down.
    _socket.start().catchError((Object exc) {
      // ignore: avoid_print
      print('[Watcher] socket start failed: $exc');
    });
  }

  @override
  void onReceiveData(Object data) {
    if (data is Map) _socket.onMainData(data);
  }

  // Required by TaskHandler; never called (eventAction is nothing()).
  @override
  void onRepeatEvent(DateTime timestamp) {}

  @override
  Future<void> onDestroy(DateTime timestamp, bool isTimeout) async {
    _socket.stop();
    final prefs = await SharedPreferences.getInstance();
    final event =
        '${timestamp.toIso8601String()}|${isTimeout ? 'timeout' : 'destroyed'}';
    await prefs.setString(_lastStopKey, event);
    final log = prefs.getStringList(_slipLogKey) ?? [];
    await prefs.setStringList(_slipLogKey, [event, ...log].take(100).toList());
  }

  @override
  void onNotificationButtonPressed(String id) {
    if (id == 'talk_to_mimir') {
      FlutterForegroundTask.sendDataToMain({'type': 'voice_wake'});
    }
  }
}

class WatcherService {
  static Future<void> init() async {
    FlutterForegroundTask.init(
      androidNotificationOptions: AndroidNotificationOptions(
        channelId: 'mimir_watcher',
        channelName: 'Mimir',
        channelDescription: 'Keeps Mimir connected',
        onlyAlertOnce: true,
        priority: NotificationPriority.LOW,
      ),
      iosNotificationOptions: const IOSNotificationOptions(),
      foregroundTaskOptions: ForegroundTaskOptions(
        // No periodic wake-ups: the socket keeps its own heartbeat.
        eventAction: ForegroundTaskEventAction.nothing(),
        autoRunOnBoot: true,
        // A self-update kills the app; without this the Pi loses the phone
        // until he opens Mimir by hand.
        autoRunOnMyPackageReplaced: true,
        // The plugin defaults to a wake lock that kept the CPU awake ~12h a
        // day. The socket doesn't need it: the Pi's pings wake the phone.
        allowWakeLock: false,
        allowWifiLock: false,
      ),
    );
  }

  static Future<bool> start() async {
    if (await FlutterForegroundTask.isRunningService) return true;
    final prefs = await SharedPreferences.getInstance();
    await prefs.setBool('watcher_manual_pause', false);
    final result = await FlutterForegroundTask.startService(
      notificationTitle: 'Mimir',
      notificationText: 'Connected',
      notificationButtons: const [
        NotificationButton(id: 'talk_to_mimir', text: 'Talk to Mimir'),
      ],
      callback: startCallback,
    );
    return result is ServiceRequestSuccess;
  }

  static Future<void> stop() async {
    final prefs = await SharedPreferences.getInstance();
    await prefs.setBool('watcher_manual_pause', true);
    await FlutterForegroundTask.stopService();
  }

  /// Start the service on app launch unless he deliberately paused it.
  static Future<void> attachIfRunning() async {
    if (await FlutterForegroundTask.isRunningService) return;
    final prefs = await SharedPreferences.getInstance();
    if (!(prefs.getBool('watcher_manual_pause') ?? false)) await start();
  }

  static Future<Map<String, dynamic>> health() async {
    final prefs = await SharedPreferences.getInstance();
    await prefs.reload();
    return {
      'running': await FlutterForegroundTask.isRunningService,
      'last_stop': prefs.getString('watcher_last_stop'),
      'slips': prefs.getStringList('watcher_slip_log') ?? [],
    };
  }
}
