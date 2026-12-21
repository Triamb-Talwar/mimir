import 'dart:convert';
import 'package:audioplayers/audioplayers.dart';
import 'package:flutter/material.dart';

import 'theme.dart';
import 'approval_card.dart';
import '../services/board.dart';
import 'package:flutter_tts/flutter_tts.dart';
import 'package:speech_to_text/speech_to_text.dart';
import '../services/mimir_client.dart';
import '../services/phone_operator_service.dart';
import '../services/watcher_service.dart';

class _Message {
  String text;
  final bool isUser;
  bool streaming;
  _Message(this.text, {required this.isUser, this.streaming = false});
}

class _TraceEntry {
  final String tool;
  String status;
  bool? ok;
  _TraceEntry({required this.tool, required this.status});
}

class ChatScreen extends StatefulWidget {
  final bool startListening;

  /// Inside the app v2 shell, which has its own app bar.
  final bool embedded;
  const ChatScreen({
    super.key,
    this.startListening = false,
    this.embedded = false,
  });

  @override
  State<ChatScreen> createState() => _ChatScreenState();
}

class _ChatScreenState extends State<ChatScreen> {
  final List<_Message> _messages = [];
  final TextEditingController _ctrl = TextEditingController();
  final ScrollController _scroll = ScrollController();
  final AudioPlayer _audio = AudioPlayer();
  final FlutterTts _tts = FlutterTts();
  final SpeechToText _stt = SpeechToText();
  final String _sessionId = DateTime.now().microsecondsSinceEpoch.toString();

  bool _listening = false;
  bool _voiceEnabled = true;

  /// Talk mode (Duet-style, 2026-12-21): hands-free loop of listen -> send on a pause ->
  /// speak the reply -> listen again, until he taps Talk off.
  bool _talk = false;
  bool _lastUserWasVoice = false;
  final StringBuffer _currentAssistant = StringBuffer();
  final List<_TraceEntry> _currentTraces = [];

  @override
  void initState() {
    super.initState();
    MimirClient.instance.addChatChunkListener(_onChunk);
    MimirClient.instance.addChatDoneListener(_onDone);
    MimirClient.instance.addChatListener(_onLegacyChat);
    MimirClient.instance.addNudgeListener(_onNudge);
    MimirClient.instance.addAudioListener(_onAudio);
    MimirClient.instance.addToolTraceListener(_onToolTrace);
    Board.instance.addListener(_onBoard);
    _tts.setCompletionHandler(() {
      if (_talk && mounted && !_listening) _toggleListen(); // his turn again
    });
    if (widget.startListening) {
      // Opened by a wake word: the native Vosk engine still needs a moment to
      // release the mic before speech-to-text can claim it. Wait, then listen.
      WidgetsBinding.instance.addPostFrameCallback((_) async {
        await Future<void>.delayed(const Duration(milliseconds: 500));
        _toggleListen();
      });
    }
  }

  @override
  void dispose() {
    Board.instance.removeListener(_onBoard);
    MimirClient.instance.removeChatChunkListener(_onChunk);
    MimirClient.instance.removeChatDoneListener(_onDone);
    MimirClient.instance.removeChatListener(_onLegacyChat);
    MimirClient.instance.removeNudgeListener(_onNudge);
    MimirClient.instance.removeAudioListener(_onAudio);
    MimirClient.instance.removeToolTraceListener(_onToolTrace);
    _ctrl.dispose();
    _scroll.dispose();
    _audio.dispose();
    _tts.stop();
    super.dispose();
  }

  void _onChunk(String chunk) {
    _currentAssistant.write(chunk);
    setState(() {
      if (_messages.isNotEmpty &&
          !_messages.last.isUser &&
          _messages.last.streaming) {
        _messages.last.text += chunk;
      } else {
        _messages.add(_Message(chunk, isUser: false, streaming: true));
      }
    });
    _scrollToBottom();
  }

