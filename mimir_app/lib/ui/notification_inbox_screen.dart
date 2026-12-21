import 'package:flutter/material.dart';

import '../services/notification_triage_service.dart';

class NotificationInboxScreen extends StatefulWidget {
  const NotificationInboxScreen({super.key});

  @override
  State<NotificationInboxScreen> createState() =>
      _NotificationInboxScreenState();
}

class _NotificationInboxScreenState extends State<NotificationInboxScreen> {
  List<Map<String, dynamic>> _alerts = [];

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    final alerts = await NotificationTriageService.loadAlerts();
    if (!mounted) return;
    setState(() => _alerts = alerts);
  }

  Future<void> _clear() async {
    await NotificationTriageService.clearAlerts();
    await _load();
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: Colors.black,
      appBar: AppBar(
        backgroundColor: Colors.black,
        title: const Text(
          'Important Alerts',
          style: TextStyle(color: Colors.white, fontWeight: FontWeight.w900),
        ),
        actions: [TextButton(onPressed: _clear, child: const Text('Clear'))],
      ),
      body: RefreshIndicator(
        onRefresh: _load,
        child: ListView.builder(
          padding: const EdgeInsets.all(20),
          itemCount: _alerts.isEmpty ? 1 : _alerts.length,
          itemBuilder: (_, i) {
            if (_alerts.isEmpty) {
              return Text('Empty', style: TextStyle(color: Colors.grey[500]));
            }
            final alert = _alerts[i];
            return Container(
              margin: const EdgeInsets.only(bottom: 12),
              padding: const EdgeInsets.all(16),
              decoration: BoxDecoration(
                color: Colors.grey[900],
                borderRadius: BorderRadius.circular(8),
              ),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    alert['summary']?.toString() ?? 'Important alert',
                    style: const TextStyle(
                      color: Colors.white,
                      fontSize: 15,
                      fontWeight: FontWeight.bold,
                    ),
                  ),
                  const SizedBox(height: 8),
                  Text(
                    '${alert['classification'] ?? ''} • ${alert['reason'] ?? ''}',
                    style: TextStyle(color: Colors.grey[500], fontSize: 12),
                  ),
                ],
              ),
            );
          },
        ),
      ),
    );
  }
}
