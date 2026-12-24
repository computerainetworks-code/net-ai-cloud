// Picks the player: local USB file first; YouTube uses the in-app player on desktop,
// and the embedded WebView on Android/iOS.
import 'dart:io';

import 'package:flutter/material.dart';

import 'video_player_box.dart';
import 'youtube_box.dart';

class VideoSourceView extends StatelessWidget {
  final String id;
  final String localPath; // may be empty
  final String youtube; // may be empty
  final String keyPrefix;
  final VoidCallback? onChatEvicted;
  const VideoSourceView({
    super.key,
    required this.id,
    required this.localPath,
    required this.youtube,
    required this.keyPrefix,
    this.onChatEvicted,
  });

  @override
  Widget build(BuildContext context) {
    if (localPath.isNotEmpty) {
      return VideoPlayerBox(key: ValueKey('${keyPrefix}_local_$id'), source: localPath, chatPoolKey: keyPrefix == 'chat' ? 'chat_$id' : null, onEvicted: keyPrefix == 'chat' ? onChatEvicted : null);
    }
    if (Platform.isAndroid || Platform.isIOS) {
      return YoutubeBox(key: ValueKey('${keyPrefix}_web_$id'), url: youtube);
    }
    return VideoPlayerBox(key: ValueKey('${keyPrefix}_yt_$id'), source: youtube, chatPoolKey: keyPrefix == 'chat' ? 'chat_$id' : null, onEvicted: keyPrefix == 'chat' ? onChatEvicted : null);
  }
}
