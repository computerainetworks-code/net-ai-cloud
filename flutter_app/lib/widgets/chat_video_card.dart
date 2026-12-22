// Chat card for ONE section that may have several parts (1st part, 2nd part ...).
// ONE player for the whole card: pressing another part pauses/disposes the current one
// (its position is saved) and starts the chosen part from where it was left.
// Download saves each part on its own.
import 'dart:io';

import 'package:file_picker/file_picker.dart';
import 'package:flutter/material.dart';

import '../services/video_library.dart';
import 'video_source_view.dart';

/// Accepts a single video map OR a list of maps (the server sends a list for a section).
List<Map<String, dynamic>> _asVideoList(dynamic v) {
  if (v is List) {
    return v.whereType<Map>().map((e) => Map<String, dynamic>.from(e)).toList();
  }
  if (v is Map) return [Map<String, dynamic>.from(v)];
  return <Map<String, dynamic>>[];
}

class ChatVideoCard extends StatefulWidget {
  final dynamic video;
  final bool isArabic;
  const ChatVideoCard({super.key, required this.video, required this.isArabic});

  @override
  State<ChatVideoCard> createState() => _ChatVideoCardState();
}

class _ChatVideoCardState extends State<ChatVideoCard> {
  final Map<String, File?> _files = {};
  final Set<String> _saved = {};
  String? _playingId;
  int _playToken = 0;

  List<Map<String, dynamic>> get _parts => _asVideoList(widget.video);

  String _t(String ar, String en) => widget.isArabic ? ar : en;

  @override
  void initState() {
    super.initState();
    _resolveAll();
    for (final v in _parts) {
      VideoLibrary.markShown(v['id'].toString());
    }
  }

  Future<void> _resolveAll() async {
    for (final v in _parts) {
      final id = v['id'].toString();
      _files[id] = await VideoLibrary.fileFor(id);
    }
    if (mounted) setState(() {});
  }

  void _togglePart(String id) {
    setState(() {
      if (_playingId == id) {
        _playingId = null; // stop: disposes the box and saves its position
      } else {
        _playingId = id; // switch: previous box disposed (position saved), new one starts
        _playToken++;
      }
    });
  }

  String _titleOf(Map<String, dynamic> v) =>
      (widget.isArabic ? v['title_ar'] : v['title_en'])?.toString() ?? v['id'].toString();

  Future<void> _pickFolder() async {
    final dir = await FilePicker.getDirectoryPath();
    if (dir == null) return;
    await VideoLibrary.setVideosDir(dir);
    await _resolveAll();
  }

  Future<void> _download(Map<String, dynamic> v) async {
    final id = v['id'].toString();
    try {
      await VideoLibrary.download(Map<String, dynamic>.from(v));
      if (!mounted) return;
      setState(() => _saved.add(id));
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text(_t('انحفظ في فيديوهاتي', 'Saved to My Videos'))),
      );
    } catch (_) {
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text(_t('تعذر التنزيل', 'Download failed'))),
      );
    }
  }

  @override
  Widget build(BuildContext context) {
    final parts = _parts;
    if (parts.isEmpty) return const SizedBox.shrink();
    final chapter = parts.first['chapter'];
    final section = parts.first['section'];

    Map<String, dynamic>? active;
    for (final v in parts) {
      if (v['id'].toString() == _playingId) active = v;
    }

    return Card(
      margin: const EdgeInsets.symmetric(vertical: 6),
      child: Padding(
        padding: const EdgeInsets.all(12),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Text(
              _t('CH $chapter  ·  القسم $section', 'CH $chapter  ·  Section $section'),
              style: const TextStyle(fontWeight: FontWeight.bold),
            ),
            const SizedBox(height: 8),
            if (active != null)
              AspectRatio(
                aspectRatio: 16 / 9,
                child: VideoSourceView(
                  key: ValueKey('chat_${section}_$_playToken'),
                  id: active['id'].toString(),
                  localPath: _files[active['id'].toString()]?.path ?? '',
                  youtube: (active['youtube'] ?? '').toString(),
                  keyPrefix: 'chat',
                ),
              ),
            for (final v in parts) ...[
              const SizedBox(height: 6),
              Row(
                children: [
                  Expanded(
                    child: Text(
                      _titleOf(v),
                      style: TextStyle(
                        fontWeight: v['id'].toString() == _playingId ? FontWeight.bold : FontWeight.normal,
                      ),
                    ),
                  ),
                  if (_files[v['id'].toString()] == null && (v['youtube'] ?? '').toString().isEmpty)
                    TextButton(onPressed: _pickFolder, child: Text(_t('مجلد', 'Folder')))
                  else ...[
                    IconButton(
                      tooltip: v['id'].toString() == _playingId ? _t('إيقاف', 'Stop') : _t('تشغيل', 'Play'),
                      onPressed: () => _togglePart(v['id'].toString()),
                      icon: Icon(v['id'].toString() == _playingId ? Icons.stop : Icons.play_arrow),
                    ),
                    IconButton(
                      tooltip: _saved.contains(v['id'].toString())
                          ? _t('محفوظ', 'Saved')
                          : _t('تنزيل إلى فيديوهاتي', 'Save to My Videos'),
                      onPressed: _saved.contains(v['id'].toString()) ? null : () => _download(v),
                      icon: Icon(_saved.contains(v['id'].toString()) ? Icons.check : Icons.download),
                    ),
                  ],
                ],
              ),
            ],
          ],
        ),
      ),
    );
  }
}
