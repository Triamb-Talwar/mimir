import 'package:flutter/material.dart';
import 'package:flutter_foreground_task/flutter_foreground_task.dart';
import 'package:flutter_overlay_window/flutter_overlay_window.dart';
import 'package:permission_handler/permission_handler.dart';
import 'package:shared_preferences/shared_preferences.dart';
import '../services/notification_triage_service.dart';
import '../services/phone_operator_service.dart';
import '../services/usage_access_service.dart';
import 'shell.dart';

class PermissionsScreen extends StatefulWidget {
  const PermissionsScreen({super.key});

  @override
  State<PermissionsScreen> createState() => _PermissionsScreenState();
}

class _PermissionsScreenState extends State<PermissionsScreen>
    with WidgetsBindingObserver {
  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) {
      setState(() {});
      _checkAllGranted();
    }
  }

  Future<void> _checkAllGranted() async {
    final notif = await Permission.notification.isGranted;
    final overlay = await FlutterOverlayWindow.isPermissionGranted();
    final accessibility = await _operatorAccessibilityEnabled();
    final battery = await FlutterForegroundTask.isIgnoringBatteryOptimizations;
    final notificationAccess = await NotificationTriageService.isEnabled();
    final usageAccess = await UsageAccessService.isEnabled();
    final operatorAccessibility = await _operatorAccessibilityEnabled();
    if (notif &&
        overlay &&
        accessibility &&
        battery &&
        notificationAccess &&
        usageAccess &&
        operatorAccessibility &&
        mounted) {
      await _finishSetup();
    }
  }

  Future<void> _finishSetup() async {
    final prefs = await SharedPreferences.getInstance();
    await prefs.setBool('permissions_done', true);
    if (!mounted) return;
    Navigator.of(
      context,
    ).pushReplacement(MaterialPageRoute(builder: (_) => const Shell()));
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: Colors.black,
      body: SafeArea(
        child: FutureBuilder<List<bool>>(
          future: _getPermStates(),
          builder: (context, snap) {
            if (!snap.hasData) {
              return const Center(child: CircularProgressIndicator());
            }
            final states = snap.data!;
            return Padding(
              padding: const EdgeInsets.all(24),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  const SizedBox(height: 24),
                  const Text(
                    'Setup Mimir',
                    style: TextStyle(
                      color: Colors.white,
                      fontSize: 28,
                      fontWeight: FontWeight.w900,
                    ),
                  ),
                  const SizedBox(height: 8),
                  Text(
                    'Grant these permissions so Mimir can do its job.',
                    style: TextStyle(color: Colors.grey[400], fontSize: 14),
                  ),
                  const SizedBox(height: 32),
                  _PermRow(
                    title: 'Notifications',
                    description: 'Required to show nudges from Mimir.',
                    granted: states[0],
                    onTap: () async {
                      await Permission.notification.request();
                      setState(() {});
                    },
                  ),
                  _PermRow(
                    title: 'Accessibility Service',
                    description: 'Lets Mimir see which app is open.',
                    granted: states[1],
                    onTap: () => PhoneOperatorService.run(
                      'phone.open_settings',
                      args: {'kind': 'accessibility'},
                    ),
                  ),
                  _PermRow(
                    title: 'Display Over Other Apps',
                    description: 'Required to show the block screen.',
                    granted: states[2],
                    onTap: () => FlutterOverlayWindow.requestPermission(),
                  ),
                  _PermRow(
                    title: 'Battery Optimization',
                    description: 'Keeps Mimir running in the background.',
                    granted: states[3],
                    onTap: () =>
                        FlutterForegroundTask.requestIgnoreBatteryOptimization(),
                  ),
                  _PermRow(
                    title: 'Notification Access',
                    description:
                        'Lets Mimir triage important alerts while blocked.',
                    granted: states[4],
                    onTap: () => NotificationTriageService.openSettings(),
                  ),
                  _PermRow(
                    title: 'Usage Access',
                    description:
                        'Fallback detection when accessibility events are flaky.',
                    granted: states[5],
                    onTap: () => UsageAccessService.openSettings(),
                  ),
                  _PermRow(
                    title: 'Operator Accessibility',
                    description:
                        'Lets voice/operator mode read and tap visible controls.',
                    granted: states[6],
                    onTap: () => PhoneOperatorService.run(
                      'phone.open_settings',
                      args: {'kind': 'accessibility'},
                    ),
                  ),
                  const Spacer(),
                  if (states.every((s) => s))
                    SizedBox(
                      width: double.infinity,
                      child: ElevatedButton(
                        style: ElevatedButton.styleFrom(
                          backgroundColor: Colors.white,
                          foregroundColor: Colors.black,
                          padding: const EdgeInsets.symmetric(vertical: 16),
                          shape: RoundedRectangleBorder(
                            borderRadius: BorderRadius.circular(8),
                          ),
                        ),
                        onPressed: _finishSetup,
                        child: const Text(
                          'Continue',
                          style: TextStyle(
                            fontWeight: FontWeight.bold,
                            fontSize: 16,
                          ),
                        ),
                      ),
                    ),
                ],
              ),
            );
          },
        ),
      ),
    );
  }

  Future<List<bool>> _getPermStates() async => [
    await Permission.notification.isGranted,
    await _operatorAccessibilityEnabled(),
    await FlutterOverlayWindow.isPermissionGranted(),
    await FlutterForegroundTask.isIgnoringBatteryOptimizations,
    await NotificationTriageService.isEnabled(),
    await UsageAccessService.isEnabled(),
    await _operatorAccessibilityEnabled(),
  ];

  Future<bool> _operatorAccessibilityEnabled() async {
    final result = await PhoneOperatorService.run('permission.status');
    return result['operator_accessibility'] == true;
  }
}

class _PermRow extends StatelessWidget {
  final String title;
  final String description;
  final bool granted;
  final VoidCallback onTap;

  const _PermRow({
    required this.title,
    required this.description,
    required this.granted,
    required this.onTap,
  });

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.only(bottom: 16),
      child: Row(
        children: [
          Icon(
            granted ? Icons.check_circle : Icons.radio_button_unchecked,
            color: granted ? Colors.green : Colors.grey,
            size: 24,
          ),
          const SizedBox(width: 16),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  title,
                  style: const TextStyle(
                    color: Colors.white,
                    fontWeight: FontWeight.bold,
                    fontSize: 15,
                  ),
                ),
                Text(
                  description,
                  style: TextStyle(color: Colors.grey[500], fontSize: 12),
                ),
              ],
            ),
          ),
          if (!granted)
            TextButton(
              onPressed: onTap,
              child: const Text(
                'Enable',
                style: TextStyle(color: Colors.white, fontSize: 13),
              ),
            ),
        ],
      ),
    );
  }
}
