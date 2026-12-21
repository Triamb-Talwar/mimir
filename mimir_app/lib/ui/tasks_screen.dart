import 'package:flutter/material.dart';

import '../services/board.dart';
import '../services/mimir_client.dart';
import 'make_screen.dart';
import 'shell.dart';
import 'theme.dart';

const _statusWord = {
  'needs_input': 'Needs you',
  'ready': 'Ready for review',
  'working': 'Working',
  'stopped': 'Stopped',
  'done': 'Done',
};

const _starters = [
  'Check every device and tell me what is on',
  'Draw my week as a chart',
  'Plan tomorrow: calendar, todos, follow-ups',
];

/// Every job Mimir is doing, sorted by what needs him first.
class TasksScreen extends StatelessWidget {
  const TasksScreen({super.key});

  @override
  Widget build(BuildContext context) {
    final board = Board.instance;
    return ListenableBuilder(
      listenable: board,
      builder: (context, _) {
        final tasks = board.tasks;
        final groups = {
          'Needs you': tasks
              .where(
                (t) => t['status'] == 'needs_input' || t['status'] == 'ready',
              )
              .toList(),
          'Working': tasks.where((t) => t['status'] == 'working').toList(),
          'Done': tasks
              .where((t) => t['status'] == 'done' || t['status'] == 'stopped')
              .toList(),
        };
        return RefreshIndicator(
          color: Mc.text,
          backgroundColor: Mc.raised,
          onRefresh: board.refresh,
          child: ListView(
            padding: const EdgeInsets.only(bottom: 32),
            children: [
              if (board.error != null) _Offline(board.error!),
              if (tasks.isEmpty && !board.loading) const _Empty(),
              for (final g in groups.entries)
                if (g.value.isNotEmpty) ...[
                  Padding(
                    padding: const EdgeInsets.fromLTRB(24, 28, 24, 8),
                    child: Text(
                      '${g.key} · ${g.value.length}',
                      style: Theme.of(context).textTheme.labelMedium,
                    ),
                  ),
                  for (final t in g.value) _TaskRow(t),
                ],
            ],
          ),
        );
      },
    );
  }
}

class _Offline extends StatelessWidget {
  const _Offline(this.text);
  final String text;
  @override
  Widget build(BuildContext context) => Container(
    margin: const EdgeInsets.fromLTRB(16, 12, 16, 0),
    padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 12),
    decoration: BoxDecoration(
      color: Mc.needs.withValues(alpha: 0.12),
      border: Border.all(color: Mc.needs.withValues(alpha: 0.35)),
      borderRadius: BorderRadius.circular(Mc.r),
    ),
    child: Row(
      children: [
        const Icon(Icons.cloud_off_rounded, size: 18, color: Mc.needs),
        const SizedBox(width: 10),
        Expanded(
          child: Text(
            '$text. Pull down to retry.',
            style: const TextStyle(color: Mc.text),
          ),
        ),
      ],
    ),
  );
}

class _Empty extends StatelessWidget {
  const _Empty();
  @override
  Widget build(BuildContext context) {
    final tt = Theme.of(context).textTheme;
    return Padding(
      padding: const EdgeInsets.fromLTRB(24, 56, 24, 0),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text('Nothing on the go', style: tt.headlineSmall),
          const SizedBox(height: 8),
          Text(
            'Give Mimir a job. Anything with a few steps shows up here with its plan, and asks you only when it has to.',
            style: tt.bodyMedium,
          ),
          const SizedBox(height: 24),
          for (final s in _starters)
            Padding(
              padding: const EdgeInsets.only(bottom: 10),
              child: OutlinedButton(
                style: OutlinedButton.styleFrom(
                  alignment: Alignment.centerLeft,
                  padding: const EdgeInsets.all(16),
                ),
                onPressed: () {
                  MimirClient.instance.sendChat(s);
                  ScaffoldMessenger.of(context).showSnackBar(
                    const SnackBar(
                      content: Text('On it. The task will appear here.'),
                    ),
                  );
                },
                child: Text(s, style: const TextStyle(fontSize: 15)),
              ),
            ),
        ],
      ),
    );
  }
}

class _TaskRow extends StatelessWidget {
  const _TaskRow(this.t);
  final Map<String, dynamic> t;

