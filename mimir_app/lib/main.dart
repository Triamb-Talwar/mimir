import 'package:flutter/material.dart';
import 'package:flutter_foreground_task/flutter_foreground_task.dart';
import 'package:flutter_overlay_window/flutter_overlay_window.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'config.dart';
import 'services/mimir_client.dart';
import 'services/notification_triage_service.dart';
import 'services/phone_operator_service.dart';
import 'services/usage_access_service.dart';
import 'services/voice_wake_service.dart';
import 'services/wake_word_service.dart';
import 'services/watcher_service.dart';
import 'ui/chat_screen.dart';
import 'ui/permissions_screen.dart';
import 'ui/shell.dart';
import 'ui/theme.dart';
import 'ui/overlay_screen.dart';

@pragma('vm:entry-point')
void overlayMain() {
  runApp(
    const MaterialApp(debugShowCheckedModeBanner: false, home: OverlayScreen()),
  );
}

void main() async {
  WidgetsFlutterBinding.ensureInitialized();
  // The native watcher reports check-ins and blocks to the Pi itself (it
  // survives the app being swiped; this isolate does not). It needs to know
  // where the Pi is and the token, and only Dart has the compiled values.
  final prefs = await SharedPreferences.getInstance();
  await prefs.setString(
    'mimir_base_urls',
    [
      MimirConfig.publicBaseUrl,
      ...MimirConfig.fallbackCompanionHosts.map(MimirConfig.apiBaseUrl),
    ].join(','),
  );
  await prefs.setString('mimir_token', MimirConfig.sharedToken);
  await prefs.remove(PhoneOperatorService.legacyLogKey); // ~700KB of old logs
  FlutterForegroundTask.initCommunicationPort();
  await WatcherService.init();
  await WatcherService.attachIfRunning();
  MimirClient.instance.setOperatorPromptHandler(_showOperatorPrompt);
  NotificationTriageService.start();
  VoiceWakeService.start(_openVoiceChat);
  WakeWordService.start(_openVoiceChat);
  runApp(const MimirApp());
}

final GlobalKey<NavigatorState> _navigatorKey = GlobalKey<NavigatorState>();
bool _voiceChatOpening = false;
bool _pendingVoiceChatOpen = false;

void _openVoiceChat() {
  final nav = _navigatorKey.currentState;
  if (nav == null) {
    _pendingVoiceChatOpen = true;
    return;
  }
  if (_voiceChatOpening) return;
  _voiceChatOpening = true;
  // Release the mic from the wake-word engine so the chat's speech-to-text
  // can use it; resume always-listening when the chat closes.
  WakeWordService.pause();
  nav
      .push(
        MaterialPageRoute(
          settings: const RouteSettings(name: 'mimir_voice_chat'),
          builder: (_) => const ChatScreen(startListening: true),
        ),
      )
      .whenComplete(() {
        _voiceChatOpening = false;
        WakeWordService.resume();
      });
}

void _openPendingVoiceChatIfNeeded() {
  if (!_pendingVoiceChatOpen) return;
  _pendingVoiceChatOpen = false;
  WidgetsBinding.instance.addPostFrameCallback((_) => _openVoiceChat());
}

Future<Map<String, dynamic>> _showOperatorPrompt(
  Map<String, dynamic> payload,
) async {
  final nav = _navigatorKey.currentState;
  final context = nav?.overlay?.context;
  if (context == null) {
    return {
      'response': '',
      'cancelled': true,
      'error': 'Mimir UI is not ready',
    };
  }

  final controller = TextEditingController(
    text: payload['default_response']?.toString() ?? '',
  );
  final prompt = payload['prompt']?.toString() ?? 'Mimir needs input';
  final placeholder = payload['placeholder']?.toString() ?? 'Type your answer';
  final kind = payload['kind']?.toString() ?? 'question';

  final response = await showDialog<String>(
    context: context,
    barrierDismissible: false,
    builder: (dialogContext) => AlertDialog(
      backgroundColor: const Color(0xFF101010),
      title: Text(
        kind == 'confirmation' ? 'Confirm for Mimir' : 'Mimir Needs Input',
        style: const TextStyle(color: Colors.white),
      ),
      content: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(prompt, style: const TextStyle(color: Colors.white70)),
          const SizedBox(height: 14),
          TextField(
            controller: controller,
            autofocus: true,
            style: const TextStyle(color: Colors.white),
            decoration: InputDecoration(
              hintText: placeholder,
              hintStyle: const TextStyle(color: Colors.white38),
              enabledBorder: const UnderlineInputBorder(
                borderSide: BorderSide(color: Colors.white24),
              ),
              focusedBorder: const UnderlineInputBorder(
                borderSide: BorderSide(color: Colors.white),
              ),
            ),
            onSubmitted: (value) => Navigator.pop(dialogContext, value),
          ),
        ],
      ),
      actions: [
        TextButton(
          onPressed: () => Navigator.pop(dialogContext, ''),
          child: const Text('Cancel'),
        ),
        TextButton(
          onPressed: () => Navigator.pop(dialogContext, controller.text),
          child: Text(kind == 'confirmation' ? 'Confirm' : 'Send'),
        ),
      ],
    ),
  );
  controller.dispose();

  return {
    'response': response ?? '',
    'cancelled': response == null || response.trim().isEmpty,
  };
}

