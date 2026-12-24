// Network + local-storage helpers (the UI only calls these).
//   chat / quiz / voice / video gate  -> kChatBackendUrl
//   video generation                  -> kVideoWorkerUrl
// Override when running: flutter run --dart-define=CHAT_URL=http://127.0.0.1:8000 --dart-define=VIDEO_URL=http://127.0.0.1:10000
import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:math' as math;

import 'package:http/http.dart' as http;
import 'package:path_provider/path_provider.dart';
import 'package:shared_preferences/shared_preferences.dart';

const String kChatBackendUrl =
    String.fromEnvironment('CHAT_URL', defaultValue: 'https://net-ai.onrender.com');
const String kVideoWorkerUrl =
    String.fromEnvironment('VIDEO_URL', defaultValue: 'https://net-ai-backend.onrender.com');
const String kDefaultBackendUrl = kChatBackendUrl;
/// Quiz server (ROLE=quiz on Render). Override: --dart-define=QUIZ_URL=...
const String kQuizBackendUrl =
    String.fromEnvironment('QUIZ_URL', defaultValue: 'https://net-ai-backend.onrender.com');

/// Writable folder for downloaded videos (Linux, Windows, Android).
Future<Directory> appVideosDir() async {
  final base = await getApplicationSupportDirectory();
  final dir = Directory('${base.path}${Platform.pathSeparator}generated_videos');
  if (!await dir.exists()) await dir.create(recursive: true);
  return dir;
}

class VideoApiException implements Exception {
  final String message;
  final bool rejected; // true = request refused on purpose (invalid topic / daily limit)
  VideoApiException(this.message, {this.rejected = false});
  @override
  String toString() => message;
}

String _detailOf(http.Response r) {
  try {
    final d = jsonDecode(utf8.decode(r.bodyBytes));
    if (d is Map && d['detail'] != null) return d['detail'].toString();
  } catch (_) {}
  return 'HTTP ${r.statusCode}';
}

/// Anonymous id of this installation (used for the daily video limit).
class DeviceId {
  static String? _id;
  static Future<String> get() async {
    if (_id != null) return _id!;
    final p = await SharedPreferences.getInstance();
    var v = p.getString('net_ai_device_id');
    if (v == null || v.length < 8) {
      final r = math.Random.secure();
      v = List.generate(24, (_) => r.nextInt(16).toRadixString(16)).join();
      await p.setString('net_ai_device_id', v);
    }
    _id = v;
    return v;
  }
}

/// Daily video allowance. The day and the countdown come from the SERVER, not from the phone clock.
class VideoQuotaInfo {
  final int limit;
  final int used;
  final int remaining;
  final int resetsInSec;
  final Stopwatch _sw = Stopwatch()..start();
  VideoQuotaInfo(this.limit, this.used, this.remaining, this.resetsInSec);
  factory VideoQuotaInfo.fromJson(Map<String, dynamic> j) => VideoQuotaInfo(
        (j['limit'] as num?)?.toInt() ?? 3,
        (j['used'] as num?)?.toInt() ?? 0,
        (j['remaining'] as num?)?.toInt() ?? 0,
        (j['resets_in_sec'] as num?)?.toInt() ?? 0,
      );
  int get secondsLeft => math.max(0, resetsInSec - _sw.elapsed.inSeconds);
  String get hms {
    final s = secondsLeft;
    String two(int n) => n.toString().padLeft(2, '0');
    return '${two(s ~/ 3600)}:${two((s % 3600) ~/ 60)}:${two(s % 60)}';
  }
}

class VideoQuota {
  static VideoQuotaInfo? last;
  static bool _requested = false;

  /// Refreshes once per app run; returns true only when it actually refreshed.
  static Future<bool> ensure() async {
    if (_requested) return false;
    _requested = true;
    await refresh();
    return true;
  }

  static Future<VideoQuotaInfo?> refresh() async {
    try {
      final id = await DeviceId.get();
      final r = await http
          .get(Uri.parse('$kChatBackendUrl/video/quota?device_id=$id'))
          .timeout(const Duration(seconds: 8));
      if (r.statusCode == 200) {
        last = VideoQuotaInfo.fromJson(jsonDecode(utf8.decode(r.bodyBytes)) as Map<String, dynamic>);
      }
    } catch (_) {}
    return last;
  }

