// One player box = one independent player (chat, My Videos and the Videos tab never share one).
// Plays a local file, or a YouTube link the same way the Videos tab does (yt-dlp -> media_kit).
// The position is remembered per video, so coming back to it resumes where it stopped.
import 'dart:async';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:media_kit/media_kit.dart';
import 'package:media_kit_video/media_kit_video.dart';
import 'package:url_launcher/url_launcher.dart';

class VideoResume {
  static final Map<String, Duration> _pos = {};
  static Duration? of(String key) => _pos[key];
  static void save(String key, Duration d) {
    if (d > const Duration(seconds: 1)) _pos[key] = d;
  }
}


typedef PauseChatPlayer = Future<void> Function();
typedef ResumeChatPlayer = Future<void> Function();

class _ChatPoolEntry {
  final PauseChatPlayer pause;
  final ResumeChatPlayer? resume;
  _ChatPoolEntry({required this.pause, this.resume});
}

class ChatPlaybackPool {
  static const int maxActive = 2;
  static final List<String> _order = [];
  static final Map<String, _ChatPoolEntry> _entries = {};

  static Future<void> registerAndPauseOldest(
    String key, {
    required PauseChatPlayer pause,
    ResumeChatPlayer? resume,
  }) async {
    _entries[key] = _ChatPoolEntry(pause: pause, resume: resume);
    _order.remove(key);
    _order.add(key);
    while (_order.length > maxActive) {
      final oldestKey = _order.removeAt(0);
      final entry = _entries.remove(oldestKey);
      if (entry != null) {
        try {
          await entry.pause();
        } catch (_) {}
      }
    }
  }

  static Future<void> resumeIfPaused(String key) async {
    final entry = _entries[key];
    if (entry?.resume != null) {
      try {
        await entry!.resume!();
      } catch (_) {}
    }
  }

  static void unregister(String key) {
    _order.remove(key);
    _entries.remove(key);
  }
}

class VideoPlayerBox extends StatefulWidget {
  final String source; // local file path or YouTube URL
  final String? chatPoolKey;
  final VoidCallback? onEvicted;
  final bool autoPlay;
  const VideoPlayerBox({super.key, required this.source, this.chatPoolKey, this.onEvicted, this.autoPlay = true});

  @override
  State<VideoPlayerBox> createState() => _VideoPlayerBoxState();
}

class _VideoPlayerBoxState extends State<VideoPlayerBox> with AutomaticKeepAliveClientMixin {
  Player? _player;
  VideoController? _video;
  StreamSubscription<Duration>? _posSub;
  bool _loading = true;
  String? _error;

  bool get _isUrl => widget.source.startsWith('http');

  @override
  void initState() {
    super.initState();
    _open();
  }

  Future<String> _resolve(String url) async {
    final home = Platform.environment['HOME'] ?? '';
    for (final bin in ['yt-dlp', '$home/.local/bin/yt-dlp', '/usr/local/bin/yt-dlp', '/usr/bin/yt-dlp']) {
      try {
        final res = await Process.run(bin, [
          '--no-playlist',
          '--no-warnings',
          '--extractor-args',
          'youtube:player_client=android,web',
          '-f',
          'best[height<=720][acodec!=none][vcodec!=none]/best[acodec!=none][vcodec!=none]/best',
          '-g',
          url,
        ]).timeout(const Duration(seconds: 20));
        if (res.exitCode == 0) {
          final lines = res.stdout.toString().split('\n').map((s) => s.trim()).where((s) => s.startsWith('http'));
          if (lines.isNotEmpty) return lines.first;
        }
      } catch (_) {}
    }
    return url; // mpv tries its own youtube support
  }

  Future<void> _open() async {
    try {
      final target = _isUrl ? await _resolve(widget.source) : widget.source;
      if (!mounted) return;
      final player = Player();
      final video = VideoController(
        player,
        configuration: const VideoControllerConfiguration(enableHardwareAcceleration: false),
      );
      _player = player;
      _video = video;
      try {
        final np = player.platform as dynamic;
        await np.setProperty('ytdl', 'yes');
        await np.setProperty('volume', '100');
      } catch (_) {}
      player.stream.error.listen((e) {
        if (mounted) setState(() => _error = e);
      });
      final start = VideoResume.of(widget.source);
      await player.open(Media(target), play: widget.autoPlay && start == null);
      if (!mounted) return;
      setState(() => _loading = false);
      if (start != null) {
        for (var i = 0; i < 100 && mounted && player.state.duration == Duration.zero; i++) {
          await Future.delayed(const Duration(milliseconds: 200));
        }
        if (!mounted) return;
        await player.seek(start);
        if (widget.autoPlay) await player.play();
      }
      _posSub = player.stream.position.listen((p) => VideoResume.save(widget.source, p));
      final poolKey = widget.chatPoolKey;
      if (poolKey != null && poolKey.isNotEmpty) {
        await ChatPlaybackPool.registerAndPauseOldest(
          poolKey,
          pause: () async {
            VideoResume.save(widget.source, player.state.position);
            try { await player.pause(); } catch (_) {}
            if (mounted) {
              widget.onEvicted?.call();
            }
          },
          resume: () async {
            final saved = VideoResume.of(widget.source);
            if (saved != null && saved > Duration.zero) {
              try { await player.seek(saved); } catch (_) {}
            }
            try { await player.play(); } catch (_) {}
          },
        );
      }
    } catch (e) {
      if (mounted) {
        setState(() {
          _loading = false;
          _error = '$e';
        });
      }
    }
  }

  @override
  void dispose() {
    final poolKey = widget.chatPoolKey;
    if (poolKey != null && poolKey.isNotEmpty) {
      ChatPlaybackPool.unregister(poolKey);
    }
    final player = _player;
    final sub = _posSub;
    _player = null;
    _video = null;
    _posSub = null;
    if (player != null) {
      try {
        VideoResume.save(widget.source, player.state.position);
      } catch (_) {}
      unawaited(() async {
        try { await sub?.cancel(); } catch (_) {}
        try { await player.pause(); } catch (_) {}
        try { await player.dispose(); } catch (_) {}
      }());
    } else {
      unawaited(() async {
        try { await sub?.cancel(); } catch (_) {}
      }());
    }
    super.dispose();
  }

  @override
  bool get wantKeepAlive => true;

  @override
  Widget build(BuildContext context) {
    super.build(context);
    final video = _video;
    return Container(
      color: Colors.black,
      child: Stack(
        children: [
          if (video != null)
            Positioned.fill(child: Video(controller: video, controls: AdaptiveVideoControls)),
          if (_loading) const Center(child: CircularProgressIndicator()),
          if (_error != null && _isUrl)
            Positioned(
              left: 8,
              top: 8,
              child: TextButton.icon(
                onPressed: () => launchUrl(Uri.parse(widget.source), mode: LaunchMode.externalApplication),
                icon: const Icon(Icons.open_in_new),
                label: const Text('YouTube'),
              ),
            ),
        ],
      ),
    );
  }
}