class MimirApp extends StatelessWidget {
  const MimirApp({super.key});

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      navigatorKey: _navigatorKey,
      title: 'Mimir',
      debugShowCheckedModeBanner: false,
      theme: mimirTheme(),
      home: const _StartupRouter(),
    );
  }
}

class _StartupRouter extends StatefulWidget {
  const _StartupRouter();

  @override
  State<_StartupRouter> createState() => _StartupRouterState();
}

class _StartupRouterState extends State<_StartupRouter> {
  @override
  void initState() {
    super.initState();
    FlutterForegroundTask.addTaskDataCallback(_onTaskData);
    // Ask the service isolate for the current socket state — we may have
    // missed the connection_state broadcast if it connected before UI start.
    FlutterForegroundTask.sendDataToTask({'type': 'ws_state_query'});
    WidgetsBinding.instance.addPostFrameCallback((_) {
      _openPendingVoiceChatIfNeeded();
    });
  }

  void _onTaskData(Object data) {
    if (MimirClient.instance.handleTaskData(data)) return;
    if (data is! Map) return;
    final type = data['type'];
    if (type == 'show_overlay') {
      _showBlockerOverlay(Map<String, dynamic>.from(data));
    } else if (type == 'hide_overlay') {
      FlutterOverlayWindow.closeOverlay();
    } else if (type == 'voice_wake') {
      _openVoiceChat();
    }
  }

  Future<void> _showBlockerOverlay(Map<String, dynamic> data) async {
    final prefs = await SharedPreferences.getInstance();
    try {
      await PhoneOperatorService.run(
        'nav.home',
        confirmed: true,
        source: 'blocker',
      );
      if (!await FlutterOverlayWindow.isPermissionGranted()) {
        await prefs.setString('overlay_last_error', 'permission_missing');
        return;
      }
      await FlutterOverlayWindow.closeOverlay();
      await Future<void>.delayed(const Duration(milliseconds: 150));
      await FlutterOverlayWindow.showOverlay(
        height: WindowSize.fullCover,
        width: WindowSize.matchParent,
        flag: OverlayFlag.defaultFlag,
        overlayTitle: 'Mimir blocker',
        overlayContent: 'Blocked app interrupted',
      );
      await Future<void>.delayed(const Duration(milliseconds: 150));
      await FlutterOverlayWindow.shareData(data);
      Future<void>.delayed(const Duration(seconds: 4), () async {
        await FlutterOverlayWindow.closeOverlay();
      });
      await prefs.setString(
        'overlay_last_show',
        DateTime.now().toIso8601String(),
      );
      await prefs.remove('overlay_last_error');
    } catch (exc) {
      await prefs.setString('overlay_last_error', exc.toString());
    }
  }

  @override
  Widget build(BuildContext context) {
    return FutureBuilder<bool>(
      future: _needsPermissions(),
      builder: (context, snap) {
        if (!snap.hasData) {
          return const Scaffold(
            backgroundColor: Colors.black,
            body: Center(child: CircularProgressIndicator(color: Colors.white)),
          );
        }
        return snap.data! ? const PermissionsScreen() : const Shell();
      },
    );
  }

  Future<bool> _needsPermissions() async {
    final prefs = await SharedPreferences.getInstance();
    final setupDone = prefs.getBool('permissions_done') ?? false;
    final usageEnabled = await UsageAccessService.isEnabled();
    final notificationAccess = await NotificationTriageService.isEnabled();
    return !setupDone || !usageEnabled || !notificationAccess;
  }
}
