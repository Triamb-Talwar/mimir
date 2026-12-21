import 'dart:async';

import 'package:flutter/material.dart';

import '../services/board.dart';
import 'canvas_screen.dart';
import 'chat_screen.dart';
import 'home_screen.dart';
import 'make_screen.dart';
import 'tasks_screen.dart';
import 'theme.dart';

/// App v2 (2026-12-20): Duet-style shell. Chat · Tasks · Make · Canvas, a channels
/// drawer, and a devices pill. The old home (limits, permissions) lives in the drawer.
class Shell extends StatefulWidget {
  const Shell({super.key});

  @override
  State<Shell> createState() => _ShellState();
}

String ago(num? epochSeconds) {
  if (epochSeconds == null) return '';
  final d = DateTime.now().difference(
    DateTime.fromMillisecondsSinceEpoch((epochSeconds * 1000).round()),
  );
  if (d.inMinutes < 1) return 'now';
  if (d.inHours < 1) return '${d.inMinutes}m';
  if (d.inDays < 1) return '${d.inHours}h';
  return '${d.inDays}d';
}

class _ShellState extends State<Shell> {
  int _tab = 0;
  final _board = Board.instance;

  static const _titles = ['Mimir', 'Tasks', 'Make', 'Canvas'];

  @override
  void initState() {
    super.initState();
    _board.addListener(_onBoard);
    _board.refresh();
  }

  @override
  void dispose() {
    _board.removeListener(_onBoard);
    super.dispose();
  }

  void _onBoard() {
    final n = _board.notice;
    if (n != null && mounted) {
      _board.notice = null;
      ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(n)));
    }
    if (_board.newCanvas != null && mounted) {
      setState(() => _tab = 3); // Mimir just drew something: show it
    } else if (mounted) {
      setState(() {});
    }
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(
        title: Text(_tab == 0 ? _board.channel : _titles[_tab]),
        actions: [
          _DevicesPill(devices: _board.devices),
          const SizedBox(width: 8),
        ],
      ),
      drawer: _ChannelsDrawer(
        board: _board,
        onPick: () => setState(() => _tab = 1),
      ),
      body: Column(
        children: [
          // Anything that needs his OK floats above every tab until he answers.
          if (_tab != 0 && _board.approvals.isNotEmpty)
            Padding(
              padding: const EdgeInsets.fromLTRB(12, 2, 12, 6),
              child: ActionChip(
                avatar: const Icon(
                  Icons.verified_user_outlined,
                  size: 18,
                  color: Mc.needs,
                ),
                label: Text('Mimir needs your OK (${_board.approvals.length})'),
                onPressed: () => setState(() => _tab = 0),
              ),
            ),
          _StatusStrip(board: _board),
          Expanded(
            child: IndexedStack(
              index: _tab,
              children: const [
                ChatScreen(embedded: true),
                TasksScreen(),
                MakeScreen(),
                CanvasScreen(),
              ],
            ),
          ),
        ],
      ),
      bottomNavigationBar: NavigationBar(
        selectedIndex: _tab,
        onDestinationSelected: (i) {
          setState(() => _tab = i);
          if (i != 0) _board.refresh();
        },
        destinations: const [
          NavigationDestination(
            icon: Icon(Icons.chat_bubble_outline),
            label: 'Chat',
          ),
          NavigationDestination(
            icon: Icon(Icons.checklist_rtl),
            label: 'Tasks',
          ),
          NavigationDestination(
            icon: Icon(Icons.folder_copy_outlined),
            label: 'Make',
          ),
          NavigationDestination(
            icon: Icon(Icons.draw_outlined),
            label: 'Canvas',
          ),
        ],
      ),
    );
  }
}

class _DevicesPill extends StatelessWidget {
  const _DevicesPill({required this.devices});
  final Map<String, dynamic> devices;

  static const _icons = {
    'phone': Icons.phone_android,
    'pc': Icons.computer,
    'tv': Icons.tv,
    'ps5': Icons.sports_esports,
    'google': Icons.mail_outline,
  };

  bool _up(String k) {
    final v = devices[k];
    return v == true || v == 'on';
  }

  @override
  Widget build(BuildContext context) {
    final up = _icons.keys.where(_up).length;
    return InkWell(
      borderRadius: BorderRadius.circular(20),
      onTap: () => showModalBottomSheet(
        context: context,
        builder: (_) => ListView(
          shrinkWrap: true,
          padding: const EdgeInsets.all(16),
          children: [
            const Text(
              'Devices & accounts',
              style: TextStyle(fontSize: 18, fontWeight: FontWeight.w600),
            ),
            const SizedBox(height: 8),
            for (final k in _icons.keys)
              ListTile(
                leading: Icon(_icons[k], color: _up(k) ? Mc.ready : Mc.faint),
                title: Text(k.toUpperCase()),
                subtitle: Text(
                  '${devices[k] ?? 'unknown'}',
                  maxLines: 2,
                  overflow: TextOverflow.ellipsis,
                ),
              ),
          ],
        ),
      ),
      child: Container(
        padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 7),
        decoration: BoxDecoration(
          color: Mc.surface,
          border: Border.all(color: Mc.line),
          borderRadius: BorderRadius.circular(Mc.pill),
        ),
        child: Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            for (final k in _icons.keys)
              Padding(
                padding: const EdgeInsets.only(right: 4),
                child: Icon(
                  _icons[k],
                  size: 16,
                  color: _up(k) ? Mc.ready : Mc.faint,
                ),
              ),
            Text(
              ' $up/${_icons.length}',
              style: const TextStyle(fontSize: 13, color: Mc.muted),
            ),
          ],
        ),
      ),
    );
  }
}

