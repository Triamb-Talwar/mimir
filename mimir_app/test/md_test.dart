import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mimir_app/ui/chat_screen.dart';

void main() {
  test('bold, bullets and code render without their markers', () {
    final span = md('**Plan:**\n- gym at `9am`\n# Done');
    final text = span.toPlainText();
    expect(text, 'Plan:\n•  gym at 9am\nDone');
    final bold = (span.children!.first as TextSpan).style!.fontWeight;
    expect(bold, FontWeight.w600);
  });
}
