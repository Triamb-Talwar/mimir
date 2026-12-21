import 'package:flutter/material.dart';

/// "Quiet graphite" (his pick, 2026-12-21): near-black, soft graphite surfaces, one
/// cool accent for work in progress, amber for "needs you", green for "ready".
class Mc {
  static const bg = Color(0xFF0B0C0E);
  static const surface = Color(0xFF15171B);
  static const raised = Color(0xFF1D2025);
  static const line = Color(0xFF262A31);
  static const text = Color(0xFFECEEF2);
  static const muted = Color(0xFFA3A9B4); // 7.9:1 on bg
  static const faint = Color(0xFF7D8490); // 4.9:1 on bg, still readable
  static const working = Color(0xFF8AB4FF);
  static const needs = Color(0xFFF2B24C);
  static const ready = Color(0xFF6FD39A);
  static const danger = Color(0xFFFF7B72);

  static const r = 18.0; // one corner radius family: 18 cards, 28 pills
  static const pill = 28.0;
}

ThemeData mimirTheme() {
  const scheme = ColorScheme.dark(
    surface: Mc.bg,
    primary: Mc.text,
    onPrimary: Mc.bg,
    secondary: Mc.working,
    error: Mc.danger,
    outline: Mc.line,
    surfaceContainerHighest: Mc.raised,
  );
  final base = ThemeData(
    useMaterial3: true,
    colorScheme: scheme,
    scaffoldBackgroundColor: Mc.bg,
  );
  final t = base.textTheme.apply(bodyColor: Mc.text, displayColor: Mc.text);
  return base.copyWith(
    textTheme: t.copyWith(
      headlineSmall: t.headlineSmall?.copyWith(
        fontSize: 26,
        fontWeight: FontWeight.w600,
        height: 1.2,
        letterSpacing: -0.3,
      ),
      titleMedium: t.titleMedium?.copyWith(
        fontSize: 17,
        fontWeight: FontWeight.w500,
        height: 1.25,
      ),
      bodyLarge: t.bodyLarge?.copyWith(fontSize: 16, height: 1.45),
      bodyMedium: t.bodyMedium?.copyWith(
        fontSize: 15,
        height: 1.4,
        color: Mc.muted,
      ),
      labelMedium: t.labelMedium?.copyWith(
        fontSize: 13,
        color: Mc.faint,
        letterSpacing: 0.1,
      ),
    ),
    appBarTheme: const AppBarTheme(
      backgroundColor: Mc.bg,
      surfaceTintColor: Colors.transparent,
      elevation: 0,
      centerTitle: true,
      titleTextStyle: TextStyle(
        fontSize: 18,
        fontWeight: FontWeight.w600,
        color: Mc.text,
      ),
    ),
    navigationBarTheme: NavigationBarThemeData(
      backgroundColor: Mc.surface,
      surfaceTintColor: Colors.transparent,
      indicatorColor: Mc.raised,
      height: 68,
      labelTextStyle: WidgetStateProperty.resolveWith(
        (s) => TextStyle(
          fontSize: 12,
          color: s.contains(WidgetState.selected) ? Mc.text : Mc.faint,
        ),
      ),
      iconTheme: WidgetStateProperty.resolveWith(
        (s) => IconThemeData(
          color: s.contains(WidgetState.selected) ? Mc.text : Mc.faint,
        ),
      ),
    ),
    drawerTheme: const DrawerThemeData(
      backgroundColor: Mc.bg,
      surfaceTintColor: Colors.transparent,
    ),
    bottomSheetTheme: const BottomSheetThemeData(
      backgroundColor: Mc.surface,
      surfaceTintColor: Colors.transparent,
    ),
    dividerTheme: const DividerThemeData(color: Mc.line, thickness: 1),
    chipTheme: base.chipTheme.copyWith(
      backgroundColor: Mc.surface,
      selectedColor: Mc.raised,
      side: const BorderSide(color: Mc.line),
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(Mc.pill),
      ),
      labelStyle: const TextStyle(color: Mc.text, fontSize: 13),
    ),
    filledButtonTheme: FilledButtonThemeData(
      style: FilledButton.styleFrom(
        backgroundColor: Mc.text,
        foregroundColor: Mc.bg,
        minimumSize: const Size(0, 44),
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(Mc.pill),
        ),
      ),
    ),
    outlinedButtonTheme: OutlinedButtonThemeData(
      style: OutlinedButton.styleFrom(
        foregroundColor: Mc.text,
        side: const BorderSide(color: Mc.line),
        minimumSize: const Size(0, 44),
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(Mc.pill),
        ),
      ),
    ),
    inputDecorationTheme: InputDecorationTheme(
      filled: true,
      fillColor: Mc.surface,
      hintStyle: const TextStyle(color: Mc.faint),
      contentPadding: const EdgeInsets.symmetric(horizontal: 20, vertical: 14),
      border: OutlineInputBorder(
        borderRadius: BorderRadius.circular(Mc.pill),
        borderSide: BorderSide.none,
      ),
    ),
    snackBarTheme: const SnackBarThemeData(
      backgroundColor: Mc.raised,
      contentTextStyle: TextStyle(color: Mc.text),
      behavior: SnackBarBehavior.floating,
    ),
    progressIndicatorTheme: const ProgressIndicatorThemeData(color: Mc.working),
  );
}