  void _onDone() {
    final spoken = _currentAssistant.toString().trim();
    setState(() {
      if (_messages.isNotEmpty && _messages.last.streaming) {
        _messages.last.streaming = false;
      }
      _currentTraces.clear();
    });
    if ((_voiceEnabled || _talk) && _lastUserWasVoice && spoken.isNotEmpty) {
      _tts.speak(spoken);
    } else if (_talk && !_listening) {
      _toggleListen(); // nothing to say back: just listen again
    }
    _currentAssistant.clear();
  }

  void _onToolTrace(String tool, String status, bool? ok) {
    setState(() {
      if (status == 'calling' || status == 'start') {
        // the Pi sends 'start' since 2026-12-21
        _currentTraces.add(_TraceEntry(tool: tool, status: status));
      } else if (status == 'done') {
        final idx = _currentTraces.lastIndexWhere(
          (e) => e.tool == tool && e.status == 'calling',
        );
        if (idx >= 0) {
          _currentTraces[idx].status = status;
          _currentTraces[idx].ok = ok;
        }
      }
    });
    _scrollToBottom();
  }

  void _onLegacyChat(String text) {
    setState(() => _messages.add(_Message(text, isUser: false)));
    if (_voiceEnabled && _lastUserWasVoice && text.trim().isNotEmpty) {
      _tts.speak(text);
    }
    _scrollToBottom();
  }

  void _onNudge(String text) {
    setState(() => _messages.add(_Message('⚡ $text', isUser: false)));
    _scrollToBottom();
  }

  void _onAudio(String base64Data) {
    if (!_voiceEnabled) return;
    final bytes = base64Decode(base64Data);
    _audio.play(BytesSource(bytes));
  }

  Future<void> _send(String text, {bool voice = false}) async {
    if (text.trim().isEmpty) return;
    setState(() => _messages.add(_Message(text, isUser: true)));
    _ctrl.clear();
    _lastUserWasVoice = voice;
    _currentAssistant.clear();
    final local = await _tryLocalOperator(text, voice: voice);
    if (local != null) {
      _onLegacyChat(local);
      return;
    }
    MimirClient.instance.sendChat(text, sessionId: _sessionId, voice: voice);
    _scrollToBottom();
  }

