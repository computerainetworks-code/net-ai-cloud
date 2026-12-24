// Videos: each entry is either a local file (USB videos/ folder, copied on download) or a YouTube link.
// Download NEVER searches for anything: it saves the entry the card already has.
import 'dart:convert';
import 'dart:io';

import 'package:path_provider/path_provider.dart';
import 'package:shared_preferences/shared_preferences.dart';

class VideoLibrary {
  static const _dirKey = 'net_ai_videos_dir';
  static const _shownKey = 'net_ai_shown_video_ids';
  static String get _sep => Platform.pathSeparator;

  static Future<String?> videosDir() async {
    final p = await SharedPreferences.getInstance();
    final saved = p.getString(_dirKey);
    if (saved != null && await Directory(saved).exists()) return saved;
    var dir = File(Platform.resolvedExecutable).parent;
    for (var i = 0; i < 8; i++) {
      final candidate = Directory('${dir.path}${_sep}videos');
      if (await candidate.exists()) return candidate.path;
      dir = dir.parent;
    }
    return null;
  }

  static Future<void> setVideosDir(String path) async {
    final p = await SharedPreferences.getInstance();
    await p.setString(_dirKey, path);
  }

  static Future<File?> fileFor(String id) async {
    final dir = await videosDir();
    if (dir == null) return null;
    final f = File('$dir$_sep$id.mp4');
    return await f.exists() ? f : null;
  }

  static Future<List<String>> shownIds() async {
    final p = await SharedPreferences.getInstance();
    return p.getStringList(_shownKey) ?? <String>[];
  }

  static Future<void> markShown(String id) async {
    final p = await SharedPreferences.getInstance();
    final l = p.getStringList(_shownKey) ?? <String>[];
    if (!l.contains(id)) {
      l.add(id);
      await p.setStringList(_shownKey, l.length > 300 ? l.sublist(l.length - 300) : l);
    }
  }

  static Future<Directory> _myDir() async {
    final base = await getApplicationSupportDirectory();
    final d = Directory('${base.path}${_sep}my_videos');
    if (!await d.exists()) await d.create(recursive: true);
    return d;
  }

  static Future<List<Map<String, dynamic>>> myVideos() async {
    final d = await _myDir();
    final idx = File('${d.path}${_sep}index.json');
    if (!await idx.exists()) return <Map<String, dynamic>>[];
    final list = jsonDecode(await idx.readAsString()) as List;
    final items = list.map((e) => Map<String, dynamic>.from(e as Map)).where((e) {
      final path = (e['path'] ?? '').toString();
      final hasLink = (e['youtube'] ?? '').toString().isNotEmpty;
      return hasLink || (path.isNotEmpty && File(path).existsSync());
    }).toList();
    items.sort((a, b) => a['id'].toString().compareTo(b['id'].toString()));
    return items;
  }

  /// Download = save the card's entry into My Videos.
  /// Local file present -> copy it (and .srt). Only a YouTube link -> save the link.
  static Future<Map<String, dynamic>> download(Map<String, dynamic> video) async {
    final id = video['id'].toString();
    final d = await _myDir();
    var entry = <String, dynamic>{...video, 'path': ''};
    final src = await fileFor(id);
    if (src != null) {
      final dst = File('${d.path}$_sep$id.mp4');
      if (!await dst.exists()) await src.copy(dst.path);
      final srtSrc = File('${src.path.substring(0, src.path.length - 4)}.srt');
      if (await srtSrc.exists()) await srtSrc.copy('${d.path}$_sep$id.srt');
      entry['path'] = dst.path;
    } else if ((video['youtube'] ?? '').toString().isEmpty) {
      throw StateError('no file and no link for $id');
    }
    final items = await myVideos();
    items.removeWhere((e) => e['id'].toString() == id);
    items.add(entry);
    await File('${d.path}${_sep}index.json').writeAsString(jsonEncode(items));
    return entry;
  }

  /// Removes ONLY the My Videos entry/copy. The USB original and the YouTube video are untouched.
  static Future<void> removeFromMine(String id) async {
    final d = await _myDir();
    for (final ext in ['mp4', 'srt']) {
      final f = File('${d.path}$_sep$id.$ext');
      if (await f.exists()) await f.delete();
    }
    final items = await myVideos();
    items.removeWhere((e) => e['id'].toString() == id);
    await File('${d.path}${_sep}index.json').writeAsString(jsonEncode(items));
  }
}