  static String label(bool ar) {
    final q = last;
    if (q == null) return '';
    return ar
        ? 'متبقي لك ${q.remaining} من ${q.limit} فيديوهات اليوم • يتجدد بعد ${q.hms} (وقت السيرفر)'
        : '${q.remaining} of ${q.limit} videos left today • resets in ${q.hms} (server time)';
  }
}

class VideoGateResult {
  final String ticket;
  final String jti;
  final String context;
  VideoGateResult(this.ticket, this.jti, this.context);
}

class VideoResult {
  final List<int> bytes;
  final Map<String, dynamic>? script;
  VideoResult(this.bytes, this.script);
}

class VideoApi {
  static const _json = {'Content-Type': 'application/json'};

  /// Step 1 (chat server): validates the topic, checks the daily limit, returns course chunks + a signed ticket.
  static Future<VideoGateResult> gate(String topic,
      {required bool isArabic, required String deviceId, bool skipContext = false}) async {
    final r = await http
        .post(
          Uri.parse('$kChatBackendUrl/video/gate'),
          headers: _json,
          body: jsonEncode({
            'topic': topic,
            'lang': isArabic ? 'ar' : 'en',
            'device_id': deviceId,
            'skip_context': skipContext,
          }),
        )
        .timeout(const Duration(seconds: 90)); // free servers need up to ~60 s to wake up
    if (r.statusCode == 400 || r.statusCode == 429) {
      if (r.statusCode == 429) await VideoQuota.refresh();
      throw VideoApiException(_detailOf(r), rejected: true);
    }
    if (r.statusCode != 200) throw VideoApiException(_detailOf(r));
    final j = jsonDecode(utf8.decode(r.bodyBytes)) as Map<String, dynamic>;
    VideoQuota.last = VideoQuotaInfo.fromJson(j);
    return VideoGateResult(
      (j['ticket'] ?? '').toString(),
      (j['jti'] ?? '').toString(),
      (j['context'] ?? '').toString(),
    );
  }

  static Future<void> commit(String deviceId, String jti) async {
    try {
      final r = await http
          .post(Uri.parse('$kChatBackendUrl/video/commit'),
              headers: _json, body: jsonEncode({'device_id': deviceId, 'jti': jti}))
          .timeout(const Duration(seconds: 15));
      if (r.statusCode == 200) {
        VideoQuota.last = VideoQuotaInfo.fromJson(jsonDecode(utf8.decode(r.bodyBytes)) as Map<String, dynamic>);
      }
    } catch (_) {}
  }

  static Future<void> release(String deviceId, String jti) async {
    try {
      await http
          .post(Uri.parse('$kChatBackendUrl/video/release'),
              headers: _json, body: jsonEncode({'device_id': deviceId, 'jti': jti}))
          .timeout(const Duration(seconds: 10));
    } catch (_) {}
  }

