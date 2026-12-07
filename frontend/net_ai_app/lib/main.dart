import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:math' as math;
import 'dart:typed_data';

import 'package:file_picker/file_picker.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:http/http.dart' as http;
import 'package:shared_preferences/shared_preferences.dart';

const String kDefaultBackendUrl = 'https://net-ai.onrender.com';
const int kMaxImagesPerMessage = 3;

void main() {
  WidgetsFlutterBinding.ensureInitialized();
  runApp(const NetAiApp());
}

bool _hasArabicChars(String text) {
  for (final code in text.runes) {
    if ((code >= 0x0600 && code <= 0x06FF) ||
        (code >= 0x0750 && code <= 0x077F) ||
        (code >= 0x08A0 && code <= 0x08FF) ||
        (code >= 0xFB50 && code <= 0xFDFF) ||
        (code >= 0xFE70 && code <= 0xFEFF)) {
      return true;
    }
  }
  return false;
}

TextDirection _detectTextDirection(String text, {required bool fallbackArabic}) {
  final trimmed = text.trim();
  if (trimmed.isEmpty) {
    return fallbackArabic ? TextDirection.rtl : TextDirection.ltr;
  }
  if (_hasArabicChars(trimmed)) {
    return TextDirection.rtl;
  }
  return TextDirection.ltr;
}

String _cleanDisplayText(String raw) {
  var out = raw.replaceAll('\r\n', '\n');
  out = out.replaceAllMapped(RegExp(r'^#{1,6}\s*(.+)\$', multiLine: true), (m) => m.group(1) ?? '');
  out = out.replaceAll('**', '');
  out = out.replaceAll('__', '');
  out = out.replaceAllMapped(RegExp(r'^\s*\*+\s+', multiLine: true), (_) => '• ');
  out = out.replaceAll('*', '');
  out = out.replaceAllMapped(RegExp(r'`([^`\n]+)`'), (m) => m.group(1) ?? '');
  out = out.replaceAll(RegExp(r'\n{3,}'), '\n\n');
  return out.trim();
}

Uint8List _buildWavBytes(List<int> pcmBytes, {int sampleRate = 16000, int channels = 1}) {
  final byteRate = sampleRate * channels * 2;
  final blockAlign = channels * 2;
  final dataLen = pcmBytes.length;
  final header = ByteData(44);

  void writeAscii(int offset, String s) {
    for (var i = 0; i < s.length; i++) {
      header.setUint8(offset + i, s.codeUnitAt(i));
    }
  }

  writeAscii(0, 'RIFF');
  header.setUint32(4, 36 + dataLen, Endian.little);
  writeAscii(8, 'WAVE');
  writeAscii(12, 'fmt ');
  header.setUint32(16, 16, Endian.little);
  header.setUint16(20, 1, Endian.little);
  header.setUint16(22, channels, Endian.little);
  header.setUint32(24, sampleRate, Endian.little);
  header.setUint32(28, byteRate, Endian.little);
  header.setUint16(32, blockAlign, Endian.little);
  header.setUint16(34, 16, Endian.little);
  writeAscii(36, 'data');
  header.setUint32(40, dataLen, Endian.little);

  final out = BytesBuilder(copy: false)
    ..add(header.buffer.asUint8List())
    ..add(pcmBytes);
  return out.takeBytes();
}

class _MessageSegment {
  final bool isMermaid;
  final String content;

  const _MessageSegment({required this.isMermaid, required this.content});
}

List<_MessageSegment> _splitMermaidSegments(String rawText) {
  final pattern = RegExp(r'```mermaid\s*([\s\S]*?)```', multiLine: true);
  final matches = pattern.allMatches(rawText).toList();
  if (matches.isEmpty) {
    final cleaned = _cleanDisplayText(rawText);
    return cleaned.isEmpty ? [] : [_MessageSegment(isMermaid: false, content: cleaned)];
  }

  final segments = <_MessageSegment>[];
  var cursor = 0;
  for (final m in matches) {
    if (m.start > cursor) {
      final before = _cleanDisplayText(rawText.substring(cursor, m.start));
      if (before.isNotEmpty) {
        segments.add(_MessageSegment(isMermaid: false, content: before));
      }
    }
    final code = (m.group(1) ?? '').trim();
    if (code.isNotEmpty) {
      segments.add(_MessageSegment(isMermaid: true, content: code));
    }
    cursor = m.end;
  }
  if (cursor < rawText.length) {
    final after = _cleanDisplayText(rawText.substring(cursor));
    if (after.isNotEmpty) {
      segments.add(_MessageSegment(isMermaid: false, content: after));
    }
  }
  return segments;
}

class _SeqStep {
  final String from;
  final String to;
  final String label;
  final bool dashed;

  const _SeqStep({
    required this.from,
    required this.to,
    required this.label,
    this.dashed = false,
  });
}

class _ParsedSeq {
  final List<String> actors;
  final List<_SeqStep> steps;

  const _ParsedSeq({required this.actors, required this.steps});
}

_ParsedSeq? _tryParseSequence(String code) {
  final lines = code
      .split('\n')
      .map((l) => l.trim())
      .where((l) => l.isNotEmpty && !l.startsWith('%%'))
      .toList();
  if (!lines.any((l) => l.startsWith('sequenceDiagram'))) return null;

  final actors = <String>[];
  final steps = <_SeqStep>[];

  void addActor(String name) {
    final clean = name.trim();
    if (clean.isNotEmpty && !actors.contains(clean)) actors.add(clean);
  }

  for (final line in lines) {
    if (line.startsWith('sequenceDiagram') || line.startsWith('autonumber')) continue;
    if (line.startsWith('participant ')) {
      addActor(line.replaceFirst('participant ', ''));
      continue;
    }
    final m = RegExp(r'^([A-Za-z0-9_\-]+)\s*(->>|-->>|->|-->)\s*([A-Za-z0-9_\-]+)\s*:?\s*(.*)$')
        .firstMatch(line);
    if (m != null) {
      final a = m.group(1)!.trim();
      final arrow = m.group(2)!;
      final b = m.group(3)!.trim();
      final lbl = (m.group(4) ?? '').trim();
      addActor(a);
      addActor(b);
      steps.add(_SeqStep(from: a, to: b, label: lbl, dashed: arrow.contains('--')));
    }
  }

  if (actors.length < 2 || steps.isEmpty) return null;
  return _ParsedSeq(actors: actors, steps: steps);
}

List<String> _extractFlowNodes(String code) {
  final nodes = <String>[];
  void addClean(String raw) {
    final s = raw
        .replaceAll(RegExp(r'\[.*?\]|\(.*?\)|\{.*?\}'), '')
        .replaceAll(RegExp(r'["`]'), '')
        .trim();
    if (s.isNotEmpty && !nodes.contains(s)) {
      nodes.add(s);
    }
  }

  for (final rawLine in code.split('\n')) {
    final line = rawLine.trim();
    if (line.isEmpty ||
        line.startsWith('%%') ||
        line.startsWith('flowchart') ||
        line.startsWith('graph') ||
        line.startsWith('sequenceDiagram') ||
        line.startsWith('end')) {
      continue;
    }
    final m = RegExp(r'^(.+?)\s*(?:-->|---|==>|->>|-->>|-\.->)\s*(?:\|[^|]+\|\s*)?(.+)$')
        .firstMatch(line);
    if (m != null) {
      addClean(m.group(1)!);
      var right = m.group(2)!;
      final colon = right.indexOf(':');
      if (colon > 0 && colon < 20) right = right.substring(0, colon);
      addClean(right);
    } else {
      addClean(line);
    }
  }
  return nodes;
}

class _SequenceDiagramPainter extends CustomPainter {
  final _ParsedSeq seq;
  final bool isDark;

  _SequenceDiagramPainter({required this.seq, required this.isDark});

