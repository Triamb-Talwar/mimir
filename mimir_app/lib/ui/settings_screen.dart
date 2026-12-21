import 'package:flutter/material.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'dart:convert';

import 'dart:async';
import '../config.dart';
import '../services/mimir_client.dart';
import '../services/wake_word_service.dart';

class SettingsScreen extends StatefulWidget {
  const SettingsScreen({super.key});

  @override
  State<SettingsScreen> createState() => _SettingsScreenState();
}

class _SettingsScreenState extends State<SettingsScreen> {
  bool _operatorEnabled = true;
  List<Map<String, dynamic>> _trustedContacts = [];
  final _companionHostCtrl = TextEditingController();
  bool _wakeWordEnabled = false;
  final _trustedNameCtrl = TextEditingController();
  final _trustedPhoneCtrl = TextEditingController();

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    final prefs = await SharedPreferences.getInstance();
    setState(() {
      _operatorEnabled = prefs.getBool('operator_enabled') ?? true;
      _trustedContacts = _decodeTrustedContacts(
        prefs.getStringList('trusted_contacts') ?? [],
      );
      _companionHostCtrl.text =
          prefs.getString('companion_host') ?? MimirConfig.defaultCompanionHost;
      _wakeWordEnabled = prefs.getBool(WakeWordService.enabledPref) ?? false;
    });
    final remote = await MimirClient.runTool('trusted_contacts.list', {});
    final contacts = remote?['result'] is Map
        ? (remote!['result'] as Map)['contacts']
        : null;
    if (!mounted || contacts is! List || contacts.isEmpty) return;
    setState(() {
      _trustedContacts = contacts
          .whereType<Map>()
          .map((entry) => Map<String, dynamic>.from(entry))
          .toList();
    });
  }

  Future<void> _save() async {
    final prefs = await SharedPreferences.getInstance();
    await prefs.setBool('operator_enabled', _operatorEnabled);
    await prefs.setStringList(
      'trusted_contacts',
      _trustedContacts.map(jsonEncode).toList(),
    );
    await MimirClient.setCompanionHost(_companionHostCtrl.text);
    // SocketTask in the foreground-task isolate reconnects on its own.
    // Apply the wake-word toggle immediately.
    await WakeWordService.setEnabled(_wakeWordEnabled);
    await MimirClient.runTool('trusted_contacts.set', {
      'contacts': _trustedContacts,
    });
    if (!mounted) return;
    ScaffoldMessenger.of(
      context,
    ).showSnackBar(const SnackBar(content: Text('Settings saved')));
  }

  List<Map<String, dynamic>> _decodeTrustedContacts(List<String> raw) {
    return raw
        .map((entry) {
          try {
            final decoded = jsonDecode(entry);
            if (decoded is Map) return Map<String, dynamic>.from(decoded);
          } catch (_) {}
          return <String, dynamic>{};
        })
        .where((entry) => entry.isNotEmpty)
        .toList();
  }

  void _addTrustedContact() {
    final name = _trustedNameCtrl.text.trim();
    final phone = _trustedPhoneCtrl.text.trim();
    if (name.isEmpty && phone.isEmpty) return;
    final id = (phone.isNotEmpty ? phone : name).toLowerCase().replaceAll(
      ' ',
      '-',
    );
    setState(() {
      _trustedContacts = [
        {
          'id': id,
          'name': name.isEmpty ? phone : name,
          'phone': phone,
          'labels': <String>[],
          'auto_call': false,
          'auto_sms': false,
          'created_at': DateTime.now().toIso8601String(),
        },
        ..._trustedContacts.where((contact) => contact['id'] != id),
      ];
      _trustedNameCtrl.clear();
      _trustedPhoneCtrl.clear();
    });
  }

  void _removeTrustedContact(String id) {
    setState(() {
      _trustedContacts = _trustedContacts
          .where((contact) => contact['id'] != id)
          .toList();
    });
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: Colors.black,
      appBar: AppBar(
        backgroundColor: Colors.black,
        title: const Text(
          'Settings',
          style: TextStyle(color: Colors.white, fontWeight: FontWeight.w900),
        ),
        actions: [TextButton(onPressed: _save, child: const Text('Save'))],
      ),
      body: ListView(
        padding: const EdgeInsets.all(20),
        children: [
          // The limit, lockdown hours and per-app toggles used to live here
          // and were three easy bypasses. Rules are Mimir's now: ask on
          // Discord, where a change is reasoned about and logged.
          const _Card(
            child: Text(
              'Your limits, lockdown hours and blocked apps are set through '
              'Mimir. Ask on Discord to change them.',
              style: TextStyle(color: Colors.white70),
            ),
          ),
          const _Card(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                _Title('Operator Safety'),
                Text(
                  'Risky actions require confirmation every time.',
                  style: TextStyle(color: Colors.white70),
                ),
              ],
            ),
          ),
          _Card(
            child: SwitchListTile(
              contentPadding: EdgeInsets.zero,
              value: _operatorEnabled,
              title: const Text(
                'Phone operator tools',
                style: TextStyle(color: Colors.white),
              ),
              subtitle: Text(
                _operatorEnabled
                    ? 'Enabled with confirmation gates'
                    : 'Disabled in chat and voice',
                style: TextStyle(color: Colors.grey[500], fontSize: 12),
              ),
              onChanged: (v) => setState(() => _operatorEnabled = v),
            ),
          ),
          _Card(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                const _Title('Trusted Contacts'),
                TextField(
                  controller: _trustedNameCtrl,
                  style: const TextStyle(color: Colors.white),
                  decoration: InputDecoration(
                    labelText: 'Name',
                    labelStyle: TextStyle(color: Colors.grey[500]),
                  ),
                ),
                TextField(
                  controller: _trustedPhoneCtrl,
                  style: const TextStyle(color: Colors.white),
                  keyboardType: TextInputType.phone,
                  decoration: InputDecoration(
                    labelText: 'Phone',
                    labelStyle: TextStyle(color: Colors.grey[500]),
                  ),
                ),
                const SizedBox(height: 8),
                Align(
                  alignment: Alignment.centerRight,
                  child: TextButton(
                    onPressed: _addTrustedContact,
                    child: const Text('Add'),
                  ),
                ),
                if (_trustedContacts.isEmpty)
                  Text(
                    'No trusted contacts yet.',
                    style: TextStyle(color: Colors.grey[500]),
                  ),
                ..._trustedContacts.map(
                  (contact) => ListTile(
                    contentPadding: EdgeInsets.zero,
                    title: Text(
                      contact['name']?.toString() ?? 'Contact',
                      style: const TextStyle(color: Colors.white),
                    ),
                    subtitle: Text(
                      contact['phone']?.toString() ?? '',
                      style: TextStyle(color: Colors.grey[500], fontSize: 12),
                    ),
                    trailing: IconButton(
                      icon: const Icon(Icons.delete_outline),
                      color: Colors.white70,
                      onPressed: () => _removeTrustedContact(
                        contact['id']?.toString() ?? '',
                      ),
                    ),
                  ),
                ),
                const Text(
                  'Direct sends/calls still require Mimir policy checks.',
                  style: TextStyle(color: Colors.white54, fontSize: 12),
                ),
              ],
            ),
          ),
          _Card(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                const _Title('Companion'),
                TextField(
                  controller: _companionHostCtrl,
                  style: const TextStyle(color: Colors.white),
                  decoration: InputDecoration(
                    labelText: 'Host/IP',
                    labelStyle: TextStyle(color: Colors.grey[500]),
                    hintText: MimirConfig.defaultCompanionHost,
                    hintStyle: TextStyle(color: Colors.grey[700]),
                    enabledBorder: OutlineInputBorder(
                      borderSide: BorderSide(color: Colors.grey[700]!),
                    ),
                    focusedBorder: const OutlineInputBorder(
                      borderSide: BorderSide(color: Colors.white70),
                    ),
                  ),
                ),
                const SizedBox(height: 8),
                const Text(
                  'Port: 8645',
                  style: TextStyle(color: Colors.white70),
                ),
                const SizedBox(height: 8),
                const Text(
                  'Token: ${MimirConfig.sharedToken}',
                  style: TextStyle(color: Colors.white70),
                ),
              ],
            ),
          ),
          _Card(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  mainAxisAlignment: MainAxisAlignment.spaceBetween,
                  children: [
                    const _Title('Voice wake'),
                    Switch(
                      value: _wakeWordEnabled,
                      onChanged: (v) => setState(() => _wakeWordEnabled = v),
                    ),
                  ],
                ),
                const SizedBox(height: 4),
                const Text(
                  'Offline, free (Vosk). Say "Mimir" or "Jarvis" to open voice '
                  'chat. Uses the mic while the app is open.',
                  style: TextStyle(color: Colors.white54, fontSize: 12),
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }

  @override
  void dispose() {
    _companionHostCtrl.dispose();
    _trustedNameCtrl.dispose();
    _trustedPhoneCtrl.dispose();
    super.dispose();
  }
}

class _Card extends StatelessWidget {
  final Widget child;

  const _Card({required this.child});

  @override
  Widget build(BuildContext context) {
    return Container(
      margin: const EdgeInsets.only(bottom: 16),
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: Colors.grey[900],
        borderRadius: BorderRadius.circular(8),
      ),
      child: child,
    );
  }
}

class _Title extends StatelessWidget {
  final String text;

  const _Title(this.text);

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.only(bottom: 12),
      child: Text(
        text,
        style: const TextStyle(
          color: Colors.white,
          fontSize: 16,
          fontWeight: FontWeight.bold,
        ),
      ),
    );
  }
}
