import 'dart:async';
import 'package:flutter/material.dart';
import 'package:flutter_foreground_task/flutter_foreground_task.dart';
import 'package:shared_preferences/shared_preferences.dart';
import '../config.dart';
import '../services/notification_triage_service.dart';
import '../services/policy_sync.dart';
import '../services/quota_tracker.dart';
import '../services/watcher_service.dart';
import '../services/mimir_client.dart';
import 'chat_screen.dart';
import 'notification_inbox_screen.dart';
import 'settings_screen.dart';
import 'state_screen.dart';
import 'todos_screen.dart';

class HomeScreen extends StatefulWidget {
  const HomeScreen({super.key});

  @override
  State<HomeScreen> createState() => _HomeScreenState();
}

class _HomeScreenState extends State<HomeScreen> with WidgetsBindingObserver {
  bool _watcherRunning = false;
  bool _companionHealthy = false;
  bool _pcHealthy = false;
  bool _loadingHealth = false;
  int _dailyQuotaSeconds = 1800;
  int _totalSecs = 0;
  Map<String, int> _todayStats = {};
  List<Map<String, dynamic>> _alerts = [];
  final List<String> _pcEvents = [];
  Timer? _refreshTimer;

  // Battery: this screen used to re-poll everything every 5s, including an HTTP
  // health check and a pc.status round trip, forever — even with the Windows
  // agent switched off, where every call was guaranteed to fail. Two changes:
  // a slower base tick, and an independent backoff for the PC probe so an
  // offline PC costs one call every few minutes instead of twelve a minute.
  static const Duration _baseTick = Duration(seconds: 15);
  static const Duration _pcMinBackoff = Duration(seconds: 15);
  static const Duration _pcMaxBackoff = Duration(minutes: 5);
  Duration _pcBackoff = _pcMinBackoff;
  DateTime _pcNextAttempt = DateTime.fromMillisecondsSinceEpoch(0);

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    MimirClient.instance.addConnectionListener(_onConnectionChanged);
    MimirClient.instance.addImportantAlertListener(_onImportantAlert);
    MimirClient.instance.addPcGameListener(_onPcGame);
    _load(probePc: true);
    _refreshTimer = Timer.periodic(_baseTick, (_) => _load());
  }

  @override
  void dispose() {
    _refreshTimer?.cancel();
    WidgetsBinding.instance.removeObserver(this);
    MimirClient.instance.removeConnectionListener(_onConnectionChanged);
    MimirClient.instance.removeImportantAlertListener(_onImportantAlert);
    MimirClient.instance.removePcGameListener(_onPcGame);
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) {
      WatcherService.attachIfRunning();
      _load(probePc: true);
    }
  }

  void _onConnectionChanged() {
    _load(probePc: true);
  }

  /// [probePc] gates the only genuinely remote call in here. Since the spine
  /// moved to the Pi the PC is optional -- it matters when Mimir is watching
  /// game time, and not otherwise -- so probing it on a timer spends battery
  /// on a machine that is usually asleep. It is probed when the screen is
  /// opened or resumed, and never on the periodic tick.
  Future<void> _load({bool probePc = false}) async {
    if (_loadingHealth) return;
    _loadingHealth = true;
    try {
      final prefs = await SharedPreferences.getInstance();
      await prefs.reload();
      final running = await FlutterForegroundTask.isRunningService;
      // Show this NOW. Everything below waits on the network, which on
      // mobile data can take 30s+ of timeouts; the screen used to say
      // "Stopped" all that time while the service was running.
      if (mounted) setState(() => _watcherRunning = running);
      final stats = <String, int>{};
      for (final pkg in MimirConfig.blocklist.keys) {
        final d = await QuotaTracker.getTotal(pkg);
        if (d.inSeconds > 0) stats[pkg] = d.inSeconds;
      }
      final total = await QuotaTracker.getAllBlocklistedTotal(
        MimirConfig.blocklist.keys.toList(),
      );
      // Usage and the limit are local reads: show them now too. They used to
      // wait behind the network checks below, so the screen opened at
      // "0 / 30 min" and only then jumped to the real numbers.
      if (mounted) {
        setState(() {
          _dailyQuotaSeconds = prefs.getInt('daily_quota_seconds') ?? 1800;
          _totalSecs = total.inSeconds;
          _todayStats = stats;
        });
      }
      // Pull the server's rules down opportunistically. Cheap, failure-silent,
      // and never on the enforcement path -- native code reads the cache.
      if (probePc) {
        await PolicySync.syncOnce();
      }
      final alerts = await NotificationTriageService.loadAlerts();
      final companionHealthy = await MimirClient.companionHealthy();
      // Keep the last known value between probes so backing off does not make
      // the indicator flap; only an actual probe changes it.
      var pcHealthy = _pcHealthy;
      if (!companionHealthy) {
        pcHealthy = false;
      } else if (probePc && !DateTime.now().isBefore(_pcNextAttempt)) {
        final pc = await MimirClient.runTool('pc.status', {});
        final pcResult = pc?['result'];
        pcHealthy =
            pc != null &&
            pc['ok'] == true &&
            pcResult is Map &&
            (pcResult['ok'] == true ||
                pcResult.containsKey('remaining_seconds') ||
                pcResult.containsKey('running_games'));
        // Reset the moment the PC answers; otherwise double the wait so a PC
        // that is simply switched off stops costing a call every tick.
        _pcBackoff = pcHealthy
            ? _pcMinBackoff
            : Duration(
                milliseconds: (_pcBackoff.inMilliseconds * 2).clamp(
                  _pcMinBackoff.inMilliseconds,
                  _pcMaxBackoff.inMilliseconds,
                ),
              );
        _pcNextAttempt = DateTime.now().add(_pcBackoff);
      }
      if (!mounted) {
        return;
      }
      setState(() {
        _watcherRunning = running;
        _companionHealthy = companionHealthy;
        _pcHealthy = pcHealthy;
        _dailyQuotaSeconds = prefs.getInt('daily_quota_seconds') ?? 1800;
        _totalSecs = total.inSeconds;
        _todayStats = stats;
        _alerts = alerts;
      });
    } finally {
      _loadingHealth = false;
    }
  }

  void _onImportantAlert(Map<String, dynamic> alert) async {
    await NotificationTriageService.saveAlert(alert);
    final alerts = await NotificationTriageService.loadAlerts();
    if (!mounted) return;
    setState(() {
      _alerts = alerts;
    });
  }

  void _onPcGame(Map<String, dynamic> event) {
    final payload = event['payload'] is Map
        ? event['payload'] as Map
        : <dynamic, dynamic>{};
    final games = (payload['games'] as List?)?.join(', ') ?? 'game';
    final label = event['event']?.toString() ?? 'pc_game';
    setState(() {
      _pcEvents.insert(0, '$label: $games');
      if (_pcEvents.length > 5) _pcEvents.removeLast();
    });
  }

  Future<void> _toggleWatcher() async {
    if (_watcherRunning) {
      await WatcherService.stop();
    } else {
      await WatcherService.start();
    }
    await _load();
  }

  String _durationLabel(int seconds) {
    if (seconds < 60) return '${seconds}s';
    return '${seconds ~/ 60}m';
  }

  @override
  Widget build(BuildContext context) {
    final totalSecs = _totalSecs;
    final quotaSecs = _dailyQuotaSeconds;
    final pct = quotaSecs > 0 ? (totalSecs / quotaSecs).clamp(0.0, 1.0) : 0.0;
    final allHealthy =
        _watcherRunning &&
        MimirClient.instance.connected &&
        _companionHealthy &&
        _pcHealthy;
    final healthText =
        'Watcher ${_watcherRunning ? "on" : "off"}, socket ${MimirClient.instance.connected ? "on" : "off"}, companion ${_companionHealthy ? "on" : "off"}, PC ${_pcHealthy ? "on" : "off"}';

    return Scaffold(
      backgroundColor: Colors.black,
      appBar: AppBar(
        backgroundColor: Colors.black,
        title: const Text(
          'Mimir',
          style: TextStyle(
            color: Colors.white,
            fontWeight: FontWeight.w900,
            fontSize: 22,
          ),
        ),
        actions: [
          IconButton(
            icon: const Icon(Icons.settings, color: Colors.white70),
            onPressed: () => Navigator.push(
              context,
              MaterialPageRoute(builder: (_) => const SettingsScreen()),
            ).then((_) => _load()),
          ),
          IconButton(
            icon: Icon(
              allHealthy ? Icons.check_circle : Icons.error_outline,
              color: allHealthy ? Colors.green : Colors.orange,
            ),
            tooltip: healthText,
            onPressed: () => ScaffoldMessenger.of(
              context,
            ).showSnackBar(SnackBar(content: Text(healthText))),
          ),
        ],
      ),
      body: RefreshIndicator(
        onRefresh: _load,
        child: ListView(
          padding: const EdgeInsets.all(20),
          children: [
            _SectionCard(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    mainAxisAlignment: MainAxisAlignment.spaceBetween,
                    children: [
                      const Text(
                        'Today',
                        style: TextStyle(
                          color: Colors.white,
                          fontSize: 18,
                          fontWeight: FontWeight.bold,
                        ),
                      ),
                      Text(
                        '${_durationLabel(totalSecs)} / ${_durationLabel(_dailyQuotaSeconds)}',
                        style: TextStyle(
                          color: pct >= 1.0 ? Colors.red : Colors.grey[400],
                          fontSize: 14,
                        ),
                      ),
                    ],
                  ),
                  const SizedBox(height: 12),
                  LinearProgressIndicator(
                    value: pct,
                    backgroundColor: Colors.grey[800],
                    color: pct >= 1.0 ? Colors.red : Colors.orange,
                    minHeight: 6,
                  ),
                  const SizedBox(height: 16),
                  ..._todayStats.entries.map(
                    (e) => Padding(
                      padding: const EdgeInsets.only(bottom: 8),
                      child: Row(
                        mainAxisAlignment: MainAxisAlignment.spaceBetween,
                        children: [
                          Text(
                            MimirConfig.blocklist[e.key] ??
                                e.key.split('.').last,
                            style: const TextStyle(
                              color: Colors.white70,
                              fontSize: 14,
                            ),
                          ),
                          Text(
                            '${e.value ~/ 60}m',
                            style: TextStyle(
                              color: Colors.grey[500],
                              fontSize: 14,
                            ),
                          ),
                        ],
                      ),
                    ),
                  ),
                ],
              ),
            ),
            const SizedBox(height: 16),
            if (_alerts.isNotEmpty) ...[
              _SectionCard(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Row(
                      mainAxisAlignment: MainAxisAlignment.spaceBetween,
                      children: [
                        const Text(
                          'Important Alerts',
                          style: TextStyle(
                            color: Colors.white,
                            fontSize: 16,
                            fontWeight: FontWeight.bold,
                          ),
                        ),
                        TextButton(
                          onPressed: () => Navigator.push(
                            context,
                            MaterialPageRoute(
                              builder: (_) => const NotificationInboxScreen(),
                            ),
                          ).then((_) => _load()),
                          child: const Text('Open'),
                        ),
                      ],
                    ),
                    const SizedBox(height: 8),
                    ..._alerts
                        .take(3)
                        .map(
                          (alert) => Padding(
                            padding: const EdgeInsets.only(bottom: 10),
                            child: Text(
                              alert['summary']?.toString() ?? 'Important alert',
                              style: const TextStyle(
                                color: Colors.white70,
                                fontSize: 14,
                                height: 1.35,
                              ),
                            ),
                          ),
                        ),
                  ],
                ),
              ),
              const SizedBox(height: 16),
            ],
            if (_pcEvents.isNotEmpty) ...[
              _SectionCard(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    const Text(
                      'PC Games',
                      style: TextStyle(
                        color: Colors.white,
                        fontSize: 16,
                        fontWeight: FontWeight.bold,
                      ),
                    ),
                    const SizedBox(height: 8),
                    ..._pcEvents.map(
                      (event) => Padding(
                        padding: const EdgeInsets.only(bottom: 8),
                        child: Text(
                          event,
                          style: TextStyle(
                            color: Colors.grey[400],
                            fontSize: 13,
                          ),
                        ),
                      ),
                    ),
                  ],
                ),
              ),
              const SizedBox(height: 16),
            ],
            _SectionCard(
              child: Row(
                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                children: [
                  Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      const Text(
                        'Watcher',
                        style: TextStyle(
                          color: Colors.white,
                          fontSize: 16,
                          fontWeight: FontWeight.bold,
                        ),
                      ),
                      Text(
                        _watcherRunning ? 'Active' : 'Stopped',
                        style: TextStyle(
                          color: _watcherRunning ? Colors.green : Colors.grey,
                          fontSize: 13,
                        ),
                      ),
                    ],
                  ),
                  Switch(
                    value: _watcherRunning,
                    onChanged: (_) => _toggleWatcher(),
                    activeThumbColor: Colors.white,
                  ),
                ],
              ),
            ),
            const SizedBox(height: 16),
            _SectionCard(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  const Text(
                    'Daily Quota',
                    style: TextStyle(
                      color: Colors.white,
                      fontSize: 16,
                      fontWeight: FontWeight.bold,
                    ),
                  ),
                  const SizedBox(height: 12),
                  // Read-only on purpose: a slider here was the easiest bypass
                  // there was. Limits change through Mimir, where it's
                  // reasoned about and logged.
                  Text(
                    '${_durationLabel(_dailyQuotaSeconds)} a day. Ask Mimir to change it.',
                    style: const TextStyle(color: Colors.white70, fontSize: 14),
                  ),
                ],
              ),
            ),
            const SizedBox(height: 24),
            SizedBox(
              width: double.infinity,
              child: ElevatedButton.icon(
                style: ElevatedButton.styleFrom(
                  backgroundColor: Colors.grey[900],
                  foregroundColor: Colors.white,
                  padding: const EdgeInsets.symmetric(vertical: 16),
                  shape: RoundedRectangleBorder(
                    borderRadius: BorderRadius.circular(8),
                  ),
                ),
                icon: const Icon(Icons.chat_bubble_outline),
                label: const Text(
                  'Talk to Mimir',
                  style: TextStyle(fontWeight: FontWeight.bold, fontSize: 16),
                ),
                onPressed: () => Navigator.push(
                  context,
                  MaterialPageRoute(builder: (_) => const ChatScreen()),
                ),
              ),
            ),
            const SizedBox(height: 12),
            SizedBox(
              width: double.infinity,
              child: OutlinedButton.icon(
                style: OutlinedButton.styleFrom(
                  foregroundColor: Colors.white,
                  side: BorderSide(color: Colors.grey[800]!),
                  padding: const EdgeInsets.symmetric(vertical: 16),
                  shape: RoundedRectangleBorder(
                    borderRadius: BorderRadius.circular(8),
                  ),
                ),
                icon: const Icon(Icons.checklist),
                label: const Text(
                  'Todos & Reminders',
                  style: TextStyle(fontWeight: FontWeight.bold, fontSize: 16),
                ),
                onPressed: () => Navigator.push(
                  context,
                  MaterialPageRoute(builder: (_) => const TodosScreen()),
                ),
              ),
            ),
            const SizedBox(height: 12),
            SizedBox(
              width: double.infinity,
              child: OutlinedButton.icon(
                style: OutlinedButton.styleFrom(
                  foregroundColor: Colors.white,
                  side: BorderSide(color: Colors.grey[800]!),
                  padding: const EdgeInsets.symmetric(vertical: 16),
                  shape: RoundedRectangleBorder(
                    borderRadius: BorderRadius.circular(8),
                  ),
                ),
                icon: const Icon(Icons.storage_outlined),
                label: const Text(
                  'Mimir State',
                  style: TextStyle(fontWeight: FontWeight.bold, fontSize: 16),
                ),
                onPressed: () => Navigator.push(
                  context,
                  MaterialPageRoute(builder: (_) => const StateScreen()),
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }
}

class _SectionCard extends StatelessWidget {
  final Widget child;
  const _SectionCard({required this.child});

  @override
  Widget build(BuildContext context) {
    return Container(
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: Colors.grey[900],
        borderRadius: BorderRadius.circular(12),
      ),
      child: child,
    );
  }
}