  @override
  Widget build(BuildContext context) {
    final status = '${t['status']}';
    final need = '${t['question'] ?? ''}';
    final line = need.isNotEmpty ? need : '${t['summary'] ?? t['brief'] ?? ''}';
    return InkWell(
      onTap: () => Navigator.push(
        context,
        MaterialPageRoute(builder: (_) => TaskDetail(id: '${t['id']}')),
      ),
      child: Padding(
        padding: const EdgeInsets.fromLTRB(24, 14, 20, 14),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Padding(
              padding: const EdgeInsets.only(top: 2),
              child: StatusMark(status),
            ),
            const SizedBox(width: 16),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    '${t['title']}',
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: Theme.of(context).textTheme.titleMedium,
                  ),
                  const SizedBox(height: 4),
                  Text.rich(
                    TextSpan(
                      children: [
                        TextSpan(
                          text: _statusWord[status] ?? status,
                          style: TextStyle(color: StatusMark.color(status)),
                        ),
                        if (line.isNotEmpty) TextSpan(text: '  ·  $line'),
                      ],
                    ),
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: Theme.of(context).textTheme.bodyMedium,
                  ),
                ],
              ),
            ),
            const SizedBox(width: 12),
            Text(
              ago(t['updated'] as num?),
              style: Theme.of(context).textTheme.labelMedium,
            ),
          ],
        ),
      ),
    );
  }
}

/// One task: brief, the plan as a timeline with one-line results, what it needs, a reply box.
class TaskDetail extends StatefulWidget {
  const TaskDetail({super.key, required this.id});
  final String id;
  @override
  State<TaskDetail> createState() => _TaskDetailState();
}

class _TaskDetailState extends State<TaskDetail> {
  bool _showDone = false;
  final _reply = TextEditingController();

  @override
  void dispose() {
    _reply.dispose();
    super.dispose();
  }

  void _send(Map<String, dynamic> t, String text) {
    if (text.trim().isEmpty) return;
    // Each task is its own brain thread; the prefix tells Mimir which one.
    MimirClient.instance.sendChat(
      '[task ${t['id']}: ${t['title']}] $text',
      sessionId: 'task-${t['id']}',
    );
    _reply.clear();
    FocusScope.of(context).unfocus();
    ScaffoldMessenger.of(context).showSnackBar(
      const SnackBar(content: Text('Sent. Mimir picks it up from here.')),
    );
  }