class _ChannelsDrawer extends StatelessWidget {
  const _ChannelsDrawer({required this.board, required this.onPick});
  final Board board;
  final VoidCallback onPick;

  @override
  Widget build(BuildContext context) {
    return Drawer(
      child: SafeArea(
        child: ListView(
          children: [
            const Padding(
              padding: EdgeInsets.all(20),
              child: Text(
                'Mimir',
                style: TextStyle(fontSize: 24, fontWeight: FontWeight.w600),
              ),
            ),
            for (final c in board.channels)
              ListTile(
                leading: Icon(
                  c == 'Everything' ? Icons.layers_outlined : Icons.tag,
                ),
                title: Text(c),
                selected: board.channel == c,
                onTap: () {
                  board.setChannel(c);
                  Navigator.pop(context);
                  onPick();
                },
              ),
            const Divider(),
            ListTile(
              leading: const Icon(Icons.tune),
              title: const Text('Limits, permissions & settings'),
              onTap: () {
                Navigator.pop(context);
                Navigator.push(
                  context,
                  MaterialPageRoute(builder: (_) => const HomeScreen()),
                );
              },
            ),
          ],
        ),
      ),
    );
  }
}

/// What Mimir is doing this second, with a Stop button. Shows only while it works.
class _StatusStrip extends StatefulWidget {
  const _StatusStrip({required this.board});
  final Board board;
  @override
  State<_StatusStrip> createState() => _StatusStripState();
}

class _StatusStripState extends State<_StatusStrip> {
  Timer? _tick;

  @override
  void initState() {
    super.initState();
    // Re-check once a second so the strip disappears when Mimir goes quiet.
    _tick = Timer.periodic(const Duration(seconds: 1), (_) {
      if (mounted) setState(() {});
    });
  }

  @override
  void dispose() {
    _tick?.cancel();
    super.dispose();
  }

  static String label(String tool) {
    final t = tool.toLowerCase();
    if (t.contains('describe_screen') ||
        t.contains('look') ||
        t.contains('read_screen')) {
      return 'Looking at the screen';
    }
    if (t.contains('tap')) return 'Tapping';
    if (t.contains('type_text')) return 'Typing';
    if (t.contains('swipe') || t.contains('scroll')) return 'Scrolling';
    if (t.contains('open')) return 'Opening an app';
    if (t.contains('shizuku')) return 'Running a phone command';
    if (t.startsWith('spotify')) return 'Playing music';
    if (t.startsWith('tv')) return 'Talking to the TV';
    if (t.startsWith('pc') || t.contains('claude')) return 'Working on your PC';
    if (t.startsWith('gmail')) return 'Checking email';
    if (t.startsWith('calendar')) return 'Checking your calendar';
    if (t.startsWith('web')) return 'Searching the web';
    if (t.startsWith('task')) return 'Updating the task';
    if (t.startsWith('canvas')) return 'Drawing';
    if (t.contains('macro')) return 'Running a routine';
    return 'Working';
  }

  @override
  Widget build(BuildContext context) {
    final b = widget.board;
    return AnimatedSize(
      duration: const Duration(milliseconds: 220),
      curve: Curves.easeOutCubic,
      child: !b.busy
          ? const SizedBox(width: double.infinity)
          : Container(
              margin: const EdgeInsets.fromLTRB(12, 2, 12, 8),
              padding: const EdgeInsets.only(left: 14, right: 6),
              height: 46,
              decoration: BoxDecoration(
                color: Mc.surface,
                border: Border.all(color: Mc.line),
                borderRadius: BorderRadius.circular(Mc.pill),
              ),
              child: Row(
                children: [
                  const StatusMark('working', size: 16),
                  const SizedBox(width: 12),
                  Expanded(
                    child: Text(
                      '${label(b.activity ?? '')}…',
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: const TextStyle(fontSize: 15),
                    ),
                  ),
                  TextButton.icon(
                    onPressed: b.stop,
                    style: TextButton.styleFrom(foregroundColor: Mc.danger),
                    icon: const Icon(Icons.stop_circle_outlined, size: 20),
                    label: const Text('Stop'),
                  ),
                ],
              ),
            ),
    );
  }
}
