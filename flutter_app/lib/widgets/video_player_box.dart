// One player box = one independent player. Chat, My Videos and the Videos tab each create their own.
// Local files remember where they were paused (per file path), so reopening resumes from there.
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:media_kit/media_kit.dart';
import 'package:media_kit_video/media_kit_video.dart';

class VideoResume {
  static final Map<String, Duration> _pos = {};
  static Duration? of(String path) => _pos[path];
  static void save(String path, Duration d) {
    if (d > Duration.zero) _pos[path] = d;
  }
}

class VideoPlayerBox extends StatefulWidget {
  final String path;
  const VideoPlayerBox({super.key, required this.path});

  @override
  State<VideoPlayerBox> createState() => _VideoPlayerBoxState();
}

class _VideoPlayerBoxState extends State<VideoPlayerBox> {
  late final Player _player = Player();
  late final VideoController _video = VideoController(_player);
  String? _srt;
  bool _cc = true;

  @override
  void initState() {
    super.initState();
    final s = widget.path.replaceAll(RegExp(r'\.mp4$', caseSensitive: false), '.srt');
    _srt = File(s).existsSync() ? s : null;
    _open();
  }

  Future<void> _open() async {
    try {
      await _player.open(Media(widget.path), play: false);
      final start = VideoResume.of(widget.path);
      if (start != null) {
        await _player.stream.duration
            .firstWhere((d) => d > Duration.zero)
            .timeout(const Duration(seconds: 10), onTimeout: () => Duration.zero);
        await _player.seek(start);
      }
      if (_srt != null) await _player.setSubtitleTrack(SubtitleTrack.uri(_srt!));
      await _player.play();
    } catch (_) {}
  }

  Future<void> _toggleCc() async {
    setState(() => _cc = !_cc);
    try {
      await _player.setSubtitleTrack(
        _cc && _srt != null ? SubtitleTrack.uri(_srt!) : SubtitleTrack.no(),
      );
    } catch (_) {}
  }

  @override
  void dispose() {
    VideoResume.save(widget.path, _player.state.position);
    _player.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    return Stack(
      children: [
        // MaterialVideoControls includes play/pause, seek and the fullscreen button
        Positioned.fill(child: Video(controller: _video, controls: MaterialVideoControls)),
        if (_srt != null)
          Positioned(
            top: 4,
            right: 4,
            child: Material(
              color: Colors.black54,
              borderRadius: BorderRadius.circular(8),
              child: InkWell(
                borderRadius: BorderRadius.circular(8),
                onTap: _toggleCc,
                child: Padding(
                  padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
                  child: Text(
                    _cc ? 'CC ON' : 'CC OFF',
                    style: const TextStyle(color: Colors.white, fontSize: 12, fontWeight: FontWeight.bold),
                  ),
                ),
              ),
            ),
          ),
      ],
    );
  }
}