/// Status of a task or step: a small drawn mark, not a progress widget. Working spins
/// slowly; needs-you is an open amber ring; ready is a filled green check.
class StatusMark extends StatefulWidget {
  const StatusMark(this.status, {super.key, this.size = 20});
  final String status;
  final double size;

  static Color color(String s) => switch (s) {
    'working' => Mc.working,
    'needs_input' => Mc.needs,
    'ready' => Mc.ready,
    'failed' => Mc.danger,
    _ => Mc.faint,
  };

  @override
  State<StatusMark> createState() => _StatusMarkState();
}

class _StatusMarkState extends State<StatusMark>
    with SingleTickerProviderStateMixin {
  late final AnimationController _spin = AnimationController(
    vsync: this,
    duration: const Duration(milliseconds: 1600),
  );

  @override
  void initState() {
    super.initState();
    if (widget.status == 'working') _spin.repeat();
  }

  @override
  void didUpdateWidget(StatusMark old) {
    super.didUpdateWidget(old);
    widget.status == 'working' ? _spin.repeat() : _spin.stop();
  }

  @override
  void dispose() {
    _spin.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final c = StatusMark.color(widget.status);
    final s = widget.size;
    if (widget.status == 'ready' || widget.status == 'done') {
      return Icon(
        Icons.check_circle_rounded,
        size: s,
        color: widget.status == 'done' ? Mc.faint : c,
      );
    }
    if (widget.status == 'failed') {
      return Icon(Icons.error_rounded, size: s, color: c);
    }
    if (widget.status == 'todo' || widget.status == 'stopped') {
      return Icon(
        Icons.radio_button_unchecked_rounded,
        size: s,
        color: Mc.faint,
      );
    }
    return RotationTransition(
      turns: _spin,
      child: CustomPaint(
        size: Size.square(s),
        painter: _Arc(c, widget.status == 'working' ? 0.7 : 0.88),
      ),
    );
  }
}

class _Arc extends CustomPainter {
  _Arc(this.color, this.sweep);
  final Color color;
  final double sweep;
  @override
  void paint(Canvas canvas, Size size) {
    final p = Paint()
      ..color = color
      ..style = PaintingStyle.stroke
      ..strokeWidth = size.width * 0.13
      ..strokeCap = StrokeCap.round;
    final rect = Offset.zero & size;
    canvas.drawArc(
      rect.deflate(p.strokeWidth / 2),
      -1.57,
      6.283 * sweep,
      false,
      p,
    );
  }

  @override
  bool shouldRepaint(_Arc o) => o.color != color || o.sweep != sweep;
}
