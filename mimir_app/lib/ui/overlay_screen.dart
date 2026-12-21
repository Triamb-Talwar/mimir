import 'package:flutter/material.dart';
import 'package:flutter_overlay_window/flutter_overlay_window.dart';
import '../config.dart';

class OverlayScreen extends StatefulWidget {
  const OverlayScreen({super.key});

  @override
  State<OverlayScreen> createState() => _OverlayScreenState();
}

class _OverlayScreenState extends State<OverlayScreen> {
  String _pkg = '';
  String _reason = 'quota';
  int _dailyTotal = 0;
  int _quota = MimirConfig.defaultDailyQuota.inSeconds;

  @override
  void initState() {
    super.initState();
    FlutterOverlayWindow.overlayListener.listen((data) {
      if (data is Map) {
        setState(() {
          _pkg = data['pkg'] ?? '';
          _reason = data['reason'] ?? 'quota';
          _dailyTotal = data['daily_total'] ?? 0;
          _quota = data['quota'] ?? MimirConfig.defaultDailyQuota.inSeconds;
        });
      }
    });
  }

  String get _appName => MimirConfig.blocklist[_pkg] ?? _pkg.split('.').last;

  String get _headline => _reason == 'morning'
      ? 'MORNING LOCKDOWN.\nPUT THE PHONE DOWN.'
      : 'QUOTA HIT.\nGO STUDY.';

  String get _subtext {
    if (_reason == 'morning') {
      final now = DateTime.now();
      final minutesLeft =
          (MimirConfig.morningLockdownEnd - now.hour) * 60 - now.minute;
      return 'Unlocks in ~$minutesLeft min';
    }
    final now = DateTime.now();
    final minutesToMidnight = ((24 - now.hour - 1) * 60) + (60 - now.minute);
    return 'Resets in ${minutesToMidnight}min (midnight)\n$_appName blocked';
  }

  String _durationLabel(int seconds) {
    if (seconds < 60) return '${seconds}s';
    return '${seconds ~/ 60}m';
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: Colors.black,
      body: SafeArea(
        child: Center(
          child: Padding(
            padding: const EdgeInsets.all(32),
            child: Column(
              mainAxisAlignment: MainAxisAlignment.center,
              children: [
                Text(
                  _headline,
                  textAlign: TextAlign.center,
                  style: const TextStyle(
                    color: Colors.white,
                    fontSize: 32,
                    fontWeight: FontWeight.w900,
                    letterSpacing: 1.5,
                    height: 1.3,
                  ),
                ),
                const SizedBox(height: 32),
                Text(
                  _appName,
                  style: TextStyle(
                    color: Colors.red[400],
                    fontSize: 20,
                    fontWeight: FontWeight.bold,
                  ),
                ),
                const SizedBox(height: 16),
                Text(
                  _subtext,
                  textAlign: TextAlign.center,
                  style: TextStyle(
                    color: Colors.grey[400],
                    fontSize: 14,
                    height: 1.6,
                  ),
                ),
                const SizedBox(height: 48),
                LinearProgressIndicator(
                  value: _quota > 0
                      ? (_dailyTotal / _quota).clamp(0.0, 1.0)
                      : 1.0,
                  backgroundColor: Colors.grey[800],
                  color: Colors.red,
                  minHeight: 6,
                ),
                const SizedBox(height: 8),
                Text(
                  '${_durationLabel(_dailyTotal)} used of ${_durationLabel(_quota)} daily quota',
                  style: TextStyle(color: Colors.grey[600], fontSize: 12),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}
