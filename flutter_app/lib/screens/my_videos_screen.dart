// "My Videos": only the videos the student downloaded from the chat.
// Its own player instance; removing an item deletes only that copy.
import 'package:flutter/material.dart';

import '../services/video_library.dart';
import '../widgets/video_source_view.dart';

class MyVideosScreen extends StatefulWidget {
  final bool isArabic;
  const MyVideosScreen({super.key, required this.isArabic});

  @override
  State<MyVideosScreen> createState() => _MyVideosScreenState();
}

class _MyVideosScreenState extends State<MyVideosScreen> {
  List<Map<String, dynamic>> _items = [];
  String? _openId;

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    final l = await VideoLibrary.myVideos();
    if (mounted) setState(() => _items = l);
  }

  Future<void> _remove(String id) async {
    await VideoLibrary.removeFromMine(id);
    if (_openId == id) _openId = null;
    await _load();
  }

  @override
  Widget build(BuildContext context) {
    final ar = widget.isArabic;
    String t(String a, String e) => ar ? a : e;
    if (_items.isEmpty) {
      return Center(child: Text(t('ما في فيديوهات محفوظة بعد', 'No saved videos yet')));
    }
    return ListView.builder(
      itemCount: _items.length,
      itemBuilder: (ctx, i) {
        final v = _items[i];
        final id = v['id'].toString();
        final title = (ar ? v['title_ar'] : v['title_en'])?.toString() ?? id;
        final open = _openId == id;
        return Card(
          margin: const EdgeInsets.all(8),
          child: Column(
            children: [
              ListTile(
                title: Text('CH ${v['chapter'] ?? ''}  ·  $title'),
                subtitle: Text(t('القسم ${v['section'] ?? ''}', 'Section ${v['section'] ?? ''}')),
                leading: const Icon(Icons.video_library),
                trailing: Row(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    IconButton(
                      icon: Icon(open ? Icons.stop : Icons.play_arrow),
                      onPressed: () => setState(() => _openId = open ? null : id),
                    ),
                    IconButton(
                      icon: const Icon(Icons.delete_outline),
                      tooltip: t('حذف النسخة من فيديوهاتي فقط', 'Remove this copy only'),
                      onPressed: () => _remove(id),
                    ),
                  ],
                ),
              ),
              if (open)
                AspectRatio(
                  aspectRatio: 16 / 9,
                  child: VideoSourceView(
                    id: id,
                    localPath: (v['path'] ?? '').toString(),
                    youtube: (v['youtube'] ?? '').toString(),
                    keyPrefix: 'my',
                  ),
                ),
            ],
          ),
        );
      },
    );
  }
}
