import 'package:flutter/material.dart';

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
  static const List<Map<String, String>> _items = [
    {"title": "CH 1 • Section 1.3 - Network Core", "note": "Saved local / server video"},
    {"title": "TCP 3-Way Handshake", "note": "Saved local / server video"},
    {"title": "TCP Teardown & FIN", "note": "Saved local / server video"},
    {"title": "DNS & DHCP Overview", "note": "Saved local / server video"},
  ];

  final TextEditingController _searchCtrl = TextEditingController();
  String _query = "";
  int _selected = 0;

  @override
  void dispose() {
    _searchCtrl.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final filtered = _items.where((item) {
      if (_query.trim().isEmpty) return true;
      final q = _query.toLowerCase();
      return item["title"]!.toLowerCase().contains(q) ||
          item["note"]!.toLowerCase().contains(q);
    }).toList();

    final current = filtered.isNotEmpty
        ? filtered[_selected.clamp(0, filtered.length - 1)]
        : _items.first;

    return Padding(
      padding: const EdgeInsets.all(12),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          SizedBox(
            width: 280,
            child: Column(
              children: [
                TextField(
                  controller: _searchCtrl,
                  decoration: InputDecoration(
                    prefixIcon: const Icon(Icons.search),
                    hintText: widget.isArabic ? "ابحث في الفيديوهات..." : "Search videos...",
                    border: const OutlineInputBorder(),
                    isDense: true,
                  ),
                  onChanged: (v) => setState(() {
                    _query = v;
                    _selected = 0;
                  }),
                ),
                const SizedBox(height: 8),
                Expanded(
                  child: filtered.isEmpty
                      ? Center(
                          child: Text(
                            widget.isArabic ? "لا توجد نتائج" : "No matches",
                          ),
                        )
                      : ListView.separated(
                          itemCount: filtered.length,
                          separatorBuilder: (_, _) => const Divider(height: 1),
                          itemBuilder: (context, i) {
                            final item = filtered[i];
                            final active = item["title"] == current["title"];
                            return ListTile(
                              dense: true,
                              selected: active,
                              leading: Icon(
                                active ? Icons.play_circle_fill : Icons.ondemand_video,
                              ),
                              title: Text(
                                item["title"]!,
                                maxLines: 2,
                                overflow: TextOverflow.ellipsis,
                              ),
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
            child: Card(
              child: Padding(
                padding: const EdgeInsets.all(16),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      current["title"]!,
                      style: Theme.of(context).textTheme.titleMedium,
                    ),
                    const SizedBox(height: 8),
                    Text(current["note"]!),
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