  @override
  Widget build(BuildContext context) {
    final tt = Theme.of(context).textTheme;
    return ListenableBuilder(
      listenable: Board.instance,
      builder: (context, _) {
        final t = Board.instance.tasks.firstWhere(
          (x) => '${x['id']}' == widget.id,
          orElse: () => {},
        );
        if (t.isEmpty) {
          return const Scaffold(
            body: Center(child: Text('This task is gone.')),
          );
        }
        final status = '${t['status']}';
        final steps = ((t['steps'] as List?) ?? [])
            .map((e) => Map<String, dynamic>.from(e as Map))
            .toList();
        final done = steps.where((s) => s['status'] == 'done').toList();
        final rest = steps.where((s) => s['status'] != 'done').toList();
        final shown = [if (_showDone || rest.isEmpty) ...done, ...rest];
        final files = ((t['files'] as List?) ?? [])
            .map((e) => Map<String, dynamic>.from(e as Map))
            .toList();
        final question = '${t['question'] ?? ''}';
        return Scaffold(
          appBar: AppBar(title: Text('${t['channel'] ?? ''}')),
          body: ListView(
            padding: const EdgeInsets.fromLTRB(24, 4, 24, 32),
            children: [
              Text('${t['title']}', style: tt.headlineSmall),
              if ('${t['brief']}'.isNotEmpty) ...[
                const SizedBox(height: 10),
                Text(
                  '${t['brief']}',
                  style: tt.bodyLarge?.copyWith(color: Mc.muted),
                ),
              ],
              const SizedBox(height: 12),
              Text.rich(
                TextSpan(
                  children: [
                    TextSpan(
                      text: _statusWord[status] ?? status,
                      style: TextStyle(color: StatusMark.color(status)),
                    ),
                    TextSpan(
                      text: '  ·  updated ${ago(t['updated'] as num?)} ago',
                    ),
                  ],
                ),
                style: tt.labelMedium,
              ),
              const SizedBox(height: 24),
              Container(
                padding: const EdgeInsets.fromLTRB(18, 10, 18, 14),
                decoration: BoxDecoration(
                  color: Mc.surface,
                  border: Border.all(color: Mc.line),
                  borderRadius: BorderRadius.circular(Mc.r),
                ),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    if (done.isNotEmpty && rest.isNotEmpty)
                      TextButton.icon(
                        style: TextButton.styleFrom(
                          foregroundColor: Mc.muted,
                          padding: EdgeInsets.zero,
                        ),
                        onPressed: () => setState(() => _showDone = !_showDone),
                        icon: Icon(
                          _showDone
                              ? Icons.expand_more_rounded
                              : Icons.chevron_right_rounded,
                          size: 20,
                        ),
                        label: Text(
                          _showDone
                              ? 'Hide steps'
                              : '${done.length} earlier steps',
                        ),
                      ),
                    for (var i = 0; i < shown.length; i++)
                      _StepTile(
                        shown[i],
                        last: i == shown.length - 1 && question.isEmpty,
                      ),
                    if (question.isNotEmpty) _NeedsYou(question),
                    if ('${t['summary'] ?? ''}'.isNotEmpty)
                      Padding(
                        padding: const EdgeInsets.only(top: 14),
                        child: Text('${t['summary']}', style: tt.bodyLarge),
                      ),
                    if (files.isNotEmpty) const SizedBox(height: 12),
                    for (final f in files)
                      Padding(
                        padding: const EdgeInsets.only(top: 8),
                        child: OutlinedButton.icon(
                          icon: const Icon(
                            Icons.description_outlined,
                            size: 18,
                          ),
                          label: Text(
                            '${f['name']}'.isEmpty
                                ? '${f['path']}'.split('/').last
                                : '${f['name']}',
                            overflow: TextOverflow.ellipsis,
                          ),
                          onPressed: '${f['path']}'.isEmpty
                              ? null
                              : () => Navigator.push(
                                  context,
                                  MaterialPageRoute(
                                    builder: (_) =>
                                        FileViewer(path: '${f['path']}'),
                                  ),
                                ),
                        ),
                      ),
                  ],
                ),
              ),
              if (status == 'needs_input' || status == 'ready') ...[
                const SizedBox(height: 20),
                Row(
                  children: [
                    Expanded(
                      child: FilledButton(
                        onPressed: () => _send(t, 'Yes, go ahead.'),
                        child: const Text('Go ahead'),
                      ),
                    ),
                    const SizedBox(width: 10),
                    Expanded(
                      child: OutlinedButton(
                        onPressed: () => _send(t, 'Stop this task.'),
                        child: const Text('Stop'),
                      ),
                    ),
                  ],
                ),
              ],
            ],
          ),
          bottomNavigationBar: SafeArea(
            child: Padding(
              padding: EdgeInsets.fromLTRB(
                16,
                8,
                16,
                12 + MediaQuery.of(context).viewInsets.bottom,
              ),
              child: TextField(
                controller: _reply,
                textInputAction: TextInputAction.send,
                onSubmitted: (v) => _send(t, v),
                decoration: InputDecoration(
                  hintText: 'Reply to this task',
                  suffixIcon: IconButton(
                    tooltip: 'Send',
                    icon: const Icon(Icons.arrow_upward_rounded),
                    onPressed: () => _send(t, _reply.text),
                  ),
                ),
              ),
            ),
          ),
        );
      },
    );
  }
}

class _NeedsYou extends StatelessWidget {
  const _NeedsYou(this.question);
  final String question;
  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.only(top: 8),
    child: Row(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        const Padding(
          padding: EdgeInsets.only(top: 2),
          child: StatusMark('needs_input', size: 18),
        ),
        const SizedBox(width: 14),
        Expanded(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              const Text(
                'Needs you',
                style: TextStyle(color: Mc.needs, fontSize: 13),
              ),
              const SizedBox(height: 2),
              Text(question, style: Theme.of(context).textTheme.bodyLarge),
            ],
          ),
        ),
      ],
    ),
  );
}

class _StepTile extends StatelessWidget {
  const _StepTile(this.s, {required this.last});
  final Map<String, dynamic> s;
  final bool last;

  @override
  Widget build(BuildContext context) {
    final st = '${s['status']}';
    return IntrinsicHeight(
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Column(
            children: [
              const SizedBox(height: 12),
              StatusMark(st, size: 18),
              if (!last)
                Expanded(
                  child: Container(
                    width: 1.5,
                    margin: const EdgeInsets.only(top: 6),
                    color: Mc.line,
                  ),
                ),
            ],
          ),
          const SizedBox(width: 14),
          Expanded(
            child: Padding(
              padding: const EdgeInsets.symmetric(vertical: 10),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    '${s['name']}',
                    style: TextStyle(
                      fontSize: 16,
                      color: st == 'todo' ? Mc.muted : Mc.text,
                    ),
                  ),
                  if ('${s['result'] ?? ''}'.isNotEmpty) ...[
                    const SizedBox(height: 2),
                    Text(
                      '${s['result']}',
                      style: Theme.of(context).textTheme.bodyMedium,
                    ),
                  ],
                ],
              ),
            ),
          ),
        ],
      ),
    );
  }
}
