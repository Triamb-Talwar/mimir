import 'package:flutter/material.dart';

import '../services/mimir_client.dart';

class TodosScreen extends StatefulWidget {
  const TodosScreen({super.key});

  @override
  State<TodosScreen> createState() => _TodosScreenState();
}

class _TodosScreenState extends State<TodosScreen> {
  Map<String, dynamic>? _state;
  final _todoCtrl = TextEditingController();
  final _reminderCtrl = TextEditingController();

  @override
  void initState() {
    super.initState();
    _load();
  }

  @override
  void dispose() {
    _todoCtrl.dispose();
    _reminderCtrl.dispose();
    super.dispose();
  }

  Future<void> _load() async {
    final state = await MimirClient.fetchState();
    if (!mounted) return;
    setState(() => _state = state);
  }

  Future<void> _addTodo() async {
    final text = _todoCtrl.text.trim();
    if (text.isEmpty) return;
    await MimirClient.createTodo(text);
    _todoCtrl.clear();
    await _load();
  }

  Future<void> _addReminder() async {
    final text = _reminderCtrl.text.trim();
    if (text.isEmpty) return;
    await MimirClient.createReminder(text);
    _reminderCtrl.clear();
    await _load();
  }

  @override
  Widget build(BuildContext context) {
    final todos = (_state?['todos'] as List? ?? [])
        .where((todo) => todo is Map && todo['done'] != true)
        .cast<Map>()
        .toList();
    final reminders = (_state?['reminders'] as List? ?? []).cast<dynamic>();

    return Scaffold(
      backgroundColor: Colors.black,
      appBar: AppBar(
        backgroundColor: Colors.black,
        title: const Text(
          'Todos',
          style: TextStyle(color: Colors.white, fontWeight: FontWeight.w900),
        ),
      ),
      body: RefreshIndicator(
        onRefresh: _load,
        child: ListView(
          padding: const EdgeInsets.all(20),
          children: [
            _Composer(
              controller: _todoCtrl,
              hint: 'Add todo',
              onSubmit: _addTodo,
            ),
            const SizedBox(height: 16),
            ...todos.map(
              (todo) => CheckboxListTile(
                value: false,
                onChanged: (_) async {
                  await MimirClient.completeTodo(todo['id'].toString());
                  await _load();
                },
                title: Text(
                  todo['text']?.toString() ?? '',
                  style: const TextStyle(color: Colors.white),
                ),
                controlAffinity: ListTileControlAffinity.leading,
                contentPadding: EdgeInsets.zero,
              ),
            ),
            const SizedBox(height: 24),
            _Composer(
              controller: _reminderCtrl,
              hint: 'Add reminder',
              onSubmit: _addReminder,
            ),
            const SizedBox(height: 16),
            ...reminders.map(
              (reminder) => ListTile(
                contentPadding: EdgeInsets.zero,
                title: Text(
                  reminder is Map
                      ? reminder['text']?.toString() ?? ''
                      : reminder.toString(),
                  style: const TextStyle(color: Colors.white70),
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }
}

class _Composer extends StatelessWidget {
  final TextEditingController controller;
  final String hint;
  final VoidCallback onSubmit;

  const _Composer({
    required this.controller,
    required this.hint,
    required this.onSubmit,
  });

  @override
  Widget build(BuildContext context) {
    return TextField(
      controller: controller,
      style: const TextStyle(color: Colors.white),
      decoration: InputDecoration(
        hintText: hint,
        hintStyle: TextStyle(color: Colors.grey[600]),
        suffixIcon: IconButton(
          icon: const Icon(Icons.add, color: Colors.white70),
          onPressed: onSubmit,
        ),
        filled: true,
        fillColor: Colors.grey[900],
        border: OutlineInputBorder(
          borderRadius: BorderRadius.circular(8),
          borderSide: BorderSide.none,
        ),
      ),
      onSubmitted: (_) => onSubmit(),
    );
  }
}