  @override
  void paint(Canvas canvas, Size size) {
    final boxFill = isDark ? const Color(0xFF172630) : Colors.white;
    final accent = isDark ? const Color(0xFF2DD4BF) : const Color(0xFF0F766E);
    final textColor = isDark ? const Color(0xFFE6EDF3) : const Color(0xFF102A27);
    final arrowColor = isDark ? const Color(0xFFCBD5E1) : const Color(0xFF1E293B);

    final boxPaint = Paint()
      ..color = boxFill
      ..style = PaintingStyle.fill;
    final borderPaint = Paint()
      ..color = accent
      ..style = PaintingStyle.stroke
      ..strokeWidth = 1.6;
    final arrowPaint = Paint()
      ..color = arrowColor
      ..style = PaintingStyle.stroke
      ..strokeWidth = 1.6;

    final count = seq.actors.length;
    final colW = size.width / count;
    const topY = 16.0;
    const boxH = 34.0;
    const rowH = 54.0;
    final bottomY = topY + boxH + 14 + seq.steps.length * rowH + 10;

    final centers = <String, double>{};
    for (var i = 0; i < count; i++) {
      final cx = colW * i + colW / 2;
      centers[seq.actors[i]] = cx;
      final boxW = (colW - 24).clamp(70.0, 140.0);
      final rect = RRect.fromRectAndRadius(
        Rect.fromCenter(center: Offset(cx, topY + boxH / 2), width: boxW, height: boxH),
        const Radius.circular(8),
      );
      canvas.drawRRect(rect, boxPaint);
      canvas.drawRRect(rect, borderPaint);

      _drawText(
        canvas,
        seq.actors[i],
        Offset(cx, topY + boxH / 2),
        maxWidth: boxW - 8,
        color: textColor,
        fontSize: 12,
        bold: true,
      );

      canvas.drawLine(
        Offset(cx, topY + boxH),
        Offset(cx, bottomY),
        Paint()
          ..color = accent.withValues(alpha: 0.35)
          ..strokeWidth = 1.2,
      );
    }

    var y = topY + boxH + 26;
    for (final st in seq.steps) {
      final x1 = centers[st.from] ?? (size.width * 0.25);
      final x2 = centers[st.to] ?? (size.width * 0.75);
      canvas.drawLine(Offset(x1, y), Offset(x2, y), arrowPaint);

      final dir = x2 >= x1 ? 1.0 : -1.0;
      canvas.drawLine(Offset(x2, y), Offset(x2 - 7 * dir, y - 4.5), arrowPaint);
      canvas.drawLine(Offset(x2, y), Offset(x2 - 7 * dir, y + 4.5), arrowPaint);

      if (st.label.isNotEmpty) {
        _drawText(
          canvas,
          st.label,
          Offset((x1 + x2) / 2, y - 13),
          maxWidth: (x2 - x1).abs().clamp(80.0, 260.0),
          color: textColor,
          fontSize: 11.5,
          bold: false,
        );
      }
      y += rowH;
    }
  }

  void _drawText(
    Canvas canvas,
    String text,
    Offset center, {
    required double maxWidth,
    required Color color,
    required double fontSize,
    required bool bold,
  }) {
    final tp = TextPainter(
      text: TextSpan(
        text: text,
        style: TextStyle(
          color: color,
          fontSize: fontSize,
          fontWeight: bold ? FontWeight.bold : FontWeight.normal,
        ),
      ),
      textDirection: TextDirection.ltr,
      maxLines: 1,
      ellipsis: '...',
    )..layout(maxWidth: maxWidth);
    tp.paint(canvas, Offset(center.dx - tp.width / 2, center.dy - tp.height / 2));
  }

  @override
  bool shouldRepaint(covariant _SequenceDiagramPainter oldDelegate) =>
      oldDelegate.seq != seq || oldDelegate.isDark != isDark;
}

class _StaticVoiceColorBars extends StatelessWidget {
  final bool isSpeaking;

  const _StaticVoiceColorBars({required this.isSpeaking});

  @override
  

  Widget build(BuildContext context) {
    const darkGray = Color(0xFF475569);
    const brightWhite = Color(0xFFFFFFFF);
    final barColor = isSpeaking ? brightWhite : darkGray;
    const heights = [6.0, 11.0, 16.0, 19.0, 15.0, 10.0, 6.0];

    return Row(
      mainAxisSize: MainAxisSize.min,
      children: List.generate(heights.length, (i) {
        return Container(
          width: 3.5,
          height: heights[i],
          margin: const EdgeInsets.symmetric(horizontal: 1.8),
          decoration: BoxDecoration(
            color: barColor,
            borderRadius: BorderRadius.circular(3),
          ),
        );
      }),
    );
  }
}

String _buildSmartTitle(String question, {required bool isArabic, int imageCount = 0}) {
  final q = question.toLowerCase().trim();
  final arQuestion = _hasArabicChars(question);

  if (q.isEmpty && imageCount > 0) {
    return (arQuestion || isArabic)
        ? (imageCount == 1 ? 'سؤال من صورة' : 'سؤال من $imageCount صور')
        : (imageCount == 1 ? 'Question from Image' : 'Question from $imageCount Images');
  }

  final hasTransport = q.contains('tcp') ||
      q.contains('udp') ||
      q.contains('نقل') ||
      q.contains('transport') ||
      q.contains('مؤقت') ||
      q.contains('إعادة إرسال') ||
      q.contains('rdt');

  final hasNetwork = q.contains('subnet') ||
      q.contains('routing') ||
      q.contains('router') ||
      q.contains('راوتر') ||
      q.contains('توجيه') ||
      q.contains('cidr') ||
      q.contains('ip');

  if (hasTransport && hasNetwork) {
    return arQuestion || isArabic
        ? 'تكامل النقل والراوتر'
        : 'Transport & Router Integration';
  }
  if (hasTransport) {
    return arQuestion || isArabic ? 'بروتوكولات وموثوقية النقل' : 'Transport & Reliability';
  }
  if (hasNetwork) {
    return arQuestion || isArabic ? 'التوجيه وعنونة الشبكة' : 'Routing & Addressing';
  }
  if (q.contains('syllabus') ||
      q.contains('سيلابس') ||
      q.contains('مادة') ||
      q.contains('عرفني')) {
    return arQuestion || isArabic ? 'نظرة على مادة NES 312' : 'NES 312 Overview';
  }

  final cleanedWords = question
      .replaceAll(RegExp(r'[؟?!.,،:؛()\[\]"\x27]'), ' ')
      .split(RegExp(r'\s+'))
      .where((w) => w.trim().length > 1)
      .take(4)
      .join(' ')
      .trim();

  if (cleanedWords.isNotEmpty) {
    return cleanedWords;
  }
  return (arQuestion || isArabic) ? 'نقاش شبكات' : 'Network Discussion';
}

class ChatMessage {
  final String id;
  final String text;
  final bool isUser;
  final List<String> imagePaths;
  final DateTime createdAt;

  ChatMessage({
    required this.id,
    required this.text,
    required this.isUser,
    List<String>? imagePaths,
    String? singleImagePath,
    DateTime? createdAt,
  })  : imagePaths = imagePaths ??
            (singleImagePath != null && singleImagePath.isNotEmpty
                ? [singleImagePath]
                : []),
        createdAt = createdAt ?? DateTime.now();

  Map<String, dynamic> toJson() => {
        'id': id,
        'text': text,
        'isUser': isUser,
        'imagePaths': imagePaths,
        'createdAt': createdAt.toIso8601String(),
      };

  factory ChatMessage.fromJson(Map<String, dynamic> json) {
    final listFromJson = ((json['imagePaths'] as List?) ?? const [])
        .map((e) => e.toString())
        .where((p) => p.trim().isNotEmpty)
        .toList();
    final legacyPath = json['imagePath'] as String?;
    final mergedPaths = listFromJson.isNotEmpty
        ? listFromJson.take(kMaxImagesPerMessage).toList()
        : (legacyPath != null && legacyPath.trim().isNotEmpty
            ? [legacyPath]
            : <String>[]);

    return ChatMessage(
      id: (json['id'] ?? '').toString(),
      text: (json['text'] ?? '').toString(),
      isUser: json['isUser'] == true,
      imagePaths: mergedPaths,
      createdAt: DateTime.tryParse((json['createdAt'] ?? '').toString()) ?? DateTime.now(),
    );
  }
}

class ChatSession {
  final String id;
  String title;
  final List<ChatMessage> messages;
  final DateTime updatedAt;

  ChatSession({
    required this.id,
    required this.title,
    List<ChatMessage>? messages,
    DateTime? updatedAt,
  })  : messages = messages ?? [],
        updatedAt = updatedAt ?? DateTime.now();

  Map<String, dynamic> toJson() => {
        'id': id,
        'title': title,
        'messages': messages.map((m) => m.toJson()).toList(),
        'updatedAt': updatedAt.toIso8601String(),
      };

  factory ChatSession.fromJson(Map<String, dynamic> json) {
    final rawMsgs = (json['messages'] as List?) ?? const [];
    return ChatSession(
      id: (json['id'] ?? '').toString(),
      title: (json['title'] ?? '').toString(),
      messages: rawMsgs
          .whereType()
          .map((m) => ChatMessage.fromJson(Map<String, dynamic>.from(m)))
          .toList(),
      updatedAt: DateTime.tryParse((json['updatedAt'] ?? '').toString()) ?? DateTime.now(),
    );
  }
}

class NetAiApp extends StatefulWidget {
  const NetAiApp({super.key});

  @override
  State<NetAiApp> createState() => _NetAiAppState();
}

class _NetAiAppState extends State<NetAiApp> {
  static const _prefDarkKey = 'net_ai_pref_dark_v1';
  static const _prefArabicKey = 'net_ai_pref_arabic_v1';

  bool _isDark = false;
  bool _isArabic = true;
  bool _prefsLoaded = false;

  @override
  void initState() {
    super.initState();
    _loadPrefs();
  }

  Future<void> _loadPrefs() async {
    final prefs = await SharedPreferences.getInstance();
    if (!mounted) return;
    setState(() {
      _isDark = prefs.getBool(_prefDarkKey) ?? false;
      _isArabic = prefs.getBool(_prefArabicKey) ?? true;
      _prefsLoaded = true;
    });
  }

  Future<void> _toggleTheme() async {
    final next = !_isDark;
    setState(() => _isDark = next);
    final prefs = await SharedPreferences.getInstance();
    await prefs.setBool(_prefDarkKey, next);
  }