  Future<String?> _tryLocalOperator(String text, {required bool voice}) async {
    final lower = text.toLowerCase().trim();
    if (lower.contains('restart watcher')) {
      final ok = await WatcherService.start();
      return ok ? 'Watcher restart requested.' : 'Watcher restart failed.';
    }
    if (lower.contains('watcher status')) {
      return 'Watcher: ${jsonEncode(await WatcherService.health())}';
    }
    String? tool;
    Map<String, dynamic> args = {};
    var confirmed = false;

    if (lower.contains('watcher status') || lower.contains('phone status')) {
      tool = 'phone.status';
    } else if (lower.contains('permission status')) {
      tool = 'permission.status';
    } else if (lower.contains('foreground app')) {
      tool = 'foreground.app';
    } else if (lower.contains('shizuku')) {
      tool = 'shizuku.status';
      if (lower.contains('request') || lower.contains('authorize')) {
        tool = 'shizuku.request_permission';
        confirmed = lower.contains('confirm');
      }
    } else if (lower.startsWith('draft sms ')) {
      tool = 'phone.sms_draft';
      final parts = text.substring('draft sms '.length).split(' ');
      if (parts.length >= 2) {
        args = {'phone': parts.first, 'body': parts.skip(1).join(' ')};
      }
      confirmed = lower.contains('confirm');
    } else if (lower.startsWith('dial ') || lower.startsWith('call ')) {
      tool = 'phone.call_contact';
      args = {'phone': text.split(' ').skip(1).join(' ').trim()};
      confirmed = lower.contains('confirm');
    } else if (lower.contains('open examplesocial settings')) {
      tool = 'app.info';
      args = {'package': 'com.examplesocial'};
      confirmed = lower.contains('confirm');
    } else if (lower == 'open examplesocial' ||
        lower.contains('open examplesocial app')) {
      tool = 'app.open';
      args = {'package': 'com.examplesocial'};
    } else if (lower.contains('open usage settings')) {
      tool = 'settings.open';
      args = {'kind': 'usage'};
      confirmed = lower.contains('confirm');
    } else if (lower.contains('open accessibility settings')) {
      tool = 'settings.open';
      args = {'kind': 'accessibility'};
      confirmed = lower.contains('confirm');
    } else if (lower.contains('read screen')) {
      tool = 'screen.read';
    } else if (lower.startsWith('tap ')) {
      tool = 'screen.tap_text';
      args = {'text': text.substring(4).trim()};
      confirmed = lower.contains('confirm');
    } else if (lower == 'go back') {
      tool = 'nav.back';
    } else if (lower == 'go home') {
      tool = 'nav.home';
    }

    if (tool == null) return null;
    final result = await PhoneOperatorService.run(
      tool,
      args: args,
      confirmed: confirmed,
      source: voice ? 'voice' : 'chat',
    );
    if (result['requires_confirmation'] == true) {
      if (!mounted) {
        return 'Confirmation required.';
      }
      final allowed = await showDialog<bool>(
        context: context,
        builder: (context) => AlertDialog(
          backgroundColor: Colors.grey[950],
          title: const Text(
            'Confirm Action',
            style: TextStyle(color: Colors.white),
          ),
          content: Text(
            'Run $tool?',
            style: const TextStyle(color: Colors.white70),
          ),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(context, false),
              child: const Text('Cancel'),
            ),
            TextButton(
              onPressed: () => Navigator.pop(context, true),
              child: const Text('Run'),
            ),
          ],
        ),
      );
      if (allowed != true) return 'Cancelled.';
      final confirmedResult = await PhoneOperatorService.run(
        tool,
        args: args,
        confirmed: true,
        source: voice ? 'voice' : 'chat',
      );
      return confirmedResult['ok'] == true
          ? 'Operator ran $tool: ${jsonEncode(confirmedResult)}'
          : 'Operator failed: ${confirmedResult['error']}';
    }
    if (tool == 'screen.read' && result['text'] is List) {
      final items = (result['text'] as List).take(12).join(' | ');
      return result['ok'] == true
          ? 'Screen: $items'
          : 'Operator failed: ${result['error']}';
    }
    return result['ok'] == true
        ? 'Operator ran $tool: ${jsonEncode(result)}'
        : 'Operator failed: ${result['error']}';
  }

  void _scrollToBottom() {
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (_scroll.hasClients) {
        _scroll.animateTo(
          _scroll.position.maxScrollExtent,
          duration: const Duration(milliseconds: 200),
          curve: Curves.easeOut,
        );
      }
    });
  }

  Future<void> _toggleListen() async {
    if (_listening) {
      await _stt.stop();
      setState(() => _listening = false);
      return;
    }
    final available = await _stt.initialize();
    if (!available) return;
    await _tts.stop(); // never talk over him
    setState(() => _listening = true);
    await _stt.listen(
      pauseFor: const Duration(
        milliseconds: 1600,
      ), // a natural pause ends his turn
      onResult: (result) {
        if (result.finalResult) {
          setState(() => _listening = false);
          _ctrl.clear();
          if (result.recognizedWords.trim().isNotEmpty) {
            _send(result.recognizedWords, voice: true);
          } else if (_talk) {
            _toggleListen();
          }
        } else {
          setState(
            () => _ctrl.text = result.recognizedWords,
          ); // his words, live
        }
      },
    );
  }

  void _onBoard() {
    if (mounted) setState(() {});
    _scrollToBottom();
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: Mc.bg,
      appBar: widget.embedded
          ? null
          : AppBar(
              backgroundColor: Colors.black,
              title: const Text(
                'Mimir',
                style: TextStyle(
                  color: Colors.white,
                  fontWeight: FontWeight.w900,
                  fontSize: 20,
                ),
              ),
              actions: [
                IconButton(
                  icon: Icon(
                    _voiceEnabled ? Icons.volume_up : Icons.volume_off,
                    color: Colors.white70,
                  ),
                  onPressed: () =>
                      setState(() => _voiceEnabled = !_voiceEnabled),
                ),
              ],
            ),
      body: Column(
        children: [
          Expanded(
            child: _messages.isEmpty && Board.instance.approvals.isEmpty
                ? const Center(
                    child: Text(
                      'Say something.',
                      style: TextStyle(color: Mc.faint, fontSize: 16),
                    ),
                  )
                : ListView.builder(
                    controller: _scroll,
                    padding: const EdgeInsets.symmetric(
                      horizontal: 16,
                      vertical: 12,
                    ),
                    itemCount:
                        _messages.length + Board.instance.approvals.length,
                    itemBuilder: (_, i) => i < _messages.length
                        ? _Bubble(msg: _messages[i])
                        : ApprovalCard(
                            Board.instance.approvals[i - _messages.length],
                            Board.instance,
                          ),
                  ),
          ),
          if (_currentTraces.isNotEmpty)
            _TracePanel(traces: List.unmodifiable(_currentTraces)),
          _InputBar(
            ctrl: _ctrl,
            listening: _listening,
            talking: _talk,
            onSend: (text) => _send(text),
            onMic: _toggleListen,
            onTalk: () async {
              setState(() => _talk = !_talk);
              if (_talk && !_listening) {
                await _toggleListen();
              } else if (!_talk) {
                await _stt.stop();
                await _tts.stop();
                setState(() => _listening = false);
              }
            },
          ),
        ],
      ),
    );
  }
}

