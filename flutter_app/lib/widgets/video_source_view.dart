// Picks the right player for an entry: local file (USB) first, otherwise the YouTube link.
// Every call site builds its own instance, so chat / My Videos / Videos never share a player.
import 'package:flutter/material.dart';

import 'video_player_box.dart';
import 'youtube_box.dart';

class VideoSourceView extends StatelessWidget {
  final String id;
  final String localPath; // may be empty
  final String youtube; // may be empty
  final String keyPrefix;
  const VideoSourceView({super.key, required this.id, required this.localPath, required this.youtube, required this.keyPrefix});

  @override
  Widget build(BuildContext context) {
    if (localPath.isNotEmpty) {
      return VideoPlayerBox(key: ValueKey('${keyPrefix}_local_$id'), path: localPath);
    }
    return YoutubeBox(key: ValueKey('${keyPrefix}_yt_$id'), url: youtube);
  }
}
