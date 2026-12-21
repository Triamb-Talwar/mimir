class MimirConfig {
  // The phone isn't on Tailscale and the gateway no longer runs on the PC, so
  // away from home only the public Funnel address (below) reaches the Pi, and
  // at home the Pi's LAN address. Every dead host here cost a 4s timeout on
  // each reconnect, which kept the cellular radio awake all day (2026-10-26).
  static const String defaultCompanionHost = '192.168.1.12';
  static const List<String> fallbackCompanionHosts = [
    '192.168.1.12', // Pi on the Jio 'Talwars' Wi-Fi (2026-12-07; was 192.168.1.13)
  ];
  // The Pi's public HTTPS address (Tailscale Funnel, which publishes only the
  // /phone/ paths). Works on mobile data with no Tailscale on the phone, so the
  // native watcher tries it first. Everything behind it still needs the token.
  static const String publicBaseUrl = 'https://your-host.your-tailnet.ts.net';
  static String wsUrl(String host) => 'ws://$host:8645/ws';
  // Public first (works on mobile data), then the home-network addresses.
  static List<String> get socketUrls => [
    'wss://${publicBaseUrl.substring('https://'.length)}/phone/ws',
    ...fallbackCompanionHosts.map(wsUrl),
  ];
  static String apiBaseUrl(String host) => 'http://$host:8645';
  static String healthUrl(String host) => 'http://$host:8645/health';
  static String doomscrollEventUrl(String host) =>
      '${apiBaseUrl(host)}/events/doomscroll';
  // Supplied at BUILD TIME, never committed. Pass it with
  //   flutter build apk --release --dart-define=MIMIR_SHARED_TOKEN=<token>
  // or use scripts/build_apk.ps1, which reads it from gateway/.env for you.
  //
  // It has to be compiled in rather than fetched, since the app needs it to
  // authenticate the very first connection. Keeping it in the build invocation
  // rather than in this file keeps a real secret out of git history -- the
  // default below is deliberately the useless dev placeholder, so a build that
  // forgets the flag fails loudly at the gateway instead of shipping a secret.
  static const String sharedToken = String.fromEnvironment(
    'MIMIR_SHARED_TOKEN',
    defaultValue: 'dev-mimir-token-change-me',
  );

  static const Map<String, String> blocklist = {
    'com.examplesocial': 'ExampleSocial',
    'com.google.android.youtube': 'YouTube',
    'com.twitter.android': 'X',
    'com.zhiliaoapp.musically': 'TikTok',
    'com.reddit.frontpage': 'Reddit',
    'in.mohalla.sharechat': 'ShareChat',
  };

  static const Duration warnAfter = Duration(minutes: 5);
  static const Duration repingEvery = Duration(minutes: 10);
  static const Duration defaultDailyQuota = Duration(minutes: 30);
  static const Duration tickInterval = Duration(seconds: 5);

  static const int morningLockdownStart = 6;
  static const int morningLockdownEnd = 8;
  static const Duration temporaryUnlock = Duration(minutes: 5);
}
