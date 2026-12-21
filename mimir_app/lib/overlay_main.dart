import 'package:flutter/material.dart';
import 'ui/overlay_screen.dart';

@pragma('vm:entry-point')
void overlayMain() {
  runApp(
    const MaterialApp(debugShowCheckedModeBanner: false, home: OverlayScreen()),
  );
}