  Future<void> _toggleLang() async {
    final next = !_isArabic;
    setState(() => _isArabic = next);
    final prefs = await SharedPreferences.getInstance();
    await prefs.setBool(_prefArabicKey, next);
  }

  @override
  Widget build(BuildContext context) {
    final lightScheme = ColorScheme.fromSeed(
      seedColor: const Color(0xFF0F766E),
      brightness: Brightness.light,
    );
    final darkScheme = ColorScheme.fromSeed(
      seedColor: const Color(0xFF14B8A6),
      brightness: Brightness.dark,
    );

    final dir = _isArabic ? TextDirection.rtl : TextDirection.ltr;

    return Directionality(
      textDirection: dir,
      child: MaterialApp(
        debugShowCheckedModeBanner: false,
        title: 'net.AI',
        themeMode: _isDark ? ThemeMode.dark : ThemeMode.light,
        theme: ThemeData(
          useMaterial3: true,
          colorScheme: lightScheme,
          scaffoldBackgroundColor: const Color(0xFFF5F7F8),
        ),
        darkTheme: ThemeData(
          useMaterial3: true,
          colorScheme: darkScheme,
          scaffoldBackgroundColor: const Color(0xFF0E1418),
        ),
        home: _prefsLoaded
            ? ChatHomeScreen(
                isDark: _isDark,
                isArabic: _isArabic,
                backendUrl: kDefaultBackendUrl,
                onToggleTheme: _toggleTheme,
                onToggleLang: _toggleLang,
              )
            : const Scaffold(
                body: Center(child: CircularProgressIndicator()),
              ),
      ),
    );
  }
}

class ChatHomeScreen extends StatefulWidget {
  final bool isDark;
  final bool isArabic;
  final String backendUrl;
  final VoidCallback onToggleTheme;
  final VoidCallback onToggleLang;

  const ChatHomeScreen({
    super.key,
    required this.isDark,
    required this.isArabic,
    required this.backendUrl,
    required this.onToggleTheme,
    required this.onToggleLang,
  });

  @override
  State<ChatHomeScreen> createState() => _ChatHomeScreenState();
}

class _ChatHomeScreenState extends State<ChatHomeScreen> {
  static const _sessionsPrefKey = 'net_ai_sessions_v1';

  final TextEditingController _msgController = TextEditingController();
  final ScrollController _scrollController = ScrollController();
  final FocusNode _msgFocusNode = FocusNode();

  List<ChatSession> _sessions = [];
  String _activeSessionId = '';
  bool _sidebarOpen = true;
  final List<String> _attachedImagePaths = [];
  final Set<String> _showRawMermaidIds = {};
  bool _isSending = false;
  bool _isConnected = true;

  // تسجيل صوتي فعلي: رمادي غامق في الصمت، وأبيض أثناء الكلام
  bool _isRecordingVoice = false;
  bool _isTranscribing = false;
  bool _isSpeakingNow = false;
  Process? _recProcess;
  StreamSubscription<List<int>>? _recSub;
  final List<int> _recordedPcmBytes = [];

  // حالة صفحة الكويزات
  bool _showQuizView = false;
  int _quizCount = 5;
  String _quizDifficulty = 'medium';
  String _quizType = 'mixed';
  String _quizChaptersMode = 'all';
  final TextEditingController _quizChaptersCtrl = TextEditingController();
  bool _isGeneratingQuiz = false;
  String? _quizError;
  String? _quizErrorKind;
  List<dynamic> _quizQuestions = [];
  final Map<int, String> _selectedMcqAnswers = {};
  final Set<int> _revealedAnswers = {};

  String _t(String ar, String en) => widget.isArabic ? ar : en;

  String? _resolveQuizErrorText() {
    if (_quizErrorKind == 'missing_chapter') {
      return _t(
        'يرجى تحديد رقم الشابتر، مثل: شابتر 1 أو شابتر 2',
        'Please specify a chapter number, such as Chapter 1 or Chapter 2',
      );
    }
    if (_quizErrorKind != null && _quizErrorKind!.startsWith('invalid_chapter:')) {
      final badNum = _quizErrorKind!.split(':').last;
      return _t(
        'الشابتر $badNum غير موجود، الشابترات المتاحة هي من 1 إلى 6 فقط',
        'Chapter $badNum does not exist. Available chapters are 1 to 6 only',
      );
    }
    return _quizError;
  }


  @override
  void initState() {
    super.initState();
    _msgController.addListener(() {
      if (mounted) setState(() {});
    });
    _initSessions();
    _checkHealth();
  }

  @override
  void dispose() {
    _stopRecProcessQuietly();
    _msgFocusNode.dispose();
    _quizChaptersCtrl.dispose();
    _msgController.dispose();
    _scrollController.dispose();
    super.dispose();
  }

  void _stopRecProcessQuietly() {
    try {
      _recSub?.cancel();
    } catch (_) {}
    _recSub = null;
    try {
      _recProcess?.kill(ProcessSignal.sigint);
    } catch (_) {}
    _recProcess = null;
  }

  Future<String?> _findRecorderBinary() async {
    if (!Platform.isLinux) return null;
    for (final bin in ['arecord', 'parecord']) {
      try {
        final res = await Process.run('which', [bin]);
        if (res.exitCode == 0 && res.stdout.toString().trim().isNotEmpty) {
          return bin;
        }
      } catch (_) {}
    }
    return null;
  }

  void _onAudioChunk(List<int> chunk) {
    _recordedPcmBytes.addAll(chunk);
    if (chunk.length < 4 || !_isRecordingVoice) return;

    double sumSq = 0;
    int count = 0;
    for (var i = 0; i + 1 < chunk.length; i += 2) {
      int sample = chunk[i] | (chunk[i + 1] << 8);
      if (sample >= 32768) sample -= 65536;
      final norm = sample / 32768.0;
      sumSq += norm * norm;
      count++;
    }
    if (count == 0) return;

    final rms = math.sqrt(sumSq / count);
    final speaking = rms > 0.025;
    if (speaking != _isSpeakingNow && mounted) {
      setState(() => _isSpeakingNow = speaking);
    }
  }

  Future<void> _startMicRecording() async {
    if (_isRecordingVoice || _isSending || _isTranscribing) return;
    _recordedPcmBytes.clear();
    setState(() {
      _isSpeakingNow = false;
      _isRecordingVoice = true;
    });

    final recorder = await _findRecorderBinary();
    if (recorder != null) {
      try {
        final args = recorder == 'arecord'
            ? ['-q', '-f', 'S16_LE', '-r', '16000', '-c', '1', '-t', 'raw']
            : ['--raw', '--format=s16le', '--rate=16000', '--channels=1'];
        final proc = await Process.start(recorder, args);
        _recProcess = proc;
        _recSub = proc.stdout.listen(_onAudioChunk);
      } catch (_) {}
    }
  }

  Future<String> _stopMicAndTranscribe() async {
    _stopRecProcessQuietly();
    await Future.delayed(const Duration(milliseconds: 120));
    final pcmCopy = List<int>.from(_recordedPcmBytes);
    _recordedPcmBytes.clear();

    if (mounted) {
      setState(() {
        _isRecordingVoice = false;
        _isSpeakingNow = false;
        _isTranscribing = pcmCopy.length > 800;
      });
    }

    if (pcmCopy.length <= 800) {
      if (mounted) setState(() => _isTranscribing = false);
      return '';
    }

    try {
      final wavBytes = _buildWavBytes(pcmCopy, sampleRate: 16000, channels: 1);
      final resp = await http
          .post(
            Uri.parse('${widget.backendUrl}/transcribe'),
            headers: {'Content-Type': 'application/json'},
            body: jsonEncode({
              'audio_base64': base64Encode(wavBytes),
              'mime_type': 'audio/wav',
              'lang': widget.isArabic ? 'ar' : 'en',
            }),
          )
          .timeout(const Duration(seconds: 45));

      if (resp.statusCode == 200) {
        final data = jsonDecode(resp.body);
        return (data is Map ? (data['text'] ?? '') : '').toString().trim();
      }
    } catch (_) {
    } finally {
      if (mounted) setState(() => _isTranscribing = false);
    }
    return '';
  }

  Future<void> _toggleMicRecording() async {
    if (_isSending || _isTranscribing) return;
    if (!_isRecordingVoice) {
      await _startMicRecording();
      return;
    }

    final spokenText = await _stopMicAndTranscribe();
    if (!mounted) return;
    if (spokenText.isNotEmpty) {
      final current = _msgController.text.trim();
      _msgController.text = current.isEmpty ? spokenText : '$current $spokenText';
      _msgController.selection = TextSelection.fromPosition(
        TextPosition(offset: _msgController.text.length),
      );
      _msgFocusNode.requestFocus();
    }
  }

  void _insertNewLineInInput() {
    final text = _msgController.text;
    final sel = _msgController.selection;
    final start = sel.isValid ? sel.start : text.length;
    final end = sel.isValid ? sel.end : text.length;
    final nextText = text.replaceRange(start, end, '\n');
    _msgController.value = TextEditingValue(
      text: nextText,
      selection: TextSelection.collapsed(offset: start + 1),
    );
  }