  /// Step 2 (video server): create the job, wait for it, download the slides document (script + audio links).
  /// [onStatus] receives 'queued' | 'processing' | 'downloading'.
  static Future<Map<String, dynamic>> generate(
    String topic, {
    required bool isArabic,
    String ticket = '',
    String context = '',
    Map<String, dynamic>? script,
    String prior = '',
    void Function(String status)? onStatus,
    Duration maxWait = const Duration(minutes: 6),
  }) async {
    final start = await http
        .post(
          Uri.parse('$kVideoWorkerUrl/video/jobs'),
          headers: _json,
          body: jsonEncode({
            'topic': topic,
            'lang': isArabic ? 'ar' : 'en',
            'ticket': ticket,
            'context': context,
            'prior': prior,
            if (script != null) 'script': script,
          }),
        )
        .timeout(const Duration(seconds: 120)); // free servers need up to ~60 s to wake up
    if (start.statusCode != 200) {
      throw VideoApiException(_detailOf(start), rejected: start.statusCode == 400 || start.statusCode == 403);
    }

    var job = jsonDecode(utf8.decode(start.bodyBytes)) as Map<String, dynamic>;
    final jobId = job['job_id']?.toString();
    final deadline = DateTime.now().add(maxWait);
    while ((job['status'] ?? '') != 'completed') {
      final status = (job['status'] ?? '').toString();
      if (status == 'failed' || status == 'error') {
        throw VideoApiException((job['error'] ?? 'Video generation failed').toString(),
            rejected: job['rejected'] == true);
      }
      if (jobId == null) throw VideoApiException('Server did not return a job id');
      if (DateTime.now().isAfter(deadline)) throw VideoApiException('Video generation timed out');
      onStatus?.call(status);
      await Future.delayed(const Duration(seconds: 2));
      final st = await http
          .get(Uri.parse('$kVideoWorkerUrl/video/jobs/$jobId'))
          .timeout(const Duration(seconds: 30));
      if (st.statusCode == 404) throw VideoApiException('The video server restarted; please try again');
      if (st.statusCode != 200) throw VideoApiException(_detailOf(st));
      job = jsonDecode(utf8.decode(st.bodyBytes)) as Map<String, dynamic>;
    }

    onStatus?.call('downloading');
    final url = (job['download_url'] ?? '/video/file/${job['cache_key']}').toString();
    final r = await http.get(Uri.parse('$kVideoWorkerUrl$url')).timeout(const Duration(seconds: 60));
    if (r.statusCode != 200) throw VideoApiException('Could not download the video (${r.statusCode})');
    final doc = jsonDecode(utf8.decode(r.bodyBytes));
    if (doc is! Map || doc['slides'] is! List) throw VideoApiException('The server returned an invalid video');
    return Map<String, dynamic>.from(doc);
  }

  /// Saves the slides document and every slide's audio on the device (replay works offline).
  /// Returns the path of the saved .json file.
  static Future<String> saveLocally(Map<String, dynamic> doc) async {
    final dir = await appVideosDir();
    final key = (doc['key'] ?? DateTime.now().millisecondsSinceEpoch).toString();
    final slides = (doc['slides'] as List).map((e) => Map<String, dynamic>.from(e as Map)).toList();
    for (var i = 0; i < slides.length; i++) {
      final audioUrl = (slides[i]['audio_url'] ?? '').toString();
      if (audioUrl.isEmpty) continue;
      try {
        final a = await http.get(Uri.parse('$kVideoWorkerUrl$audioUrl')).timeout(const Duration(seconds: 60));
        if (a.statusCode == 200 && a.bodyBytes.isNotEmpty) {
          final f = File('${dir.path}${Platform.pathSeparator}${key}_$i.mp3');
          await f.writeAsBytes(a.bodyBytes, flush: true);
          slides[i]['audio_path'] = f.path;
        }
      } catch (_) {}
    }
    final saved = Map<String, dynamic>.from(doc)..['slides'] = slides;
    final jf = File('${dir.path}${Platform.pathSeparator}$key.json');
    await jf.writeAsString(jsonEncode(saved), flush: true);
    return jf.path;
  }
}

class VoiceApi {
  /// Sends a recorded WAV to the chat server (/transcribe, Gemini). Returns '' on failure.
  static Future<String> transcribeWav(String wavPath, {required bool isArabic}) async {
    try {
      final bytes = await File(wavPath).readAsBytes();
      if (bytes.length < 1024) return '';
      final resp = await http
          .post(
            Uri.parse('$kChatBackendUrl/transcribe'),
            headers: {'Content-Type': 'application/json'},
            body: jsonEncode({
              'audio_base64': base64Encode(bytes),
              'mime_type': 'audio/wav',
              'lang': isArabic ? 'ar' : 'en',
            }),
          )
          .timeout(const Duration(seconds: 70));
      if (resp.statusCode != 200) return '';
      final d = jsonDecode(utf8.decode(resp.bodyBytes));
      return (d is Map ? (d['text'] ?? '') : '').toString().trim();
    } catch (_) {
      return '';
    }
  }
}

