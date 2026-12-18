// All network + storage helpers for the app live here (UI only calls these).
// Servers:  chat/quiz/voice -> kChatBackendUrl   |   video generation -> kVideoWorkerUrl
// Override at build time:  flutter run --dart-define=CHAT_URL=http://127.0.0.1:8000 --dart-define=VIDEO_URL=http://127.0.0.1:10000
import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:http/http.dart' as http;
import 'package:path_provider/path_provider.dart';

const String kChatBackendUrl =
    String.fromEnvironment('CHAT_URL', defaultValue: 'https://net-ai.onrender.com');
const String kVideoWorkerUrl =
    String.fromEnvironment('VIDEO_URL', defaultValue: 'https://net-ai-backend.onrender.com');
const String kDefaultBackendUrl = kChatBackendUrl;
const String kVideoServiceSecret = String.fromEnvironment('VIDEO_SECRET', defaultValue: '');

/// Writable folder for downloaded videos (works on Linux, Windows and Android).
Future<Directory> appVideosDir() async {
  final base = await getApplicationSupportDirectory();
  final dir = Directory('${base.path}${Platform.pathSeparator}generated_videos');
  if (!await dir.exists()) await dir.create(recursive: true);
  return dir;
}

class VideoApiException implements Exception {
  final String message;
  VideoApiException(this.message);
  @override
  String toString() => message;
}

class VideoApi {
  static Map<String, String> get _headers => {
        'Content-Type': 'application/json',
        if (kVideoServiceSecret.isNotEmpty) 'X-Video-Secret': kVideoServiceSecret,
      };

  static String _detail(http.Response r) {
    try {
      final d = jsonDecode(utf8.decode(r.bodyBytes));
      if (d is Map && d['detail'] != null) return d['detail'].toString();
    } catch (_) {}
    return 'HTTP ${r.statusCode}';
  }

  /// Creates a video job on the video server, waits for it, returns the MP4 bytes.
  /// [onStatus] gets 'queued' | 'processing' | 'downloading' while waiting.
  static Future<List<int>> generate(
    String topic, {
    required bool isArabic,
    void Function(String status)? onStatus,
    Duration maxWait = const Duration(minutes: 10),
  }) async {
    // First call can be slow: Render free servers need ~30-60s to wake up.
    String baseUrl = kVideoWorkerUrl;
    var start = await http
        .post(
          Uri.parse('$baseUrl/video/jobs'),
          headers: _headers,
          body: jsonEncode({'topic': topic, 'lang': isArabic ? 'ar' : 'en'}),
        )
        .timeout(const Duration(seconds: 120));
    if (start.statusCode == 404 && kChatBackendUrl != kVideoWorkerUrl) {
      baseUrl = kChatBackendUrl;
      start = await http
          .post(
            Uri.parse('$baseUrl/video/jobs'),
            headers: _headers,
            body: jsonEncode({'topic': topic, 'lang': isArabic ? 'ar' : 'en'}),
          )
          .timeout(const Duration(seconds: 120));
    }
    if (start.statusCode != 200) {
      final errMsg = _detail(start);
      if (start.statusCode == 404) {
        throw VideoApiException('Video endpoint not found (404). Check VIDEO_URL or start video_server.');
      }
      throw VideoApiException(errMsg);
    }

    final first = jsonDecode(utf8.decode(start.bodyBytes)) as Map<String, dynamic>;
    final rawFirstDl = first['download_url']?.toString();
    String? downloadUrl = (rawFirstDl == null || rawFirstDl.isEmpty || rawFirstDl == 'null' || rawFirstDl == 'None') ? null : rawFirstDl;
    final jobId = first['job_id']?.toString();

    final deadline = DateTime.now().add(maxWait);
    while (downloadUrl == null || downloadUrl.isEmpty) {
      if (jobId == null) throw VideoApiException('Server did not return a job id');
      if (DateTime.now().isAfter(deadline)) {
        throw VideoApiException('Video generation timed out');
      }
      await Future.delayed(const Duration(seconds: 3));
      final st = await http
          .get(Uri.parse('$baseUrl/video/jobs/$jobId'), headers: _headers)
          .timeout(const Duration(seconds: 30));
      if (st.statusCode == 404) {
        throw VideoApiException('The video server restarted; please try again');
      }
      if (st.statusCode != 200) throw VideoApiException(_detail(st));
      final j = jsonDecode(utf8.decode(st.bodyBytes)) as Map<String, dynamic>;
      final status = (j['status'] ?? '').toString();
      onStatus?.call(status);
      if (status == 'completed') {
        final rawJobDl = j['download_url']?.toString();
        final ckVal = (j['cache_key'] ?? jobId).toString();
        downloadUrl = (rawJobDl == null || rawJobDl.isEmpty || rawJobDl == 'null' || rawJobDl == 'None') ? '/video/file/$ckVal' : rawJobDl;
      } else if (status == 'failed' || status == 'error') {
        throw VideoApiException((j['error'] ?? 'Video generation failed').toString());
      }
    }

    onStatus?.call('downloading');
    final file = await http
        .get(Uri.parse(downloadUrl.startsWith('http://') || downloadUrl.startsWith('https://') ? downloadUrl : '${baseUrl.endsWith('/') ? baseUrl.substring(0, baseUrl.length - 1) : baseUrl}${downloadUrl.startsWith('/') ? downloadUrl : '/$downloadUrl'}'))
        .timeout(const Duration(minutes: 5));
    if (file.statusCode != 200 || file.bodyBytes.isEmpty) {
      throw VideoApiException('Could not download the video (${file.statusCode})');
    }
    return file.bodyBytes;
  }
}

class VoiceApi {
  /// Sends a recorded WAV to the chat server's /transcribe (Gemini). Returns '' on failure.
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
