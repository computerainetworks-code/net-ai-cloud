// Chat card for one section (one or more parts). ONE player per card: choosing another part
// stops the current one, and each part resumes where it was stopped.
import 'dart:io';

import 'package:flutter/material.dart';

import '../services/video_library.dart';
import 'video_source_view.dart';

class ChatVideoCard extends StatefulWidget {
  final List<Map<String, dynamic>> video;
  final bool isArabic;
  const ChatVideoCard({super.key, required this.video, required this.isArabic});

  @override
  State<ChatVideoCard> createState() => _ChatVideoCardState();
}


Future<void> _openFullscreenVideo(BuildContext context, String id, String title, String? youtube, String keyPrefix, {String localPath = ''}) async {
  await showDialog<void>(
    context: context,
    barrierColor: Colors.black87,
    builder: (ctx) => Dialog(
      insetPadding: const EdgeInsets.all(12),
      backgroundColor: Colors.black,
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          Row(
            children: [
              Expanded(
                child: Padding(
                  padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
                  child: Text(
                    title,
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: const TextStyle(color: Colors.white, fontWeight: FontWeight.w600),
                  ),
                ),
              ),
              IconButton(
                icon: const Icon(Icons.close, color: Colors.white),
                onPressed: () => Navigator.of(ctx).pop(),
              ),
            ],
          ),
          SizedBox(
            height: MediaQuery.of(ctx).size.height * 0.72,
            child: VideoSourceView(
              id: id,
              localPath: localPath,
              youtube: youtube ?? '',
              keyPrefix: '${keyPrefix}_fs',
            ),
          ),
        ],
      ),
    ),
  );
}

class _ChatVideoCardState extends State<ChatVideoCard> {
  final Map<String, File?> _files = {};
  final Set<String> _saved = {};
  String? _activeId;

  String _t(String ar, String en) => widget.isArabic ? ar : en;

  @override
  void initState() {
    super.initState();
    _resolve();
  }

  Future<void> _resolve() async {
    for (final v in widget.video) {
      final id = v['id'].toString();
      await VideoLibrary.markShown(id);
      _files[id] = await VideoLibrary.fileFor(id);
    }
    final mine = await VideoLibrary.myVideos();
    _saved.addAll(mine.map((e) => e['id'].toString()));
    if (mounted) setState(() {});
  }

  Future<void> _download(Map<String, dynamic> v) async {
    final id = v['id'].toString();
    var message = _t('انحفظ في فيديوهاتي', 'Saved to My Videos');
    try {
      await VideoLibrary.download(Map<String, dynamic>.from(v));
      _saved.add(id);
    } catch (_) {
      message = _t('تعذر التنزيل', 'Download failed');
    }
    if (!mounted) return;
    setState(() {});
    ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(message)));
  }

  @override
  Widget build(BuildContext context) {
    final parts = widget.video;
    if (parts.isEmpty) return const SizedBox.shrink();
    Map<String, dynamic>? active;
    for (final v in parts) {
      if (v['id'].toString() == _activeId) active = v;
    }
    return Card(
      margin: const EdgeInsets.only(bottom: 12),
      child: Padding(
        padding: const EdgeInsets.all(12),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          mainAxisSize: MainAxisSize.min,
          children: [
            Text(
              _t('شابتر ${parts.first['chapter']}  ·  سكشن ${parts.first['section']}',
                  'CH ${parts.first['chapter']}  ·  Section ${parts.first['section']}'),
              style: const TextStyle(fontWeight: FontWeight.bold),
            ),
            const SizedBox(height: 8),
            if (active != null)
              AspectRatio(
                aspectRatio: 16 / 9,
                child: VideoSourceView(
                  id: active['id'].toString(),
                  localPath: _files[active['id'].toString()]?.path ?? '',
                  youtube: (active['youtube'] ?? '').toString(),
                  keyPrefix: 'chat',
                  onChatEvicted: () {
                    if (mounted) setState(() => _activeId = null);
                  },
                ),
              ),
            for (final v in parts)
              ListTile(
                dense: true,
                contentPadding: EdgeInsets.zero,
                selected: v['id'].toString() == _activeId,
                leading: IconButton(
                  icon: Icon(v['id'].toString() == _activeId ? Icons.stop_circle : Icons.play_circle_fill),
                  onPressed: (_files[v['id'].toString()] == null && (v['youtube'] ?? '').toString().isEmpty)
                      ? null
                      : () => setState(() {
                            _activeId = v['id'].toString() == _activeId ? null : v['id'].toString();
                          }),
                ),
                title: Text((widget.isArabic ? v['title_ar'] : v['title_en'])?.toString() ?? v['id'].toString()),
                subtitle: parts.length > 1
                    ? Text(_t('الجزء ${parts.indexOf(v) + 1}', 'Part ${parts.indexOf(v) + 1}'))
                    : null,
                trailing: IconButton(
                  tooltip: _t('تنزيل إلى فيديوهاتي', 'Save to My Videos'),
                  icon: Icon(_saved.contains(v['id'].toString()) ? Icons.check : Icons.download),
                  onPressed: _saved.contains(v['id'].toString()) ? null : () => _download(v),
                ),
              ),
          ],
        ),
      ),
    );
  }
}
