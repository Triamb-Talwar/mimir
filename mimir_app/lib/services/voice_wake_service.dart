import 'dart:async';

import 'package:flutter/services.dart';

class VoiceWakeService {
  static const _events = EventChannel('mimir/voice_wake');
  static StreamSubscription<dynamic>? _sub;

  static void start(void Function() onWake) {
    _sub?.cancel();
    _sub = _events.receiveBroadcastStream().listen((raw) {
      if (raw is Map && raw['type'] == 'voice_wake') {
        onWake();
      }
    });
  }

  static void stop() {
    _sub?.cancel();
    _sub = null;
  }
}
