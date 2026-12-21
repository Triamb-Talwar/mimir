import 'package:flutter/material.dart';

import '../services/board.dart';
import 'theme.dart';

/// An approval as a card in the chat (Duet-style): approve or deny right where Mimir asked.
class ApprovalCard extends StatelessWidget {
  const ApprovalCard(this.ap, this.board, {super.key});
  final Map<String, dynamic> ap;
  final Board board;

  @override
  Widget build(BuildContext context) {
    final detail = '${ap['detail'] ?? ''}';
    return Container(
      margin: const EdgeInsets.fromLTRB(12, 4, 12, 8),
      padding: const EdgeInsets.fromLTRB(16, 14, 16, 12),
      decoration: BoxDecoration(
        color: Mc.surface,
        border: Border.all(color: Mc.needs.withValues(alpha: 0.5)),
        borderRadius: BorderRadius.circular(Mc.r),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              const Icon(
                Icons.verified_user_outlined,
                size: 18,
                color: Mc.needs,
              ),
              const SizedBox(width: 8),
              Expanded(
                child: Text(
                  '${ap['title']}',
                  style: Theme.of(context).textTheme.titleMedium,
                ),
              ),
            ],
          ),
          if (detail.isNotEmpty && detail != '{}') ...[
            const SizedBox(height: 8),
            Container(
              width: double.infinity,
              padding: const EdgeInsets.all(10),
              decoration: BoxDecoration(
                color: Mc.bg,
                borderRadius: BorderRadius.circular(10),
              ),
              child: Text(
                detail,
                maxLines: 5,
                overflow: TextOverflow.ellipsis,
                style: const TextStyle(
                  fontFamily: 'monospace',
                  fontSize: 12.5,
                  color: Mc.muted,
                  height: 1.35,
                ),
              ),
            ),
          ],
          const SizedBox(height: 12),
          Row(
            children: [
              Expanded(
                child: FilledButton(
                  onPressed: () => board.answer('${ap['id']}', true),
                  child: const Text('Approve'),
                ),
              ),
              const SizedBox(width: 10),
              Expanded(
                child: OutlinedButton(
                  onPressed: () => board.answer('${ap['id']}', false),
                  child: const Text('Deny'),
                ),
              ),
            ],
          ),
        ],
      ),
    );
  }
}
