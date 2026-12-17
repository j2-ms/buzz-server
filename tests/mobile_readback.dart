// Copied into a disposable checkout of block/buzz-mobile by acceptance_mobile.sh.
import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:buzz/features/channels/thread_detail_page.dart';
import 'package:buzz/features/channels/timeline_message.dart';
import 'package:buzz/shared/crypto/event_signing.dart';
import 'package:buzz/shared/crypto/nip_oa.dart';
import 'package:buzz/shared/relay/relay.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'journeys/app_journey.dart';
import 'journeys/quiet_agent_journey_support.dart';

NostrEvent verified(dynamic raw) {
  // Mobile checks the NIP-01 id and BIP-340 signature before the fake relay
  // is given any messages. Do not reconstruct or re-sign fixture events.
  final event = verifiedNostrEventFromJson(jsonEncode(raw));
  return NostrEvent.fromJson(event.toMap());
}

void main() {
  testWidgets('Mobile reads a signed headless agent reply in the owner thread',
      (tester) async {
    final input = File('test/buzz_server_events.json').readAsStringSync();
    final events = (jsonDecode(input) as List).map(verified).toList();
    expect(events.map((e) => e.kind), [0, 39000, 39002, 9, 9, 9]);
    final [profile, metadata, roster, denied, parent, reply] = events;
    final channel = metadata.getTagValue('d')!;
    expect(roster.getTagValue('d'), channel);
    expect(verifiedProfileOaOwnerPubkey(profile), parent.pubkey);
    expect(reply.pubkey, profile.pubkey);
    expect(reply.pubkey, isNot(parent.pubkey));
    expect(reply.channelId, channel);
    expect(parent.channelId, channel);
    expect(reply.threadReference.parentId, parent.id);
    expect(reply.threadReference.rootId, parent.id);
    expect(parent.content, startsWith('Owner fixture '));
    expect(reply.content, 'Signed fixture reply');
    final name = jsonDecode(profile.content)['display_name'] as String;
    expect(name, isNotEmpty);

    // AppJourney supplies the phone's own synthetic community membership.
    // Seed only the signed profile and messages from the Linux trial. The
    // route receives the parent alone, so the reply must arrive via Mobile's
    // relay session, thread provider and production rendering code.
    final app = await AppJourney.start(
      tester,
      channels: {channel: metadata.getTagValue('name')!},
      overrides: quietAgentOverrides(QuietTestExtension()),
      beforeLaunch: (app) => app.relay.seed([profile, denied, parent, reply]),
    );
    try {
      await app.openTab('Messages');
      await app.tapText(metadata.getTagValue('name')!);
      final head = formatTimeline([parent]).single;
      final navigator = tester.state<NavigatorState>(find.byType(Navigator).first);
      unawaited(navigator.push<void>(MaterialPageRoute<void>(
        builder: (_) => ThreadDetailPage(
          threadHead: head,
          allMessages: [head],
          channelId: channel,
          currentPubkey: app.relay.pubkey,
          isMember: true,
          isArchived: false,
        ),
      )));
      await app.settle(const Duration(seconds: 6));
      expect(find.byType(ThreadDetailPage), findsOneWidget);
      expect(find.byKey(ValueKey('thread-message-${reply.id}')), findsOneWidget);
      final byline = find.byKey(ValueKey('thread-message-author-${reply.id}'));
      expect(tester.widget<Text>(byline).data, name);
      app.expectSees([parent.content, reply.content]);
      expect(app.sees(denied.content), isFalse);
    } finally {
      await app.quit();
    }
  });
}
