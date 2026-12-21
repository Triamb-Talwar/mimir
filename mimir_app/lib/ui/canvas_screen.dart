import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:webview_flutter/webview_flutter.dart';

import '../services/board.dart';
import 'shell.dart';
import 'theme.dart';

/// Pages Mimir draws (canvas.show): charts, diagrams, plans, mockups.
class CanvasScreen extends StatefulWidget {
  const CanvasScreen({super.key});

  @override
  State<CanvasScreen> createState() => _CanvasScreenState();
}

class _CanvasScreenState extends State<CanvasScreen> {
  final _board = Board.instance;
  String? _shown;
  late final WebViewController _web = WebViewController()
    ..setJavaScriptMode(JavaScriptMode.unrestricted) // charts need it
    ..setBackgroundColor(Mc.bg)
    // A canvas is Mimir's own page, which may quote web text: never let it navigate away.
    ..setNavigationDelegate(
      NavigationDelegate(
        onNavigationRequest: (r) =>
            r.url.startsWith('about:') || r.url.startsWith('data:')
            ? NavigationDecision.navigate
            : NavigationDecision.prevent,
      ),
    );

  @override
  void initState() {
    super.initState();
    _board.addListener(_onBoard);
    _onBoard();
  }

  @override
  void dispose() {
    _board.removeListener(_onBoard);
    super.dispose();
  }

  String? _newest;

  void _onBoard() {
    final list = _board.canvases;
    final first = list.isEmpty ? null : '${list.first['id']}';
    // A newer drawing arrived (live push or a refresh): show it.
    final id = _board.newCanvas ?? (first != _newest ? first : null);
    _board.newCanvas = null;
    _newest = first;
    if (id != null && id != _shown) _open(id);
    if (mounted) setState(() {});
  }

  Future<void> _open(String id) async {
    _shown = id;
    final r = await Board.get('/phone/app/canvas/$id');
    if (r == null) return;
    final c = jsonDecode(r.body) as Map;
    final body = '${c['body']}';
    final html = c['kind'] == 'markdown'
        ? _page(
            '<pre style="white-space:pre-wrap;font:16px/1.5 sans-serif">${const HtmlEscape().convert(body)}</pre>',
          )
        : body.toLowerCase().contains('<html')
        ? body
        : _page(body);
    await _web.loadHtmlString(html);
    if (mounted) setState(() {});
  }

  static String _page(String inner) =>
      '<!doctype html><html><head><meta charset="utf-8">'
      '<meta name="viewport" content="width=device-width,initial-scale=1">'
      '<style>body{background:#0B0C0E;color:#ECEEF2;font-family:sans-serif;margin:16px;line-height:1.45}svg{max-width:100%}a{color:#8AB4FF}</style>'
      '</head><body>$inner</body></html>';

  @override
  Widget build(BuildContext context) {
    final list = _board.canvases;
    if (list.isEmpty) {
      return const Center(
        child: Padding(
          padding: EdgeInsets.all(32),
          child: Text(
            'Ask Mimir to draw something: a plan, a chart, a diagram. It shows up here.',
            textAlign: TextAlign.center,
            style: TextStyle(color: Mc.muted),
          ),
        ),
      );
    }
    return Column(
      children: [
        SizedBox(
          height: 52,
          child: ListView(
            scrollDirection: Axis.horizontal,
            padding: const EdgeInsets.symmetric(horizontal: 12),
            children: [
              for (final c in list)
                Padding(
                  padding: const EdgeInsets.only(right: 8, top: 8, bottom: 8),
                  child: ChoiceChip(
                    label: Text('${c['title']} · ${ago(c['at'] as num?)}'),
                    selected: '${c['id']}' == _shown,
                    onSelected: (_) => _open('${c['id']}'),
                  ),
                ),
            ],
          ),
        ),
        Expanded(child: WebViewWidget(controller: _web)),
      ],
    );
  }
}
