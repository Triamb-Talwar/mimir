import 'package:flutter/material.dart';

import '../services/mimir_client.dart';
import '../services/phone_operator_service.dart';
import '../services/watcher_service.dart';

class StateScreen extends StatefulWidget {
  const StateScreen({super.key});

  @override
  State<StateScreen> createState() => _StateScreenState();
}

class _StateScreenState extends State<StateScreen> {
  Map<String, dynamic>? _state;
  Map<String, dynamic>? _watcher;
  Map<String, dynamic>? _operator;
  bool _loading = true;

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    final state = await MimirClient.fetchState();
    final watcher = await WatcherService.health();
    final operator = await PhoneOperatorService.run('phone.status');
    if (!mounted) return;
    setState(() {
      _state = state;
      _watcher = watcher;
      _operator = operator;
      _loading = false;
    });
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: Colors.black,
      appBar: AppBar(
        backgroundColor: Colors.black,
        title: const Text(
          'Mimir State',
          style: TextStyle(color: Colors.white, fontWeight: FontWeight.w900),
        ),
      ),
      body: RefreshIndicator(
        onRefresh: _load,
        child: _loading
            ? const Center(
                child: CircularProgressIndicator(color: Colors.white),
              )
            : ListView(
                padding: const EdgeInsets.all(20),
                children: [
                  _StateSection(
                    title: 'Watcher Health',
                    items: (_watcher ?? {}).entries
                        .map((entry) => '${entry.key}: ${entry.value}')
                        .toList(),
                  ),
                  _StateSection(
                    title: 'Phone Operator',
                    items: (_operator ?? {}).entries
                        .map((entry) => '${entry.key}: ${entry.value}')
                        .toList(),
                  ),
                  if (_state == null)
                    Text(
                      'Companion offline.',
                      style: TextStyle(color: Colors.grey[400]),
                    )
                  else ...[
                    _StateSection(
                      title: 'Todos',
                      items: (_state!['todos'] as List? ?? [])
                          .map(
                            (todo) => todo is Map
                                ? todo['text']?.toString() ?? ''
                                : todo.toString(),
                          )
                          .where((text) => text.isNotEmpty)
                          .toList(),
                    ),
                    _StateSection(
                      title: 'Reminders',
                      items: (_state!['reminders'] as List? ?? [])
                          .map(
                            (reminder) => reminder is Map
                                ? reminder['text']?.toString() ?? ''
                                : reminder.toString(),
                          )
                          .where((text) => text.isNotEmpty)
                          .toList(),
                    ),
                    _StateSection(
                      title: 'Goals',
                      items:
                          (((_state!['memory'] as Map?)?['goals'] as List?) ??
                                  [])
                              .map((item) => item.toString())
                              .toList(),
                    ),
                    _StateSection(
                      title: 'Rules',
                      items:
                          (((_state!['memory'] as Map?)?['rules'] as List?) ??
                                  [])
                              .map((item) => item.toString())
                              .toList(),
                    ),
                    _StateSection(
                      title: 'Game Policy',
                      items: ((_state!['game_policy'] as Map?) ?? {}).entries
                          .map((entry) => '${entry.key}: ${entry.value}')
                          .toList(),
                    ),
                  ],
                ],
              ),
      ),
    );
  }
}

class _StateSection extends StatelessWidget {
  final String title;
  final List<String> items;

  const _StateSection({required this.title, required this.items});

  @override
  Widget build(BuildContext context) {
    return Container(
      margin: const EdgeInsets.only(bottom: 16),
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: Colors.grey[900],
        borderRadius: BorderRadius.circular(8),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            title,
            style: const TextStyle(
              color: Colors.white,
              fontSize: 16,
              fontWeight: FontWeight.bold,
            ),
          ),
          const SizedBox(height: 10),
          if (items.isEmpty)
            Text('Empty', style: TextStyle(color: Colors.grey[600]))
          else
            ...items.map(
              (item) => Padding(
                padding: const EdgeInsets.only(bottom: 8),
                child: Text(
                  item,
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
    );
  }
}
