import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:mimir_app/services/phone_operator_service.dart';
import 'package:mimir_app/services/quota_tracker.dart';

void main() {
  // Kotlin's nativeTick is the only writer of these counters, so these tests
  // seed SharedPreferences the way Kotlin does and check the reader contract.
  // The previous version called QuotaTracker.addBlocklisted, which existed only
  // for that test -- production never wrote from Dart.
  String todayKey() {
    final now = DateTime.now().toLocal();
    return '${now.year}-${now.month}-${now.day}';
  }

  test('reads the shared daily total that Kotlin maintains', () async {
    SharedPreferences.setMockInitialValues({
      'quota_reset_date': todayKey(),
      'quota_all_blocklisted': 35 * 60,
      'quota_com.examplesocial': 20 * 60,
    });

    expect(
      await QuotaTracker.getTotal('com.examplesocial'),
      const Duration(minutes: 20),
    );
    expect(
      await QuotaTracker.getAllBlocklistedTotal(const [
        'com.examplesocial',
        'com.google.android.youtube',
      ]),
      const Duration(minutes: 35),
      reason: 'the global counter wins -- it also covers blocked SITES, which '
          'summing per-package keys would miss',
    );
  });

  test('counters from an earlier day read as zero, not as yesterday', () async {
    SharedPreferences.setMockInitialValues({
      'quota_reset_date': '2020-1-1',
      'quota_all_blocklisted': 99 * 60,
      'quota_com.examplesocial': 99 * 60,
    });

    expect(await QuotaTracker.getTotal('com.examplesocial'), Duration.zero);
    expect(await QuotaTracker.getAllBlocklistedTotal(const []), Duration.zero);
  });

  test('reading never destroys the counters', () async {
    // The regression this guards: _maybeReset used to delete every quota_* key
    // from inside the getters, so merely opening the home screen could wipe the
    // day. Reads must be reads.
    SharedPreferences.setMockInitialValues({
      'quota_reset_date': '2020-1-1',
      'quota_all_blocklisted': 99 * 60,
    });

    await QuotaTracker.getAllBlocklistedTotal(const []);
    await QuotaTracker.getTotal('com.examplesocial');

    final prefs = await SharedPreferences.getInstance();
    expect(
      prefs.getInt('quota_all_blocklisted'),
      99 * 60,
      reason: 'a stale read must leave the data alone; Kotlin owns the reset',
    );
    expect(prefs.getString('quota_reset_date'), '2020-1-1');
  });

  test('site time is reported per domain', () async {
    SharedPreferences.setMockInitialValues({
      'quota_reset_date': todayKey(),
      'quota_web:examplesocial.example.com': 12 * 60,
      'quota_web:youtube.com': 3 * 60,
      'quota_com.examplesocial': 5 * 60,
    });

    final sites = await QuotaTracker.getSiteTotals();
    expect(sites, {'examplesocial.example.com': 12 * 60, 'youtube.com': 3 * 60});
    expect(sites.containsKey('com.examplesocial'), false);
  });

  test('phone operator rejects unknown tools', () async {
    SharedPreferences.setMockInitialValues({});

    final result = await PhoneOperatorService.run(
      'adb.shell',
      args: {'command': 'rm -rf /'},
    );

    expect(result['ok'], false);
    expect(result['error'], contains('unknown operator tool'));
  });

  test('no tool is gated behind a hardcoded confirmation list', () async {
    // riskyTools was deliberately emptied: blanket confirmation prompts on
    // ordinary operations made the operator unusable, and judgement about what
    // needs asking moved to the agent, which has operator_ask_user and explicit
    // prompt rules for irreversible or outward-facing actions.
    //
    // This test previously asserted the opposite and had been failing silently
    // ever since that change. It now pins the behaviour that actually holds, so
    // that re-introducing a gate is a deliberate act with a failing test
    // attached rather than a surprise.
    expect(PhoneOperatorService.riskyTools, isEmpty);

    final result = await PhoneOperatorService.run(
      'settings.open',
      args: {'kind': 'accessibility'},
    );

    expect(result['requires_confirmation'], isNull);
  });

  test('phone operator can add a local blocklisted app', () async {
    SharedPreferences.setMockInitialValues({});

    final result = await PhoneOperatorService.run(
      'phone.block_app',
      args: {'package': 'com.example.distractor', 'label': 'Distractor'},
    );
    final prefs = await SharedPreferences.getInstance();

    expect(result['ok'], true);
    expect(
      prefs.getStringList('custom_blocklist'),
      contains('com.example.distractor|Distractor'),
    );
  });

  test('phone operator can start a local study focus session', () async {
    SharedPreferences.setMockInitialValues({});

    final result = await PhoneOperatorService.run(
      'phone.start_focus_session',
      args: {'mode': 'study', 'minutes': 45},
    );
    final prefs = await SharedPreferences.getInstance();
    final until = DateTime.tryParse(
      prefs.getString('active_focus_until') ?? '',
    );

    expect(result['ok'], true);
    expect(prefs.getString('active_focus_mode'), 'study');
    expect(until, isNotNull);
    expect(until!.isAfter(DateTime.now()), true);
  });
}