  Future<void> _initSessions() async {
    final prefs = await SharedPreferences.getInstance();
    final raw = prefs.getString(_sessionsPrefKey);
    List<ChatSession> loaded = [];
    if (raw != null && raw.trim().isNotEmpty) {
      try {
        final decoded = jsonDecode(raw) as List;
        loaded = decoded
            .whereType()
            .map((e) => ChatSession.fromJson(Map<String, dynamic>.from(e)))
            .where((s) => s.messages.isNotEmpty)
            .toList();
      } catch (_) {}
    }

    if (!mounted) return;
    final freshId = DateTime.now().microsecondsSinceEpoch.toString();
    final freshSession = ChatSession(
      id: freshId,
      title: _t('محادثة جديدة', 'New Chat'),
    );

    setState(() {
      _sessions = [freshSession, ...loaded];
      _activeSessionId = freshSession.id;
      _showQuizView = false;
    });
  }

  Future<void> _saveSessions() async {
    final prefs = await SharedPreferences.getInstance();
    final nonEmpty = _sessions.where((s) => s.messages.isNotEmpty).toList();
    await prefs.setString(
      _sessionsPrefKey,
      jsonEncode(nonEmpty.map((s) => s.toJson()).toList()),
    );
  }

  void _createNewSession({bool switchToChat = true}) {
    final existingEmpty = _sessions.where((s) => s.messages.isEmpty).toList();
    if (existingEmpty.isNotEmpty) {
      setState(() {
        _activeSessionId = existingEmpty.first.id;
        _attachedImagePaths.clear();
        if (switchToChat) {
          _showQuizView = false;
        }
      });
      return;
    }

    final id = DateTime.now().microsecondsSinceEpoch.toString();
    final session = ChatSession(
      id: id,
      title: _t('محادثة جديدة', 'New Chat'),
    );
    setState(() {
      _sessions.insert(0, session);
      _activeSessionId = id;
      _attachedImagePaths.clear();
      if (switchToChat) {
        _showQuizView = false;
      }
    });
    _saveSessions();
  }

  ChatSession get _currentSession {
    for (final s in _sessions) {
      if (s.id == _activeSessionId) return s;
    }
    if (_sessions.isNotEmpty) return _sessions.first;
    final fallback = ChatSession(
      id: 'default',
      title: _t('محادثة جديدة', 'New Chat'),
    );
    _sessions.add(fallback);
    _activeSessionId = fallback.id;
    return fallback;
  }

  Future<void> _checkHealth() async {
    try {
      final resp = await http
          .get(Uri.parse('${widget.backendUrl}/health'))
          .timeout(const Duration(seconds: 4));
      if (!mounted) return;
      setState(() => _isConnected = resp.statusCode == 200);
    } catch (_) {
      if (!mounted) return;
      setState(() => _isConnected = false);
    }
  }

  void _notifyMaxImagesReached() {
    if (!mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(
        content: Text(
          _t(
            'الحد الأقصى 3 صور في الرسالة الواحدة؛ يمكنك إرسال صور إضافية في الرسالة التالية.',
            'Maximum 3 images per message; you can send more in the next message.',
          ),
        ),
        duration: const Duration(seconds: 2),
      ),
    );
  }

  void _addImagesToMessage(Iterable<String> paths) {
    final remaining = kMaxImagesPerMessage - _attachedImagePaths.length;
    if (remaining <= 0) {
      _notifyMaxImagesReached();
      return;
    }
    final incoming = paths
        .map((p) => p.trim())
        .where((p) => p.isNotEmpty && !_attachedImagePaths.contains(p))
        .toList();
    if (incoming.isEmpty) return;

    final allowed = incoming.take(remaining).toList();
    setState(() {
      _attachedImagePaths.addAll(allowed);
    });
    if (incoming.length > remaining) {
      _notifyMaxImagesReached();
    }
  }

  Future<void> _pickImage() async {
    if (_attachedImagePaths.length >= kMaxImagesPerMessage) {
      _notifyMaxImagesReached();
      return;
    }
    final files = await FilePicker.pickFiles(type: FileType.image);
    if (files != null && files.isNotEmpty) {
      final selectedPaths = files
          .map((f) => f.path)
          .whereType<String>()
          .where((p) => p.isNotEmpty);
      _addImagesToMessage(selectedPaths);
    }
  }

  Future<void> _pasteClipboardImage() async {
    if (_attachedImagePaths.length >= kMaxImagesPerMessage) {
      _notifyMaxImagesReached();
      return;
    }
    try {
      if (Platform.isLinux) {
        final targetsRes = await Process.run(
          'xclip',
          ['-selection', 'clipboard', '-t', 'TARGETS', '-o'],
        );
        if (targetsRes.exitCode == 0 &&
            targetsRes.stdout.toString().contains('image/png')) {
          final imgRes = await Process.run(
            'xclip',
            ['-selection', 'clipboard', '-t', 'image/png', '-o'],
            stdoutEncoding: null,
          );
          if (imgRes.exitCode == 0 && imgRes.stdout is List<int>) {
            final bytes = imgRes.stdout as List<int>;
            if (bytes.isNotEmpty) {
              final tmpPath =
                  '${Directory.systemTemp.path}/net_ai_paste_${DateTime.now().microsecondsSinceEpoch}.png';
              await File(tmpPath).writeAsBytes(bytes);
              _addImagesToMessage([tmpPath]);
            }
          }
        }
      }
    } catch (_) {}
  }

