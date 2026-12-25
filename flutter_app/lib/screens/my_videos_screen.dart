import 'package:flutter/material.dart';

import '../services/video_library.dart';
import '../widgets/video_source_view.dart';

class MyVideosScreen extends StatefulWidget {
  final bool isArabic;

  const MyVideosScreen({
    super.key,
    required this.isArabic,
  });

  @override
  State<MyVideosScreen> createState() => _MyVideosScreenState();
}

class _MyVideosScreenState extends State<MyVideosScreen> {
  final TextEditingController _searchCtrl = TextEditingController();
  List<Map<String, dynamic>> _items = [];
  bool _loading = true;
  String _query = "";
  int _selected = 0;

  @override
  void initState() {
    super.initState();
    _load();
  }

  @override
  void dispose() {
    _searchCtrl.dispose();
    super.dispose();
  }

  Future<void> _load() async {
    setState(() => _loading = true);
    try {
      final items = await VideoLibrary.myVideos();
      if (!mounted) return;
      setState(() {
        _items = items;
        _selected = 0;
        _loading = false;
      });
    } catch (_) {
      if (!mounted) return;
      setState(() {
        _items = [];
        _loading = false;
      });
    }
  }

  String _titleOf(Map<String, dynamic> v) {
    final ar = (v["title_ar"] ?? "").toString().trim();
    final en = (v["title_en"] ?? "").toString().trim();
    final id = (v["id"] ?? "").toString().trim();
    final main = widget.isArabic ? (ar.isNotEmpty ? ar : en) : (en.isNotEmpty ? en : ar);
    return id.isNotEmpty && main.isNotEmpty ? "$id • $main" : (main.isNotEmpty ? main : id);
  }

  @override
  Widget build(BuildContext context) {
    if (_loading) {
      return const Center(child: CircularProgressIndicator());
    }

    final q = _query.trim().toLowerCase();
    final filtered = q.isEmpty
        ? _items
        : _items.where((v) {
            final hay = "${v["id"] ?? ""} ${v["title_ar"] ?? ""} ${v["title_en"] ?? ""} ${v["label"] ?? ""}".toLowerCase();
            return hay.contains(q);
          }).toList();

    final safeIdx = filtered.isEmpty ? 0 : _selected.clamp(0, filtered.length - 1);
    final current = filtered.isEmpty ? null : filtered[safeIdx];

    return Padding(
      padding: const EdgeInsets.all(12),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          SizedBox(
            width: 300,
            child: Column(
              children: [
                Wrap(
                  alignment: WrapAlignment.spaceBetween,
                  crossAxisAlignment: WrapCrossAlignment.center,
                  spacing: 6,
                  runSpacing: 4,
                  children: [
                    Text(
                      widget.isArabic ? "فيديوهاتي" : "My Videos",
                      style: Theme.of(context).textTheme.titleSmall?.copyWith(
                            fontWeight: FontWeight.w700,
                          ),
                    ),
                    Text(
                      widget.isArabic
                          ? "فيديوهات مولّدة من الشات حسب الشابتر والسكشن (مثال: 3.1 أو 5.2)"
                          : "Chat-generated videos by chapter & section (e.g. 3.1 or 5.2)",
                      maxLines: 2,
                      softWrap: true,
                      style: Theme.of(context).textTheme.bodySmall,
                    ),
                  ],
                ),
                const SizedBox(height: 6),
                Row(
                  children: [
                    Expanded(
                      child: TextField(
                        controller: _searchCtrl,
                        decoration: InputDecoration(
                          prefixIcon: const Icon(Icons.search),
                          hintText: widget.isArabic ? "ابحث في فيديوهاتك..." : "Search my videos...",
                          border: const OutlineInputBorder(),
                          isDense: true,
                        ),
                        onChanged: (v) => setState(() {
                          _query = v;
                          _selected = 0;
                        }),
                      ),
                    ),
                    const SizedBox(width: 6),
                    IconButton(
                      tooltip: widget.isArabic ? "تحديث" : "Refresh",
                      onPressed: _load,
                      icon: const Icon(Icons.refresh),
                    ),
                  ],
                ),
                const SizedBox(height: 8),
                Expanded(
                  child: filtered.isEmpty
                      ? Center(
                          child: Text(
                            widget.isArabic
                                ? "لا توجد فيديوهات محمّلة بعد"
                                : "No downloaded videos yet",
                          ),
                        )
                      : ListView.separated(
                          itemCount: filtered.length,
                          separatorBuilder: (_, _) => const Divider(height: 1),
                          itemBuilder: (context, i) {
                            final item = filtered[i];
                            final active = i == safeIdx;
                            return ListTile(
                              dense: true,
                              selected: active,
                              leading: Icon(active ? Icons.play_circle_fill : Icons.ondemand_video),
                              title: Text(_titleOf(item), maxLines: 2, overflow: TextOverflow.ellipsis),
                              onTap: () => setState(() => _selected = i),
                            );
                          },
                        ),
                ),
              ],
            ),
          ),
          const VerticalDivider(width: 16),
          Expanded(
            child: current == null
                ? Center(
                    child: Text(
                      widget.isArabic ? "اختر فيديو محمّلاً لعرضه" : "Select a downloaded video",
                    ),
                  )
                : Card(
                    child: Padding(
                      padding: const EdgeInsets.all(14),
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Row(
                            children: [
                              Expanded(
                                child: Text(
                                  _titleOf(current),
                                  style: Theme.of(context).textTheme.titleMedium,
                                ),
                              ),
                              IconButton(
                                tooltip: widget.isArabic ? "إزالة من قائمتي" : "Remove from mine",
                                icon: const Icon(Icons.delete_outline),
                                onPressed: () async {
                                  final id = (current["id"] ?? "").toString();
                                  if (id.isEmpty) return;
                                  await VideoLibrary.removeFromMine(id);
                                  await _load();
                                },
                              ),
                            ],
                          ),
                          const SizedBox(height: 10),
                          Expanded(
                            child: VideoSourceView(
                              key: ValueKey("my_vid_${current["id"] ?? safeIdx}"),
                              id: (current["id"] ?? "").toString(),
                              localPath: (current["path"] ?? "").toString(),
                              youtube: (current["youtube"] ?? "").toString(),
                              autoPlay: false,
                                    keyPrefix: "my_videos_${current["id"] ?? safeIdx}",
                            ),
                          ),
                        ],
                      ),
                    ),
                  ),
          ),
        ],
      ),
    );
  }
}
