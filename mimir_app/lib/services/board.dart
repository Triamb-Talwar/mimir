import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;

import '../config.dart';
import 'mimir_client.dart';

/// The app v2 board from the Pi (/phone/app/*): tasks, canvases, Mimir's files
/// and device status. Task changes arrive live over the socket; the rest on refresh.
class Board extends ChangeNotifier {
  Board._() {
    MimirClient.instance.addBoardListener(_onEvent);
    MimirClient.instance.addToolTraceListener((tool, status, ok) {
      activity = tool;
      activityAt = DateTime.now();
      notifyListeners();
    });
  }

  /// What Mimir is doing right now (its last tool) and when, for the status strip.
  String? activity;
  DateTime? activityAt;
  bool get busy =>
      activityAt != null &&
      DateTime.now().difference(activityAt!).inSeconds < 15;

  /// A one-off line to show him ("You took over", "Stopped").
  String? notice;

  void stop() {
    MimirClient.instance.sendStop();
    activityAt = null;
    notifyListeners();
  }

  static final Board instance = Board._();

  Map<String, dynamic> _data = {};
  bool loading = false;
  String? error;
  String channel = 'Everything';

  List<Map<String, dynamic>> _list(String k) => ((_data[k] as List?) ?? [])
      .map((e) => Map<String, dynamic>.from(e as Map))
      .toList();
  List<Map<String, dynamic>> get tasks => _list(
    'tasks',
  ).where((t) => channel == 'Everything' || t['channel'] == channel).toList();
  List<Map<String, dynamic>> get canvases => _list('canvases');
  List<Map<String, dynamic>> get files => _list('files');
  List<Map<String, dynamic>> get approvals => _list('approvals');
  Map<String, dynamic> get devices =>
      Map<String, dynamic>.from((_data['devices'] as Map?) ?? {});
  List<String> get channels => {
    'Everything',
    ..._list('tasks').map((t) => '${t['channel'] ?? 'Everything'}'),
  }.toList();

  // Public address first (works on mobile data), then the Pi on home Wi-Fi.
  static List<String> get _bases => [
    MimirConfig.publicBaseUrl,
    ...MimirConfig.fallbackCompanionHosts.map(MimirConfig.apiBaseUrl),
  ];

  static Future<http.Response?> get(String path) async {
    for (final b in _bases) {
      try {
        final r = await http
            .get(
              Uri.parse('$b$path'),
              headers: {'X-Mimir-Token': MimirConfig.sharedToken},
            )
            .timeout(const Duration(seconds: 15));
        if (r.statusCode == 200) return r;
      } catch (_) {}
    }
    return null;
  }

  Future<void> refresh() async {
    loading = true;
    notifyListeners();
    final r = await get('/phone/app/board');
    if (r != null) {
      _data = Map<String, dynamic>.from(jsonDecode(r.body) as Map);
      error = null;
    } else {
      error = "Can't reach Mimir right now";
    }
    loading = false;
    notifyListeners();
  }

  void _onEvent(Map<String, dynamic> msg) {
    if (msg['type'] == 'task' && msg['task'] is Map) {
      final t = Map<String, dynamic>.from(msg['task'] as Map);
      final all = _list('tasks')..removeWhere((x) => x['id'] == t['id']);
      _data = {
        ..._data,
        'tasks': [t, ...all],
      };
    } else if (msg['type'] == 'approval' && msg['approval'] is Map) {
      final ap = Map<String, dynamic>.from(msg['approval'] as Map);
      _data = {
        ..._data,
        'approvals': [...approvals.where((x) => x['id'] != ap['id']), ap],
      };
    } else if (msg['type'] == 'approval_done') {
      _data = {
        ..._data,
        'approvals': approvals.where((x) => x['id'] != msg['id']).toList(),
      };
    } else if (msg['type'] == 'takeover') {
      notice =
          'You took over, so Mimir paused. Send a message to hand it back.';
      activityAt = null;
    } else if (msg['type'] == 'stopped') {
      notice = 'Stopped.';
      activityAt = null;
    } else if (msg['type'] == 'canvas' && msg['canvas'] is Map) {
      _data = {
        ..._data,
        'canvases': [
          Map<String, dynamic>.from(msg['canvas'] as Map),
          ...canvases,
        ],
      };
      newCanvas = msg['canvas']['id']?.toString();
    }
    notifyListeners();
  }

  /// The canvas that just arrived, so the Canvas tab can jump to it.
  String? newCanvas;

  /// Answer an approval; the card disappears at once (the Pi confirms with approval_done).
  void answer(String id, bool allow) {
    MimirClient.instance.sendApproval(id, allow);
    _data = {
      ..._data,
      'approvals': approvals.where((x) => x['id'] != id).toList(),
    };
    notifyListeners();
  }

  void setChannel(String c) {
    channel = c;
    notifyListeners();
  }
}