/// Course chunks + generated slide scripts kept ON THE DEVICE, so repeated or related video requests
/// reuse them instead of asking the cloud database again.
class CachedCourse {
  final String topic;
  final String context;
  final Map<String, dynamic>? script;
  final int ts;
  CachedCourse(this.topic, this.context, this.script, this.ts);
  Map<String, dynamic> toJson() => {'topic': topic, 'context': context, 'script': script, 'ts': ts};
  factory CachedCourse.fromJson(Map<String, dynamic> j) => CachedCourse(
        (j['topic'] ?? '').toString(),
        (j['context'] ?? '').toString(),
        j['script'] is Map ? Map<String, dynamic>.from(j['script'] as Map) : null,
        (j['ts'] as num?)?.toInt() ?? 0,
      );
}

class CourseCache {
  static const _k = 'net_ai_course_cache_v1';
  static const _maxEntries = 40;

  static String keyOf(String t) => t
      .toLowerCase()
      .replaceAll(RegExp(r'[^a-z0-9\u0600-\u06ff ]'), ' ')
      .replaceAll(RegExp(r'\s+'), ' ')
      .trim();

  static Set<String> _tokens(String k) => k.split(' ').where((w) => w.length >= 3).toSet();

  static Future<Map<String, dynamic>> _load() async {
    try {
      final p = await SharedPreferences.getInstance();
      final raw = p.getString(_k);
      if (raw == null || raw.isEmpty) return {};
      final d = jsonDecode(raw);
      return d is Map ? Map<String, dynamic>.from(d) : {};
    } catch (_) {
      return {};
    }
  }

  static Future<CachedCourse?> lookup(String topic) async {
    final m = await _load();
    final e = m[keyOf(topic)];
    if (e is Map) {
      final c = CachedCourse.fromJson(Map<String, dynamic>.from(e));
      if (c.context.isNotEmpty || c.script != null) return c;
    }
    return null;
  }

  /// Earlier topics that share words with this one (same idea + something else).
  static Future<List<CachedCourse>> related(String topic, {int max = 2}) async {
    final m = await _load();
    final a = _tokens(keyOf(topic));
    if (a.isEmpty) return [];
    final scored = <MapEntry<double, CachedCourse>>[];
    for (final e in m.values) {
      if (e is! Map) continue;
      final c = CachedCourse.fromJson(Map<String, dynamic>.from(e));
      final b = _tokens(keyOf(c.topic));
      if (b.isEmpty) continue;
      final inter = a.intersection(b).length;
      final score = inter / a.union(b).length;
      if (inter >= 1 && score >= 0.2) scored.add(MapEntry(score, c));
    }
    scored.sort((x, y) => y.key.compareTo(x.key));
    return scored.take(max).map((e) => e.value).toList();
  }

  static Future<void> store(String topic, {required String context, Map<String, dynamic>? script}) async {
    try {
      final m = await _load();
      m[keyOf(topic)] = CachedCourse(topic, context, script, DateTime.now().millisecondsSinceEpoch).toJson();
      if (m.length > _maxEntries) {
        final keys = m.keys.toList()
          ..sort((a, b) => ((m[a] as Map)['ts'] as num? ?? 0).compareTo((m[b] as Map)['ts'] as num? ?? 0));
        for (final k in keys.take(m.length - _maxEntries)) {
          m.remove(k);
        }
      }
      final p = await SharedPreferences.getInstance();
      await p.setString(_k, jsonEncode(m));
    } catch (_) {}
  }

  /// Short text of earlier slides, so a related video does not repeat them.
  static String priorSummary(List<CachedCourse> rel) {
    final b = StringBuffer();
    for (final c in rel) {
      final s = c.script;
      if (s == null || s['slides'] is! List) continue;
      b.writeln('Video "${c.topic}":');
      for (final sl in (s['slides'] as List)) {
        if (sl is Map) b.writeln('- ${sl['heading_en'] ?? sl['heading_ar'] ?? ''}');
      }
    }
    return b.toString();
  }

  static String mergeContext(String primary, List<CachedCourse> rel) {
    final parts = <String>[if (primary.trim().isNotEmpty) primary.trim()];
    for (final c in rel) {
      if (c.context.trim().isNotEmpty) parts.add(c.context.trim());
    }
    final joined = parts.join('\n---\n');
    return joined.length > 6500 ? joined.substring(0, 6500) : joined;
  }
}