  void _scrollToBottom() {
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (_scrollController.hasClients) {
        _scrollController.animateTo(
          _scrollController.position.maxScrollExtent + 120,
          duration: const Duration(milliseconds: 220),
          curve: Curves.easeOut,
        );
      }
    });
  }

  Future<void> _dispatchQuestion({
    required String text,
    required List<String> imagePaths,
    required bool appendUserBubble,
  }) async {
    final session = _currentSession;
    final wasEmpty = session.messages.isEmpty;

    if (appendUserBubble) {
      setState(() {
        _isSending = true;
        session.messages.add(
          ChatMessage(
            id: '${DateTime.now().microsecondsSinceEpoch}_u',
            text: text,
            isUser: true,
            imagePaths: imagePaths,
          ),
        );
        if (wasEmpty) {
          session.title = _buildSmartTitle(
            text,
            isArabic: widget.isArabic,
            imageCount: imagePaths.length,
          );
        }
        _attachedImagePaths.clear();
      });
      _msgController.clear();
      _scrollToBottom();
      await _saveSessions();
    } else {
      setState(() => _isSending = true);
    }

    final encodedImages = <String>[];
    for (final p in imagePaths.take(kMaxImagesPerMessage)) {
      try {
        final bytes = await File(p).readAsBytes();
        encodedImages.add(base64Encode(bytes));
      } catch (_) {}
    }

    try {
      final sessionHistory = >[];
      try {
        final rawMsgs = (_activeSession?['messages'] as List?) ?? const [];
        for (final m in rawMsgs) {
          if (m is Map) {
            final isUser = m['isUser'] == true || m['role'] == 'user';
            final content = (m['text'] ?? m['content'] ?? '').toString().trim();
            if (content.isNotEmpty) {
              sessionHistory.add({
                'role': isUser ? 'user' : 'assistant',
                'content': content,
              });
            }
          }
        }
        if (sessionHistory.isNotEmpty && sessionHistory.last['role'] == 'user' && sessionHistory.last['content'] == text) {
          sessionHistory.removeLast();
        }
        if (sessionHistory.length > 24) {
          sessionHistory.removeRange(0, sessionHistory.length - 24);
        }
      } catch (_) {}

      final payload = <String, dynamic>{
        'question': text,
        'top_k': 5,
        'image_base64': encodedImages.isNotEmpty ? encodedImages.first : null,
        if (sessionHistory.isNotEmpty) 'history': sessionHistory,
      };
      if (encodedImages.isNotEmpty) {
        payload['images_base64'] = encodedImages;
      }

      final resp = await http
          .post(
            Uri.parse('${widget.backendUrl}/ask'),
            headers: {'Content-Type': 'application/json'},
            body: jsonEncode(payload),
          )
          .timeout(const Duration(seconds: 90));

      if (!mounted) return;
      if (resp.statusCode == 200) {
        final data = jsonDecode(resp.body);
        String answerText = '';
        if (data is Map) {
          answerText = (data['answer'] ??
                  data['response'] ??
                  data['text'] ??
                  data['result'] ??
                  '')
              .toString();
          if (answerText.trim().isEmpty) {
            answerText = jsonEncode(data);
          }
        } else {
          answerText = data.toString();
        }
        setState(() {
          _isConnected = true;
          session.messages.add(
            ChatMessage(
              id: '${DateTime.now().microsecondsSinceEpoch}_a',
              text: answerText,
              isUser: false,
            ),
          );
          _isSending = false;
        });
      } else {
        setState(() {
          session.messages.add(
            ChatMessage(
              id: '${DateTime.now().microsecondsSinceEpoch}_e',
              text: _t(
                'تعذر الحصول على رد من الخادم (رمز ${resp.statusCode}).',
                'Failed to get response from server (status ${resp.statusCode}).',
              ),
              isUser: false,
            ),
          );
          _isSending = false;
        });
      }
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _isConnected = false;
        session.messages.add(
          ChatMessage(
            id: '${DateTime.now().microsecondsSinceEpoch}_e',
            text: _t('خطأ في الاتصال: $e', 'Connection error: $e'),
            isUser: false,
          ),
        );
        _isSending = false;
      });
    }

    _scrollToBottom();
    await _saveSessions();
  }

  Future<void> _sendMessage() async {
    if (_isSending || _isTranscribing) return;

    if (_isRecordingVoice) {
      final spoken = await _stopMicAndTranscribe();
      if (!mounted) return;
      if (spoken.isNotEmpty) {
        final current = _msgController.text.trim();
        _msgController.text = current.isEmpty ? spoken : '$current $spoken';
      }
    }

    final text = _msgController.text.trim();
    final msgImages = _attachedImagePaths.take(kMaxImagesPerMessage).toList();
    if (text.isEmpty && msgImages.isEmpty) return;

    await _dispatchQuestion(
      text: text,
      imagePaths: msgImages,
      appendUserBubble: true,
    );
  }

  Future<void> _retryFromUserMessage(ChatMessage userMsg) async {
    if (_isSending) return;
    await _dispatchQuestion(
      text: userMsg.text,
      imagePaths: userMsg.imagePaths,
      appendUserBubble: true,
    );
  }

  Future<void> _regenerateLastAnswer() async {
    if (_isSending) return;
    final msgs = _currentSession.messages;
    ChatMessage? lastUser;
    for (var i = msgs.length - 1; i >= 0; i--) {
      if (msgs[i].isUser) {
        lastUser = msgs[i];
        break;
      }
    }
    if (lastUser == null) return;
    await _dispatchQuestion(
      text: lastUser.text,
      imagePaths: lastUser.imagePaths,
      appendUserBubble: true,
    );
  }

  Future<void> _renameSession(ChatSession s) async {
    final ctrl = TextEditingController(text: s.title);
    final nextTitle = await showDialog<String>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: Text(_t('تعديل اسم الشات', 'Rename Chat')),
        content: TextField(
          controller: ctrl,
          autofocus: true,
          textDirection: _detectTextDirection(ctrl.text, fallbackArabic: widget.isArabic),
          decoration: InputDecoration(
            hintText: _t('أدخل اسماً مناسباً', 'Enter a title'),
            border: const OutlineInputBorder(),
          ),
          onSubmitted: (v) => Navigator.pop(ctx, v.trim()),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx),
            child: Text(_t('إلغاء', 'Cancel')),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(ctx, ctrl.text.trim()),
            child: Text(_t('حفظ', 'Save')),
          ),
        ],
      ),
    );
    if (nextTitle != null && nextTitle.isNotEmpty) {
      setState(() => s.title = nextTitle);
      await _saveSessions();
    }
  }

  Future<void> _deleteSession(ChatSession s) async {
    if (_sessions.length <= 1) {
      setState(() {
        s.messages.clear();
        s.title = _t('محادثة جديدة', 'New Chat');
      });
      await _saveSessions();
      return;
    }
    setState(() {
      _sessions.removeWhere((item) => item.id == s.id);
      if (_activeSessionId == s.id) {
        _activeSessionId = _sessions.first.id;
      }
    });
    await _saveSessions();
  }

  Future<void> _generateQuiz() async {
    if (_isGeneratingQuiz) return;
    setState(() {
      _isGeneratingQuiz = true;
      _quizError = null;
      _quizErrorKind = null;
      _quizQuestions = [];
      _selectedMcqAnswers.clear();
      _revealedAnswers.clear();
    });

    try {
      final resp = await http
          .post(
            Uri.parse('${widget.backendUrl}/quiz'),
            headers: {'Content-Type': 'application/json'},
            body: jsonEncode({
              'count': _quizCount,
              'difficulty': _quizDifficulty,
              'question_type': _quizType,
              'chapters_mode': _quizChaptersMode,
              'chapters_text':
                  _quizChaptersMode == 'select' ? _quizChaptersCtrl.text.trim() : '',
              'lang': widget.isArabic ? 'ar' : 'en',
            }),
          )
          .timeout(const Duration(seconds: 90));

      if (!mounted) return;
      if (resp.statusCode == 200) {
        final data = jsonDecode(resp.body) as Map<String, dynamic>;
        final rawList = (data['questions'] as List?) ?? [];
        setState(() {
          _quizQuestions =
              rawList.whereType().map((e) => Map<String, dynamic>.from(e)).toList();
          _isGeneratingQuiz = false;
        });
      } else {
        String serverDetail = '';
        try {
          final errJson = jsonDecode(resp.body);
          if (errJson is Map && errJson['detail'] != null) {
            serverDetail = errJson['detail'].toString().trim();
          }
        } catch (_) {}

        final String friendlyMsg;
        if (resp.statusCode == 400) {
          if (serverDetail.startsWith('INVALID_CHAPTER:')) {
            final numPart = serverDetail.split(':').last.trim();
            _quizErrorKind = 'invalid_chapter:$numPart';
          } else {
            _quizErrorKind = 'missing_chapter';
          }
          friendlyMsg = _resolveQuizErrorText() ?? '';
        } else {
          _quizErrorKind = null;
          if (serverDetail.isNotEmpty) {
            friendlyMsg = serverDetail;
          } else {
            friendlyMsg = _t(
              'فشل توليد الكويز (رمز الحالة ${resp.statusCode}).',
              'Failed to generate quiz (status ${resp.statusCode}).',
            );
          }
        }

        setState(() {
          _quizError = friendlyMsg;
          _isGeneratingQuiz = false;
        });
      }
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _quizError = _t(
          'تعذر الاتصال بالخادم لتوليد الكويز: $e',
          'Could not reach server for quiz: $e',
        );
        _isGeneratingQuiz = false;
      });
    }
  }

  Widget _buildQuizBody() {
    final isDark = widget.isDark;
    return SingleChildScrollView(
      padding: const EdgeInsets.all(20),
      child: Center(
        child: ConstrainedBox(
          constraints: const BoxConstraints(maxWidth: 880),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Row(
                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                children: [
                  Text(
                    _t('مولّد الكويزات (NES 312)', 'Quiz Generator (NES 312)'),
                    style: const TextStyle(fontSize: 20, fontWeight: FontWeight.bold),
                  ),
                  TextButton.icon(
                    onPressed: () => setState(() => _showQuizView = false),
                    icon: const Icon(Icons.chat_bubble_outline, size: 18),
                    label: Text(_t('العودة للشات', 'Back to Chat')),
                  ),
                ],
              ),
              const SizedBox(height: 16),
              Card(
                elevation: 0,
                color: isDark ? const Color(0xFF162028) : Colors.grey.shade50,
                shape: RoundedRectangleBorder(
                  borderRadius: BorderRadius.circular(14),
                  side: BorderSide(color: isDark ? Colors.white12 : Colors.black12),
                ),
                child: Padding(
                  padding: const EdgeInsets.all(16),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      Text(
                        _t('عدد الأسئلة', 'Number of Questions'),
                        style: const TextStyle(fontWeight: FontWeight.w600),
                      ),
                      const SizedBox(height: 8),
                      Wrap(
                        spacing: 8,
                        runSpacing: 8,
                        children: [5, 10, 20, 30].map((n) {
                          return ChoiceChip(
                            label: Text('$n'),
                            selected: _quizCount == n,
                            onSelected: (_) => setState(() => _quizCount = n),
                          );
                        }).toList(),
                      ),
                      const SizedBox(height: 14),
                      Text(
                        _t('مستوى الصعوبة', 'Difficulty'),
                        style: const TextStyle(fontWeight: FontWeight.w600),
                      ),
                      const SizedBox(height: 8),
                      Wrap(
                        spacing: 8,
                        runSpacing: 8,
                        children: [
                          ('easy', _t('سهل', 'Easy')),
                          ('medium', _t('متوسط', 'Medium')),
                          ('hard', _t('صعب', 'Hard')),
                        ].map((entry) {
                          return ChoiceChip(
                            label: Text(entry.$2),
                            selected: _quizDifficulty == entry.$1,
                            onSelected: (_) => setState(() => _quizDifficulty = entry.$1),
                          );
                        }).toList(),
                      ),
                      const SizedBox(height: 14),
                      Text(
                        _t('نوع الأسئلة', 'Question Type'),
                        style: const TextStyle(fontWeight: FontWeight.w600),
                      ),
                      const SizedBox(height: 8),
                      Wrap(
                        spacing: 8,
                        runSpacing: 8,
                        children: [
                          ('mcq', _t('ضع دائرة', 'MCQ')),
                          ('solve', _t('حل', 'Solve')),
                          ('mixed', _t('ضع دائرة وحل', 'MCQ & Solve')),
                        ].map((entry) {
                          return ChoiceChip(
                            label: Text(entry.$2),
                            selected: _quizType == entry.$1,
                            onSelected: (_) => setState(() => _quizType = entry.$1),
                          );
                        }).toList(),
                      ),
                      const SizedBox(height: 14),
                      Text(
                        _t('الشابترات', 'Chapters'),
                        style: const TextStyle(fontWeight: FontWeight.w600),
                      ),
                      const SizedBox(height: 8),
                      Wrap(
                        spacing: 8,
                        runSpacing: 8,
                        children: [
                          ('all', _t('الكل (All)', 'All')),
                          ('select', _t('تحديد (Select)', 'Select')),
                        ].map((entry) {
                          return ChoiceChip(
                            label: Text(entry.$2),
                            selected: _quizChaptersMode == entry.$1,
                            onSelected: (_) => setState(() => _quizChaptersMode = entry.$1),
                          );
                        }).toList(),
                      ),
                      if (_quizChaptersMode == 'select') ...[
                        const SizedBox(height: 12),
                        Text(
                          _t(
                            'مثال: Chapter 1, Chapter 2, ...',
                            'Example: Chapter 1, Chapter 2, ...',
                          ),
                          style: TextStyle(
                            fontSize: 12.5,
                            color: isDark ? Colors.white70 : Colors.black54,
                          ),
                        ),
                        const SizedBox(height: 6),
                        TextField(
                          controller: _quizChaptersCtrl,
                          textDirection: TextDirection.ltr,
                          decoration: InputDecoration(
                            hintText: 'Chapter 1, Chapter 2, ...',
                            border: OutlineInputBorder(
                              borderRadius: BorderRadius.circular(10),
                            ),
                            isDense: true,
                          ),
                        ),
                      ],
                      const SizedBox(height: 18),
                      FilledButton.icon(
                        onPressed: _isGeneratingQuiz ? null : _generateQuiz,
                        icon: _isGeneratingQuiz
                            ? const SizedBox(
                                width: 16,
                                height: 16,
                                child: CircularProgressIndicator(strokeWidth: 2),
                              )
                            : const Icon(Icons.play_arrow),
                        label: Text(
                          _isGeneratingQuiz
                              ? _t('جاري توليد الكويز...', 'Generating Quiz...')
                              : _t('توليد الكويز', 'Generate Quiz'),
                        ),
                      ),
                    ],
                  ),
                ),
              ),
              if (_resolveQuizErrorText() != null) ...[
                const SizedBox(height: 14),
                Directionality(textDirection: widget.isArabic ? TextDirection.rtl : TextDirection.ltr, child: Text(_resolveQuizErrorText()!, style: const TextStyle(color: Colors.redAccent), textAlign: widget.isArabic ? TextAlign.right : TextAlign.left)),
              ],
              if (_quizQuestions.isNotEmpty) ...[
                const SizedBox(height: 20),
                ..._quizQuestions.asMap().entries.map((entry) {
                  final idx = entry.key;
                  final q = entry.value as Map;
                  final qType = (q['type'] ?? 'mcq').toString();
                  final qText = (q['question'] ?? '').toString();
                  final chLabel = (q['chapter'] ?? '').toString();
                  final ansText = (q['answer'] ?? '').toString();
                  final expText = (q['explanation'] ?? '').toString();
                  final opts =
                      ((q['options'] as List?) ?? const []).map((e) => e.toString()).toList();
                  final chosen = _selectedMcqAnswers[idx];
                  final revealed = _revealedAnswers.contains(idx);

                  return Card(
                    margin: const EdgeInsets.only(bottom: 14),
                    elevation: 0,
                    color: isDark ? const Color(0xFF162028) : Colors.white,
                    shape: RoundedRectangleBorder(
                      borderRadius: BorderRadius.circular(12),
                      side: BorderSide(color: isDark ? Colors.white12 : Colors.black12),
                    ),
                    child: Padding(
                      padding: const EdgeInsets.all(16),
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.stretch,
                        children: [
                          Row(
                            mainAxisAlignment: MainAxisAlignment.spaceBetween,
                            children: [
                              Text(
                                'Question ${idx + 1}',
                                style: const TextStyle(fontWeight: FontWeight.bold),
                              ),
                              if (chLabel.isNotEmpty)
                                Chip(
                                  label: Text(chLabel, style: const TextStyle(fontSize: 11.5)),
                                  visualDensity: VisualDensity.compact,
                                ),
                            ],
                          ),
                          const SizedBox(height: 8),
                          Text(
                            qText,
                            textDirection: _detectTextDirection(qText, fallbackArabic: widget.isArabic),
                            style: const TextStyle(fontSize: 14.5),
                          ),
                          if (qType == 'mcq' && opts.isNotEmpty) ...[
                            const SizedBox(height: 10),
                            ...opts.map((opt) {
                              return RadioListTile<String>(
                                dense: true,
                                contentPadding: EdgeInsets.zero,
                                title: Text(
                                  opt,
                                  textDirection:
                                      _detectTextDirection(opt, fallbackArabic: widget.isArabic),
                                ),
                                value: opt,
                                groupValue: chosen,
                                onChanged: (val) {
                                  if (val != null) {
                                    setState(() => _selectedMcqAnswers[idx] = val);
                                  }
                                },
                              );
                            }),
                          ],
                          const SizedBox(height: 8),
                          Align(
                            alignment: AlignmentDirectional.centerStart,
                            child: OutlinedButton(
                              onPressed: () {
                                setState(() {
                                  if (revealed) {
                                    _revealedAnswers.remove(idx);
                                  } else {
                                    _revealedAnswers.add(idx);
                                  }
                                });
                              },
                              child: Text(
                                revealed
                                    ? 'Hide Answer & Explanation'
                                    : 'Show Answer & Explanation',
                              ),
                            ),
                          ),
                          if (revealed) ...[
                            const SizedBox(height: 10),
                            Container(
                              padding: const EdgeInsets.all(12),
                              decoration: BoxDecoration(
                                color:
                                    isDark ? const Color(0xFF112A26) : const Color(0xFFE6F4F1),
                                borderRadius: BorderRadius.circular(10),
                              ),
                              child: Column(
                                crossAxisAlignment: CrossAxisAlignment.stretch,
                                children: [
                                  Text(
                                    '${'Answer'}: $ansText',
                                    textDirection: _detectTextDirection(
                                      ansText,
                                      fallbackArabic: widget.isArabic,
                                    ),
                                    style: const TextStyle(fontWeight: FontWeight.bold),
                                  ),
                                  if (expText.isNotEmpty) ...[
                                    const SizedBox(height: 6),
                                    Text(
                                      expText,
                                      textDirection: _detectTextDirection(
                                        expText,
                                        fallbackArabic: widget.isArabic,
                                      ),
                                    ),
                                  ],
                                ],
                              ),
                            ),
                          ],
                        ],
                      ),
                    ),
                  );
                }),
              ],
            ],
          ),
        ),
      ),
    );
  }

  Widget _buildSidebar() {
    final isDark = widget.isDark;
    return Container(
      width: 280,
      decoration: BoxDecoration(
        color: isDark ? const Color(0xFF141C22) : Colors.white,
        border: Border(
          right: widget.isArabic
              ? BorderSide(color: isDark ? Colors.white12 : Colors.black12)
              : BorderSide.none,
          left: !widget.isArabic
              ? BorderSide(color: isDark ? Colors.white12 : Colors.black12)
              : BorderSide.none,
        ),
      ),
      child: Column(
        children: [
          Padding(
            padding: const EdgeInsets.all(12),
            child: Row(
              children: [
                Expanded(
                  child: FilledButton.icon(
                    onPressed: () => _createNewSession(switchToChat: true),
                    icon: const Icon(Icons.add, size: 18),
                    label: Text(_t('محادثة جديدة', 'New Chat')),
                  ),
                ),
                const SizedBox(width: 8),
                IconButton.outlined(
                  tooltip: _t('إخفاء القائمة', 'Collapse Sidebar'),
                  onPressed: () {
                    final scaffoldState = Scaffold.maybeOf(context);
                    if (scaffoldState != null &&
                        scaffoldState.hasDrawer &&
                        scaffoldState.isDrawerOpen) {
                      Navigator.of(context).pop();
                    }
                    setState(() => _sidebarOpen = false);
                  },
                  icon: Icon(
                    widget.isArabic ? Icons.chevron_right : Icons.chevron_left,
                  ),
                ),
              ],
            ),
          ),
          const Divider(height: 1),
          Expanded(
            child: ListView.builder(
              itemCount: _sessions.length,
              itemBuilder: (context, index) {
                final s = _sessions[index];
                final selected = !_showQuizView && s.id == _activeSessionId;
                final titleDir =
                    _detectTextDirection(s.title, fallbackArabic: widget.isArabic);
                return ListTile(
                  selected: selected,
                  selectedTileColor:
                      isDark ? const Color(0xFF1E3A3A) : const Color(0xFFD9F2EE),
                  leading: const Icon(Icons.chat_bubble_outline, size: 18),
                  title: Tooltip(
                    message: s.title,
                    child: Text(
                      s.title,
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      textDirection: titleDir,
                    ),
                  ),
                  onTap: () {
                    setState(() {
                      _activeSessionId = s.id;
                      _showQuizView = false;
                    });
                    final scaffoldState = Scaffold.maybeOf(context);
                    if (scaffoldState != null &&
                        scaffoldState.hasDrawer &&
                        scaffoldState.isDrawerOpen) {
                      Navigator.of(context).pop();
                    }
                  },
                  trailing: PopupMenuButton<String>(
                    onSelected: (val) {
                      if (val == 'rename') {
                        _renameSession(s);
                      } else if (val == 'delete') {
                        _deleteSession(s);
                      }
                    },
                    itemBuilder: (_) => [
                      PopupMenuItem(
                        value: 'rename',
                        child: Text(_t('إعادة تسمية', 'Rename')),
                      ),
                      PopupMenuItem(
                        value: 'delete',
                        child: Text(_t('حذف', 'Delete')),
                      ),
                    ],
                  ),
                );
              },
            ),
          ),
          const Divider(height: 1),
          Padding(
            padding: const EdgeInsets.all(12),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                OutlinedButton.icon(
                  onPressed: () {
                    final scaffoldState = Scaffold.maybeOf(context);
                    if (scaffoldState != null &&
                        scaffoldState.hasDrawer &&
                        scaffoldState.isDrawerOpen) {
                      Navigator.of(context).pop();
                    }
                    setState(() => _showQuizView = !_showQuizView);
                  },
                  icon: Icon(
                    _showQuizView ? Icons.chat_bubble_outline : Icons.quiz_outlined,
                    size: 17,
                  ),
                  label: Text(
                    _showQuizView ? _t('الشات', 'Chat') : _t('الكويزات', 'Quizzes'),
                    style: const TextStyle(fontSize: 12.5, fontWeight: FontWeight.bold),
                  ),
                ),
                const SizedBox(height: 8),
                Row(
                  children: [
                    Expanded(
                      child: OutlinedButton.icon(
                        onPressed: widget.onToggleTheme,
                        icon: Icon(
                          isDark ? Icons.light_mode : Icons.dark_mode,
                          size: 16,
                        ),
                        label: Text(
                          isDark ? _t('نهاري', 'Light') : _t('ليلي', 'Dark'),
                          style: const TextStyle(fontSize: 12),
                        ),
                      ),
                    ),
                    const SizedBox(width: 8),
                    Expanded(
                      child: OutlinedButton.icon(
                        onPressed: widget.onToggleLang,
                        icon: const Icon(Icons.language, size: 16),
                        label: Text(
                          widget.isArabic ? 'EN' : 'AR',
                          style: const TextStyle(fontSize: 12, fontWeight: FontWeight.bold),
                        ),
                      ),
                    ),
                  ],
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildMermaidCard({
    required String cardKey,
    required String code,
    required bool isDark,
    required Color fg,
  }) {
    final showRaw = _showRawMermaidIds.contains(cardKey);
    final seq = _tryParseSequence(code);
    final flowNodes = seq == null ? _extractFlowNodes(code) : <String>[];

    return Container(
      margin: const EdgeInsets.only(top: 10, bottom: 4),
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
        color: isDark ? const Color(0xFF101920) : const Color(0xFFF0F6F5),
        borderRadius: BorderRadius.circular(10),
        border: Border.all(
          color: isDark ? Colors.teal.withValues(alpha: 0.35) : Colors.teal.withValues(alpha: 0.25),
        ),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(
            children: [
              const Icon(Icons.account_tree_outlined, size: 17, color: Colors.teal),
              const SizedBox(width: 6),
              Text(
                _t('مخطط توضيحي', 'Diagram'),
                style: TextStyle(fontWeight: FontWeight.bold, fontSize: 13, color: fg),
              ),
              const Spacer(),
              TextButton.icon(
                style: TextButton.styleFrom(visualDensity: VisualDensity.compact),
                onPressed: () {
                  setState(() {
                    if (showRaw) {
                      _showRawMermaidIds.remove(cardKey);
                    } else {
                      _showRawMermaidIds.add(cardKey);
                    }
                  });
                },
                icon: Icon(showRaw ? Icons.account_tree : Icons.code, size: 15),
                label: Text(
                  showRaw ? _t('المخطط', 'Diagram') : _t('الكود', 'Code'),
                  style: const TextStyle(fontSize: 12),
                ),
              ),
              IconButton(
                visualDensity: VisualDensity.compact,
                tooltip: _t('نسخ المخطط', 'Copy Diagram'),
                icon: Icon(Icons.copy, size: 15, color: fg.withValues(alpha: 0.75)),
                onPressed: () {
                  Clipboard.setData(ClipboardData(text: code));
                },
              ),
            ],
          ),
          const SizedBox(height: 8),
          if (!showRaw && seq != null)
            Container(
              height: (68.0 + seq.steps.length * 54.0).clamp(150.0, 360.0),
              width: double.infinity,
              decoration: BoxDecoration(
                color: isDark ? const Color(0xFF0C1318) : const Color(0xFFFAFCFC),
                borderRadius: BorderRadius.circular(8),
                border: Border.all(color: isDark ? Colors.white10 : Colors.black12),
              ),
              child: CustomPaint(
                size: Size.infinite,
                painter: _SequenceDiagramPainter(seq: seq, isDark: isDark),
              ),
            )
          else if (!showRaw && flowNodes.isNotEmpty)
            Wrap(
              spacing: 8,
              runSpacing: 8,
              crossAxisAlignment: WrapCrossAlignment.center,
              children: [
                for (var i = 0; i < flowNodes.length; i++) ...[
                  Container(
                    padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
                    decoration: BoxDecoration(
                      color: isDark ? const Color(0xFF172630) : Colors.white,
                      borderRadius: BorderRadius.circular(8),
                      border: Border.all(color: Colors.teal.withValues(alpha: 0.5)),
                    ),
                    child: SelectableText(
                      flowNodes[i],
                      textDirection: TextDirection.ltr,
                      style: TextStyle(fontSize: 12, fontWeight: FontWeight.w600, color: fg),
                    ),
                  ),
                  if (i < flowNodes.length - 1)
                    const Icon(Icons.arrow_forward, size: 15, color: Colors.teal),
                ],
              ],
            )
          else
            SelectableText(
              code,
              textDirection: TextDirection.ltr,
              style: TextStyle(fontFamily: 'monospace', fontSize: 12.5, color: fg),
            ),
        ],
      ),
    );
  }

  Widget _buildMessageBubble(ChatMessage msg) {
    final isUser = msg.isUser;
    final isDark = widget.isDark;
    final rawText = msg.text.trim();
    final cleanedCopyText = isUser ? rawText : _cleanDisplayText(rawText);
    final segments = isUser
        ? <_MessageSegment>[
            if (rawText.isNotEmpty) _MessageSegment(isMermaid: false, content: rawText),
          ]
        : _splitMermaidSegments(rawText);

    final bg = isUser
        ? (isDark ? const Color(0xFF1B544A) : const Color(0xFF23685B))
        : (isDark ? const Color(0xFF1A242C) : Colors.white);
    final fg = isUser
        ? Colors.white
        : (isDark ? const Color(0xFFE6EDF3) : const Color(0xFF18222B));

    final existingImages =
        msg.imagePaths.where((p) => p.trim().isNotEmpty && File(p).existsSync()).toList();

    return Align(
      alignment: isUser ? AlignmentDirectional.centerEnd : AlignmentDirectional.centerStart,
      child: Container(
        constraints: const BoxConstraints(maxWidth: 720),
        margin: const EdgeInsets.only(bottom: 12),
        padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 11),
        decoration: BoxDecoration(
          color: bg,
          borderRadius: BorderRadius.circular(14),
          border: Border.all(
            color: isDark ? Colors.white10 : Colors.black12,
          ),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            if (existingImages.isNotEmpty) ...[
              Wrap(
                spacing: 8,
                runSpacing: 8,
                children: existingImages.map((imgPath) {
                  return ClipRRect(
                    borderRadius: BorderRadius.circular(10),
                    child: Image.file(
                      File(imgPath),
                      width: existingImages.length == 1 ? 260 : 165,
                      height: 165,
                      fit: BoxFit.cover,
                    ),
                  );
                }).toList(),
              ),
              if (segments.isNotEmpty) const SizedBox(height: 8),
            ],
            ...segments.asMap().entries.map((entry) {
              final idx = entry.key;
              final seg = entry.value;
              if (seg.isMermaid) {
                return _buildMermaidCard(
                  cardKey: '${msg.id}_m_$idx',
                  code: seg.content,
                  isDark: isDark,
                  fg: fg,
                );
              }
              final segDir = _detectTextDirection(seg.content, fallbackArabic: widget.isArabic);
              return Padding(
                padding: EdgeInsets.only(bottom: idx < segments.length - 1 ? 6 : 0),
                child: SelectableText(
                  seg.content,
                  textDirection: segDir,
                  style: TextStyle(color: fg, fontSize: 14.5, height: 1.55),
                ),
              );
            }),
            if (cleanedCopyText.isNotEmpty)
              Row(
                mainAxisAlignment: MainAxisAlignment.end,
                children: [
                  if (isUser)
                    IconButton(
                      visualDensity: VisualDensity.compact,
                      tooltip: _t('إعادة إرسال السؤال', 'Resend Question'),
                      icon: Icon(Icons.refresh, size: 15, color: fg.withValues(alpha: 0.8)),
                      onPressed: _isSending ? null : () => _retryFromUserMessage(msg),
                    ),

                  IconButton(
                    visualDensity: VisualDensity.compact,
                    tooltip: _t('نسخ', 'Copy'),
                    icon: Icon(Icons.copy, size: 15, color: fg.withValues(alpha: 0.75)),
                    onPressed: () {
                      Clipboard.setData(ClipboardData(text: cleanedCopyText));
                    },
                  ),
                ],
              ),
          ],
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final isWide = MediaQuery.of(context).size.width >= 760;
    final messages = _currentSession.messages;
    final inputDir = _detectTextDirection(
      _msgController.text,
      fallbackArabic: widget.isArabic,
    );

    return Scaffold(
      appBar: AppBar(
        title: Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            const Text('net.AI', style: TextStyle(fontWeight: FontWeight.bold)),
            const SizedBox(width: 10),
            Container(
              padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
              decoration: BoxDecoration(
                color: _isConnected
                    ? Colors.teal.withValues(alpha: 0.16)
                    : Colors.red.withValues(alpha: 0.16),
                borderRadius: BorderRadius.circular(12),
              ),
              child: Text(
                _isConnected
                    ? _t('متصل', 'Connected')
                    : _t('غير متصل', 'Disconnected'),
                style: TextStyle(
                  fontSize: 11.5,
                  color: _isConnected ? Colors.teal : Colors.redAccent,
                  fontWeight: FontWeight.w600,
                ),
              ),
            ),
          ],
        ),
      ),
      drawer: isWide ? null : Drawer(child: _buildSidebar()),
      body: Row(
        children: [
          if (isWide && _sidebarOpen)
            _buildSidebar()
          else if (isWide && !_sidebarOpen)
            Padding(
              padding: const EdgeInsets.all(8),
              child: Align(
                alignment: AlignmentDirectional.topStart,
                child: IconButton.filledTonal(
                  tooltip: _t('إظهار القائمة', 'Show Sidebar'),
                  onPressed: () => setState(() => _sidebarOpen = true),
                  icon: Icon(widget.isArabic ? Icons.chevron_left : Icons.chevron_right),
                ),
              ),
            ),
          Expanded(
            child: _showQuizView
                ? _buildQuizBody()
                : Column(
                    children: [
                      Expanded(
                        child: messages.isEmpty
                            ? Center(
                                child: Padding(
                                  padding: const EdgeInsets.all(24),
                                  child: Text(
                                    _t(
                                      'أهلاً بك في net.AI — ابدأ سؤالاً جديداً في مادة شبكات الحاسوب.',
                                      'Welcome to net.AI — start a new question in Computer Networks.',
                                    ),
                                    textDirection: widget.isArabic
                                        ? TextDirection.rtl
                                        : TextDirection.ltr,
                                    style: const TextStyle(fontSize: 14.5),
                                  ),
                                ),
                              )
                            : ListView.builder(
                                controller: _scrollController,
                                padding: const EdgeInsets.all(16),
                                itemCount: messages.length + (_isSending ? 1 : 0),
                                itemBuilder: (context, index) {
                                  if (index >= messages.length) {
                                    return const Padding(
                                      padding: EdgeInsets.symmetric(vertical: 12),
                                      child: Center(child: CircularProgressIndicator()),
                                    );
                                  }
                                  return _buildMessageBubble(messages[index]);
                                },
                              ),
                      ),
                      if (_attachedImagePaths.isNotEmpty)
                        Container(
                          margin: const EdgeInsets.symmetric(horizontal: 16, vertical: 6),
                          padding: const EdgeInsets.all(8),
                          decoration: BoxDecoration(
                            borderRadius: BorderRadius.circular(10),
                            border: Border.all(color: Colors.teal.withValues(alpha: 0.4)),
                          ),
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.stretch,
                            children: [
                              Row(
                                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                                children: [
                                  Text(
                                    _t(
                                      'الصور المرفقة (${_attachedImagePaths.length}/$kMaxImagesPerMessage)',
                                      'Attached Images (${_attachedImagePaths.length}/$kMaxImagesPerMessage)',
                                    ),
                                    style: const TextStyle(
                                      fontSize: 12,
                                      fontWeight: FontWeight.w600,
                                    ),
                                  ),
                                  InkWell(
                                    onTap: () => setState(() => _attachedImagePaths.clear()),
                                    child: Text(
                                      _t('إزالة الكل', 'Clear All'),
                                      style: const TextStyle(fontSize: 12, color: Colors.redAccent),
                                    ),
                                  ),
                                ],
                              ),
                              const SizedBox(height: 6),
                              Wrap(
                                spacing: 8,
                                runSpacing: 8,
                                children: _attachedImagePaths.map((imgPath) {
                                  return Stack(
                                    clipBehavior: Clip.none,
                                    children: [
                                      ClipRRect(
                                        borderRadius: BorderRadius.circular(8),
                                        child: Image.file(
                                          File(imgPath),
                                          width: 56,
                                          height: 56,
                                          fit: BoxFit.cover,
                                        ),
                                      ),
                                      Positioned(
                                        top: -6,
                                        right: -6,
                                        child: GestureDetector(
                                          onTap: () => setState(
                                            () => _attachedImagePaths.remove(imgPath),
                                          ),
                                          child: Container(
                                            decoration: const BoxDecoration(
                                              color: Colors.black87,
                                              shape: BoxShape.circle,
                                            ),
                                            padding: const EdgeInsets.all(2),
                                            child: const Icon(
                                              Icons.close,
                                              size: 13,
                                              color: Colors.white,
                                            ),
                                          ),
                                        ),
                                      ),
                                    ],
                                  );
                                }).toList(),
                              ),
                            ],
                          ),
                        ),
                      Padding(
                        padding: const EdgeInsets.fromLTRB(12, 6, 12, 12),
                        child: Shortcuts(
                          shortcuts: {
                            LogicalKeySet(LogicalKeyboardKey.control, LogicalKeyboardKey.keyV):
                                const _PasteImageIntent(),
                          },
                          child: Actions(
                            actions: {
                              _PasteImageIntent: CallbackAction<_PasteImageIntent>(
                                onInvoke: (_) {
                                  _pasteClipboardImage();
                                  return null;
                                },
                              ),
                            },
                            child: Row(
                              children: [
                                IconButton.outlined(
                                  tooltip: _t(
                                    'إرفاق صورة (حتى 3 لكل رسالة)',
                                    'Attach Image (up to 3 per message)',
                                  ),
                                  onPressed: _isSending ? null : _pickImage,
                                  icon: const Icon(Icons.image_outlined),
                                ),
                                const SizedBox(width: 6),
                                IconButton.outlined(
                                  tooltip: _isRecordingVoice
                                      ? _t('إيقاف التسجيل', 'Stop Recording')
                                      : _t('تسجيل صوتي', 'Voice Input'),
                                  onPressed: (_isSending || _isTranscribing)
                                      ? null
                                      : _toggleMicRecording,
                                  icon: _isTranscribing
                                      ? const SizedBox(
                                          width: 16,
                                          height: 16,
                                          child: CircularProgressIndicator(strokeWidth: 2),
                                        )
                                      : Icon(
                                          _isRecordingVoice
                                              ? Icons.stop_circle_outlined
                                              : Icons.mic_none,
                                          color: _isRecordingVoice ? Colors.white : null,
                                        ),
                                ),
                                const SizedBox(width: 8),
                                if (_isRecordingVoice) ...[
                                  _StaticVoiceColorBars(isSpeaking: _isSpeakingNow),
                                  const SizedBox(width: 8),
                                ],
                                Expanded(
                                  child: Focus(
                                    onKeyEvent: (node, event) {
                                      if (event is KeyDownEvent &&
                                          event.logicalKey == LogicalKeyboardKey.enter) {
                                        final isShiftPressed =
                                            HardwareKeyboard.instance.isShiftPressed;
                                        if (!isShiftPressed) {
                                          _sendMessage();
                                          return KeyEventResult.handled;
                                        }
                                        _insertNewLineInInput();
                                        return KeyEventResult.handled;
                                      }
                                      return KeyEventResult.ignored;
                                    },
                                    child: TextField(
                                      controller: _msgController,
                                      focusNode: _msgFocusNode,
                                      minLines: 1,
                                      maxLines: 5,
                                      keyboardType: TextInputType.multiline,
                                      textDirection: inputDir,
                                      decoration: InputDecoration(
                                        hintText: _t(
                                          'اكتب سؤالك (Enter للإرسال، Shift+Enter لسطر جديد)...',
                                          'Type your question (Enter to send, Shift+Enter for new line)...',
                                        ),
                                        hintTextDirection: widget.isArabic
                                            ? TextDirection.rtl
                                            : TextDirection.ltr,
                                        border: OutlineInputBorder(
                                          borderRadius: BorderRadius.circular(12),
                                        ),
                                      ),
                                    ),
                                  ),
                                ),
                                const SizedBox(width: 8),
                                FilledButton(
                                  onPressed: (_isSending || _isTranscribing) ? null : _sendMessage,
                                  child: const Icon(Icons.send),
                                ),
                              ],
                            ),
                          ),
                        ),
                      ),
                    ],
                  ),
          ),
        ],
      ),
    );
  }
}

class _PasteImageIntent extends Intent {
  const _PasteImageIntent();
}