class _Bubble extends StatelessWidget {
  final _Message msg;
  const _Bubble({required this.msg});

  @override
  Widget build(BuildContext context) {
    return Align(
      alignment: msg.isUser ? Alignment.centerRight : Alignment.centerLeft,
      child: Container(
        // Duet-style: his words in a soft bubble, Mimir's as plain full-width text.
        margin: EdgeInsets.only(bottom: msg.isUser ? 14 : 22),
        padding: msg.isUser
            ? const EdgeInsets.symmetric(horizontal: 16, vertical: 11)
            : const EdgeInsets.symmetric(horizontal: 4),
        constraints: BoxConstraints(
          maxWidth:
              MediaQuery.of(context).size.width * (msg.isUser ? 0.78 : 0.94),
        ),
        decoration: msg.isUser
            ? BoxDecoration(
                color: Mc.raised,
                borderRadius: BorderRadius.circular(Mc.r),
              )
            : null,
        child: Row(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.end,
          children: [
            Flexible(
              child: Text.rich(
                md(msg.text),
                style: const TextStyle(
                  color: Mc.text,
                  fontSize: 16,
                  height: 1.5,
                ),
              ),
            ),
            if (msg.streaming) ...[
              const SizedBox(width: 6),
              const SizedBox(
                width: 8,
                height: 8,
                child: CircularProgressIndicator(
                  strokeWidth: 1.5,
                  color: Mc.working,
                ),
              ),
            ],
          ],
        ),
      ),
    );
  }
}

class _TracePanel extends StatelessWidget {
  final List<_TraceEntry> traces;
  const _TracePanel({required this.traces});

  @override
  Widget build(BuildContext context) {
    return Container(
      width: double.infinity,
      padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 6),
      color: Mc.surface,
      child: Wrap(
        spacing: 10,
        runSpacing: 4,
        children: traces.map((e) {
          final shortTool = e.tool.startsWith('phone.')
              ? e.tool.substring(6)
              : e.tool;
          final calling = e.status == 'calling';
          final color = calling
              ? Mc.working
              : (e.ok == true ? Mc.ready : Mc.danger);
          final icon = calling ? '⟳' : (e.ok == true ? '✓' : '✗');
          return Text(
            '$icon $shortTool',
            style: TextStyle(
              color: color,
              fontSize: 11,
              fontFamily: 'monospace',
            ),
          );
        }).toList(),
      ),
    );
  }
}

class _InputBar extends StatelessWidget {
  final TextEditingController ctrl;
  final bool listening;
  final bool talking;
  final void Function(String) onSend;
  final VoidCallback onMic;
  final VoidCallback onTalk;

  const _InputBar({
    required this.ctrl,
    required this.listening,
    required this.talking,
    required this.onSend,
    required this.onMic,
    required this.onTalk,
  });

