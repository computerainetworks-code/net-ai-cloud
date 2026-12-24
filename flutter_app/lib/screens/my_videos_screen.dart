// "My Videos": only what the student saved from the chat. Own player, one video at a time.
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
  bool _loading = true;

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    var l = <Map<String, dynamic>>[];
    try {
      l = await VideoLibrary.myVideos();
    } catch (_) {}
    if (mounted) {
      setState(() {
        _items = l;
        _loading = false;
      });
    }
  }

  Future<void> _remove(String id) async {
    if (_openId == id) _openId = null;
    await VideoLibrary.removeFromMine(id);
    await _load();
  }

  @override
  Widget build(BuildContext context) {
    String t(String a, String e) => widget.isArabic ? a : e;
    Widget body;
    if (_loading) {
      body = const Center(child: CircularProgressIndicator());
    } else if (_items.isEmpty) {
      body = Center(
        child: Text(
          t('هون بتلاقي الفيديوهات اللي نزّلتها من الشات. لسا ما في ولا فيديو.',
              'Videos you save from the chat appear here. Nothing yet.'),
          textAlign: TextAlign.center,
        ),
      );
    } else {
      body = ListView.builder(
        itemCount: _items.length,
        itemBuilder: (ctx, i) {
          final v = _items[i];
          final id = v['id'].toString();
          final title = (widget.isArabic ? v['title_ar'] : v['title_en'])?.toString() ?? id;
          final open = _openId == id;
          return Center(
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 820),
              child: Card(
                margin: const EdgeInsets.only(bottom: 10),
                child: Column(
                  children: [
                    ListTile(
                      leading: IconButton(
                        icon: Icon(open ? Icons.stop_circle : Icons.play_circle_fill),
                        onPressed: () => setState(() => _openId = open ? null : id),
                      ),
                      title: Text(title),
                      subtitle: Text(t('شابتر ${v['chapter']}  ·  سكشن ${v['section']}',
                          'CH ${v['chapter']}  ·  Section ${v['section']}')),
                      trailing: IconButton(
                        icon: const Icon(Icons.delete_outline),
                        tooltip: t('حذف من فيديوهاتي', 'Remove'),
                        onPressed: () => _remove(id),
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
              ),
            ),
          );
        },
      );
    }
    return Padding(
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text(t('فيديوهاتي', 'My Videos'), style: const TextStyle(fontSize: 20, fontWeight: FontWeight.bold)),
          const SizedBox(height: 12),
          Expanded(child: body),
        ],
      ),
    );
  }
}
