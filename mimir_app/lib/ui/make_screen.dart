import 'dart:convert';

import 'package:flutter/material.dart';

import '../services/board.dart';
import 'shell.dart';
import 'theme.dart';

const _images = ['png', 'jpg', 'jpeg', 'webp', 'gif'];

/// Everything Mimir made (brain/files/out on the Pi): drafts, sheets, reports.
class MakeScreen extends StatelessWidget {
  const MakeScreen({super.key});

  @override
  Widget build(BuildContext context) {
    final board = Board.instance;
    return ListenableBuilder(
      listenable: board,
      builder: (context, _) {
        final files = board.files;
        return RefreshIndicator(
          onRefresh: board.refresh,
          child: ListView(
            children: [
              if (files.isEmpty && !board.loading)
                const Padding(
                  padding: EdgeInsets.all(32),
                  child: Text(
                    'Nothing made yet. Files Mimir writes for you land here.',
                    textAlign: TextAlign.center,
                    style: TextStyle(color: Mc.muted),
                  ),
                ),
              for (final f in files)
                ListTile(
                  contentPadding: const EdgeInsets.symmetric(
                    horizontal: 20,
                    vertical: 6,
                  ),
                  leading: Container(
                    width: 52,
                    height: 52,
                    decoration: BoxDecoration(
                      color: Mc.surface,
                      border: Border.all(color: Mc.line),
                      borderRadius: BorderRadius.circular(14),
                    ),
                    child: Icon(
                      _images.contains(
                            '${f['path']}'.split('.').last.toLowerCase(),
                          )
                          ? Icons.image_outlined
                          : Icons.description_outlined,
                      color: Mc.muted,
                    ),
                  ),
                  title: Text(
                    '${f['path']}'.split('/').last,
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                  ),
                  subtitle: Text(
                    '${'${f['path']}'.split('.').last.toUpperCase()} · ${_size(f['size'] as num?)} · '
                    '${ago(f['at'] as num?)} ago',
                  ),
                  onTap: () => Navigator.push(
                    context,
                    MaterialPageRoute(
                      builder: (_) => FileViewer(path: '${f['path']}'),
                    ),
                  ),
                ),
            ],
          ),
        );
      },
    );
  }

  static String _size(num? b) {
    if (b == null) return '';
    if (b < 1024) return '$b B';
    if (b < 1024 * 1024) return '${(b / 1024).toStringAsFixed(1)} kB';
    return '${(b / 1024 / 1024).toStringAsFixed(1)} MB';
  }
}

/// Shows one of Mimir's files: images as images, everything else as text.
class FileViewer extends StatelessWidget {
  const FileViewer({super.key, required this.path});
  final String path;

  @override
  Widget build(BuildContext context) {
    final isImage = _images.contains(path.split('.').last.toLowerCase());
    return Scaffold(
      appBar: AppBar(title: Text(path.split('/').last)),
      body: FutureBuilder(
        future: Board.get(
          '/phone/app/file?path=${Uri.encodeQueryComponent(path)}',
        ),
        builder: (context, snap) {
          if (snap.connectionState != ConnectionState.done) {
            return const Center(child: CircularProgressIndicator());
          }
          final r = snap.data;
          if (r == null) return const Center(child: Text("Couldn't open it"));
          if (isImage) {
            return InteractiveViewer(
              child: Center(child: Image.memory(r.bodyBytes)),
            );
          }
          return SingleChildScrollView(
            padding: const EdgeInsets.all(16),
            child: SelectableText(
              utf8.decode(r.bodyBytes, allowMalformed: true),
              style: const TextStyle(fontSize: 15, height: 1.4),
            ),
          );
        },
      ),
    );
  }
}