  @override
  Widget build(BuildContext context) {
    return Container(
      padding: const EdgeInsets.fromLTRB(12, 8, 12, 12),
      color: Mc.bg,
      child: Container(
        padding: const EdgeInsets.only(left: 4, right: 6),
        decoration: BoxDecoration(
          color: Mc.surface,
          border: Border.all(color: Mc.line),
          borderRadius: BorderRadius.circular(Mc.pill),
        ),
        child: Row(
          children: [
            IconButton(
              icon: Icon(
                listening ? Icons.mic : Icons.mic_none,
                color: listening ? Mc.danger : Mc.muted,
              ),
              onPressed: onMic,
            ),
            Expanded(
              child: TextField(
                controller: ctrl,
                style: const TextStyle(color: Mc.text, fontSize: 16),
                decoration: InputDecoration(
                  hintText: listening ? 'Listening...' : 'Message Mimir',
                  filled: false,
                  border: InputBorder.none,
                  contentPadding: const EdgeInsets.symmetric(
                    horizontal: 8,
                    vertical: 10,
                  ),
                ),
                onSubmitted: onSend,
              ),
            ),
            // Text typed: send it. Empty: Talk, the hands-free voice loop (Duet's
            // waveform button); while talking it glows blue and tapping ends it.
            ValueListenableBuilder<TextEditingValue>(
              valueListenable: ctrl,
              builder: (context, v, _) => v.text.trim().isNotEmpty && !talking
                  ? IconButton.filled(
                      tooltip: 'Send',
                      style: IconButton.styleFrom(
                        backgroundColor: Mc.text,
                        foregroundColor: Mc.bg,
                      ),
                      icon: const Icon(Icons.arrow_upward_rounded, size: 20),
                      onPressed: () => onSend(ctrl.text),
                    )
                  : IconButton.filled(
                      tooltip: talking ? 'End talk' : 'Talk',
                      style: IconButton.styleFrom(
                        backgroundColor: talking ? Mc.working : Mc.text,
                        foregroundColor: Mc.bg,
                      ),
                      icon: Icon(
                        talking ? Icons.stop_rounded : Icons.graphic_eq_rounded,
                        size: 20,
                      ),
                      onPressed: onTalk,
                    ),
            ),
          ],
        ),
      ),
    );
  }
}

/// The little markdown Mimir writes: **bold**, `code`, "- " bullets and "# " headings.
/// A few lines of our own instead of a package (ponytail: no tables or links yet).
TextSpan md(String text) {
  final spans = <InlineSpan>[];
  final lines = text.split('\n');
  for (var i = 0; i < lines.length; i++) {
    var line = lines[i];
    var heading = false;
    final h = RegExp(r'^#{1,6}\s+').firstMatch(line);
    if (h != null) {
      line = line.substring(h.end);
      heading = true;
    }
    final b = RegExp(r'^(\s*)[-*]\s+').firstMatch(line);
    if (b != null) line = '${b.group(1)}•  ${line.substring(b.end)}';
    final parts = line.split(RegExp(r'(\*\*[^*]+\*\*|`[^`]+`)'));
    final marks = RegExp(
      r'(\*\*[^*]+\*\*|`[^`]+`)',
    ).allMatches(line).map((m) => m.group(0)!).toList();
    for (var j = 0; j < parts.length; j++) {
      if (parts[j].isNotEmpty) {
        spans.add(
          TextSpan(
            text: parts[j],
            style: heading
                ? const TextStyle(fontWeight: FontWeight.w600)
                : null,
          ),
        );
      }
      if (j < marks.length) {
        final m = marks[j];
        spans.add(
          m.startsWith('**')
              ? TextSpan(
                  text: m.substring(2, m.length - 2),
                  style: const TextStyle(fontWeight: FontWeight.w600),
                )
              : TextSpan(
                  text: m.substring(1, m.length - 1),
                  style: const TextStyle(
                    fontFamily: 'monospace',
                    fontSize: 14.5,
                    color: Mc.working,
                  ),
                ),
        );
      }
    }
    if (i < lines.length - 1) spans.add(const TextSpan(text: '\n'));
  }
  return TextSpan(children: spans);
}
