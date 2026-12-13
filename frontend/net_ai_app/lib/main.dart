import 'package:media_kit_video/media_kit_video.dart';
import 'package:media_kit/media_kit.dart';
import 'package:flutter/services.dart' show rootBundle;
import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:math' as math;
import 'dart:typed_data';

import 'package:file_picker/file_picker.dart';
import 'package:flutter/material.dart';
import 'package:flutter_vlc_player/flutter_vlc_player.dart';
import 'package:flutter/services.dart';
import 'package:http/http.dart' as http;
import 'package:shared_preferences/shared_preferences.dart';
import 'package:url_launcher/url_launcher.dart';
import 'package:webview_flutter/webview_flutter.dart';

const String kDefaultBackendUrl = 'https://net-ai.onrender.com';
const int kMaxImagesPerMessage = 3;

void main() {
  WidgetsFlutterBinding.ensureInitialized();
  MediaKit.ensureInitialized();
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
  out = _cleanMathText(out);
  // فك الكسور البسيطة \frac{a}{b} إلى (a / b)
  for (var i = 0; i < 3; i++) {
    out = out.replaceAllMapped(
      RegExp(r'\\frac\s*\{([^{}]+)\}\s*\{([^{}]+)\}'),
      (m) => '(${(m.group(1) ?? '').trim()} / ${(m.group(2) ?? '').trim()})',
    );
  }
  // فك الأقواس المعقوفة البسيطة للأسس والمؤشرات _{x} و ^{x}
  out = out.replaceAllMapped(
    RegExp(r'([_\^])\{([^{}\n]+)\}'),
    (m) => '${m.group(1)}${(m.group(2) ?? '').trim()}',
  );
  // إزالة بقايا أوامر LaTeX الشائعة مثل \left و \right و \,
  out = out.replaceAll(RegExp(r'\\(?:left|right|quad|qquad|;|!|:)'), ' ');
  out = out.replaceAll(RegExp(r'\\,|\\ '), ' ');
  // تنظيف عناوين Markdown ورموز التنسيق الخام
  out = out.replaceAllMapped(
    RegExp(r'^#{1,6}\s*(.+)$', multiLine: true),
    (m) => (m.group(1) ?? '').trim(),
  );
  out = out.replaceAll('**', '');
  out = out.replaceAll('__', '');
  out = out.replaceAllMapped(RegExp(r'^\s*\*+\s+', multiLine: true), (_) => '• ');
  out = out.replaceAll('*', '');
  out = out.replaceAllMapped(RegExp(r'`([^`\n]+)`'), (m) => m.group(1) ?? '');
  out = out.replaceAll(RegExp(r'[ \t]{2,}'), ' ');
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

String _cleanQuizDisplayText(String input) {
  var s = _cleanDisplayText(input);
  s = s.replaceAll('\ufffd', '');
  s = s.replaceAll(RegExp(r'[\u0000-\u0008\u000B\u000C\u000E-\u001F]'), ' ');
  s = s.replaceAll(RegExp(r'[♦•▪◆■□●○★☆►▸▶▼▲❖✦✧⚡]+'), ' ');
  s = s.replaceFirst(RegExp(r'^\[[^\]]+\]\s*'), '');
  s = s.replaceAll(RegExp(r'step-by-step solution:\s*', caseSensitive: false), '');
  s = s.replaceAllMapped(RegExp(r'\s+(2\)\s+)'), (m) => '\n' + (m.group(1) ?? ''));
  s = s.replaceAllMapped(RegExp(r'\s+(3\)\s+)'), (m) => '\n' + (m.group(1) ?? ''));
  s = s.replaceAllMapped(RegExp(r'\s+(4\)\s+)'), (m) => '\n' + (m.group(1) ?? ''));
  final lines = s.split('\n');
  final seen = <String>{};
  final outLines = <String>[];
  for (final ln in lines) {
    final t = ln.trim();
    if (t.isEmpty) continue;
    final k = t.toLowerCase();
    if (!seen.contains(k)) {
      seen.add(k);
      outLines.add(t);
    }
  }
  s = outLines.join('\n');
  s = s.replaceAll(RegExp(r'[ \t]{2,}'), ' ');
  return s.trim();
}

Future<String?> _pickLinuxImagePath(String title) async {
  if (Platform.isLinux) {
    try {
      final res = await Process.run('zenity', [
        '--file-selection',
        '--title=' + title,
        '--file-filter=Images | *.png *.jpg *.jpeg *.webp *.gif *.bmp',
      ]);
      if (res.exitCode == 0) {
        final chosen = (res.stdout ?? '').toString().trim();
        if (chosen.isNotEmpty) {
          final firstPath = chosen.split('|').first.trim();
          try { await Process.run('wmctrl', ['-a', 'net_ai_app']); } catch (_) {}
          try { await Process.run('xdotool', ['search', '--name', 'net_ai_app', 'windowactivate']); } catch (_) {}
          return firstPath;
        }
      }
      return null;
    } catch (_) {}
  }
  final files = await FilePicker.pickFiles(
    type: FileType.image,
    dialogTitle: title,
  );
  if (Platform.isLinux) {
    try { await Process.run('wmctrl', ['-a', 'net_ai_app']); } catch (_) {}
    try { await Process.run('xdotool', ['search', '--name', 'net_ai_app', 'windowactivate']); } catch (_) {}
  }
  if (files != null && files.isNotEmpty) {
    return files.first.path;
  }
  return null;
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

Future<bool> _hasCommand(String cmd) async {
  try {
    final checker = Platform.isWindows ? 'where' : 'which';
    final res = await Process.run(checker, [cmd]);
    return res.exitCode == 0 && res.stdout.toString().trim().isNotEmpty;
  } catch (_) {
    return false;
  }
}

Future<String?> _saveBytesToTempImage(List<int> bytes, String ext) async {
  if (bytes.isEmpty) return null;
  final cleanExt = ext.replaceAll('.', '').toLowerCase().replaceAll('jpeg', 'jpg');
  final safeExt = (cleanExt.isEmpty || cleanExt.length > 5) ? 'png' : cleanExt;
  final tmpPath =
      '${Directory.systemTemp.path}/net_ai_paste_${DateTime.now().microsecondsSinceEpoch}.$safeExt';
  final file = File(tmpPath);
  await file.writeAsBytes(bytes, flush: true);
  if (await file.exists() && await file.length() > 0) {
    return tmpPath;
  }
  return null;
}

bool _looksLikeImageBytes(List<int> bytes) {
  if (bytes.length < 4) return false;
  // PNG: 89 50 4E 47
  if (bytes[0] == 0x89 && bytes[1] == 0x50 && bytes[2] == 0x4E && bytes[3] == 0x47) return true;
  // JPEG: FF D8 FF
  if (bytes[0] == 0xFF && bytes[1] == 0xD8 && bytes[2] == 0xFF) return true;
  // BMP: 42 4D
  if (bytes[0] == 0x42 && bytes[1] == 0x4D) return true;
  // GIF: 47 49 46 38
  if (bytes[0] == 0x47 && bytes[1] == 0x49 && bytes[2] == 0x46 && bytes[3] == 0x38) return true;
  // WEBP: RIFF....WEBP
  if (bytes.length >= 12 &&
      bytes[0] == 0x52 && bytes[1] == 0x49 && bytes[2] == 0x46 && bytes[3] == 0x46 &&
      bytes[8] == 0x57 && bytes[9] == 0x45 && bytes[10] == 0x42 && bytes[11] == 0x50) {
    return true;
  }
  return false;
}

Future<String?> _resolveImageFileFromText(String raw) async {
  final trimmed = raw.trim();
  if (trimmed.isEmpty) return null;

  if (trimmed.startsWith('data:image/')) {
    final commaIdx = trimmed.indexOf(',');
    if (commaIdx != -1) {
      final meta = trimmed.substring(11, commaIdx);
      final ext = meta.split(';').first;
      final b64 = trimmed.substring(commaIdx + 1).trim();
      try {
        final bytes = base64Decode(b64);
        if (_looksLikeImageBytes(bytes) || ext.isNotEmpty) {
          return await _saveBytesToTempImage(bytes, ext);
        }
      } catch (_) {}
    }
  }

  for (final line in trimmed.split(RegExp(r'[\r\n]+'))) {
    final cand = line.trim();
    if (cand.isEmpty) continue;
    final pathStr = cand.startsWith('file://') ? Uri.decodeFull(Uri.parse(cand).path) : cand;
    final f = File(pathStr);
    if (await f.exists() && await f.length() > 0) {
      final lower = pathStr.toLowerCase();
      if (lower.endsWith('.png') ||
          lower.endsWith('.jpg') ||
          lower.endsWith('.jpeg') ||
          lower.endsWith('.webp') ||
          lower.endsWith('.bmp') ||
          lower.endsWith('.gif')) {
        return pathStr;
      }
    }
  }
  return null;
}

Future<String?> _extractLinuxClipboardImagePath() async {
  final imageMimes = <String>[
    'image/png',
    'image/jpeg',
    'image/jpg',
    'image/webp',
    'image/bmp',
    'image/tiff',
    'image/x-png',
  ];

  // 1) xclip على clipboard و primary (أدوات المتصفح ونسخ الشاشة)
  if (await _hasCommand('xclip')) {
    for (final sel in ['clipboard', 'primary']) {
      final candidates = <String>[...imageMimes];
      try {
        final tRes = await Process.run('xclip', ['-selection', sel, '-t', 'TARGETS', '-o']);
        if (tRes.exitCode == 0) {
          for (final rawLine in tRes.stdout.toString().split(RegExp(r'[\r\n\s]+'))) {
            final item = rawLine.trim();
            if (item.startsWith('image/') && !candidates.contains(item)) {
              candidates.insert(0, item);
            }
          }
        }
      } catch (_) {}

      for (final mime in candidates) {
        try {
          final res = await Process.run(
            'xclip',
            ['-selection', sel, '-t', mime, '-o'],
            stdoutEncoding: null,
          );
          if (res.exitCode == 0 && res.stdout is List<int>) {
            final bytes = res.stdout as List<int>;
            if (bytes.isNotEmpty) {
              final ext = mime.contains('/') ? mime.split('/').last : 'png';
              final saved = await _saveBytesToTempImage(bytes, ext);
              if (saved != null) return saved;
            }
          }
        } catch (_) {}
      }

      // فحص إذا كانت الحافظة تحتوي مسار ملف صورة أو URI
      for (final textMime in ['text/uri-list', 'UTF8_STRING', 'text/plain']) {
        try {
          final tRes = await Process.run('xclip', ['-selection', sel, '-t', textMime, '-o']);
          if (tRes.exitCode == 0) {
            final resolved = await _resolveImageFileFromText(tRes.stdout.toString());
            if (resolved != null) return resolved;
          }
        } catch (_) {}
      }
    }
  }

  // 2) xsel كبديل إضافي على X11
  if (await _hasCommand('xsel')) {
    for (final flag in ['-b', '-p']) {
      try {
        final res = await Process.run('xsel', [flag, '-o'], stdoutEncoding: null);
        if (res.exitCode == 0 && res.stdout is List<int>) {
          final bytes = res.stdout as List<int>;
          if (_looksLikeImageBytes(bytes)) {
            final isPng = bytes[0] == 0x89 && bytes[1] == 0x50;
            return await _saveBytesToTempImage(bytes, isPng ? 'png' : 'jpg');
          }
          final asText = utf8.decode(bytes, allowMalformed: true);
          final resolved = await _resolveImageFileFromText(asText);
          if (resolved != null) return resolved;
        }
      } catch (_) {}
    }
  }

  // 3) wl-paste لبيئات Wayland
  if (await _hasCommand('wl-paste')) {
    for (final mime in imageMimes) {
      try {
        final res = await Process.run(
          'wl-paste',
          ['--no-newline', '-t', mime],
          stdoutEncoding: null,
        );
        if (res.exitCode == 0 && res.stdout is List<int>) {
          final bytes = res.stdout as List<int>;
          if (bytes.isNotEmpty) {
            final ext = mime.contains('/') ? mime.split('/').last : 'png';
            final saved = await _saveBytesToTempImage(bytes, ext);
            if (saved != null) return saved;
          }
        }
      } catch (_) {}
    }
    try {
      final tRes = await Process.run('wl-paste', ['--no-newline']);
      if (tRes.exitCode == 0) {
        final resolved = await _resolveImageFileFromText(tRes.stdout.toString());
        if (resolved != null) return resolved;
      }
    } catch (_) {}
  }

  // 4) بديل Python (PIL ImageGrab / PyQt5 / PySide6 / gi Gdk)
  if (await _hasCommand('python3')) {
    try {
      final tmpOut =
          '${Directory.systemTemp.path}/net_ai_py_clip_${DateTime.now().microsecondsSinceEpoch}.png';
      final pySnippet = '''
import sys
out_path = sys.argv[1]
try:
    from PIL import ImageGrab
    im = ImageGrab.grabclipboard()
    if im is not None:
        if hasattr(im, "save"):
            im.save(out_path, "PNG")
            print("OK")
            sys.exit(0)
        elif isinstance(im, list) and im:
            print("FILE:" + str(im[0]))
            sys.exit(0)
except Exception:
    pass
for mod in ("PyQt5", "PySide6"):
    try:
        if mod == "PyQt5":
            from PyQt5.QtWidgets import QApplication
            app = QApplication.instance() or QApplication([])
            img = QApplication.clipboard().image()
        else:
            from PySide6.QtGui import QGuiApplication
            app = QGuiApplication.instance() or QGuiApplication([])
            img = QGuiApplication.clipboard().image()
        if not img.isNull():
            img.save(out_path, "PNG")
            print("OK")
            sys.exit(0)
    except Exception:
        pass
try:
    import gi
    gi.require_version("Gdk", "3.0")
    from gi.repository import Gdk, Gtk
    cb = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
    pb = cb.wait_for_image()
    if pb is not None:
        pb.savev(out_path, "png", [], [])
        print("OK")
        sys.exit(0)
except Exception:
    pass
sys.exit(1)
''';
      final res = await Process.run('python3', ['-c', pySnippet, tmpOut]);
      if (res.exitCode == 0) {
        final outStr = res.stdout.toString().trim();
        if (outStr == 'OK' && await File(tmpOut).exists()) {
          return tmpOut;
        }
        if (outStr.startsWith('FILE:')) {
          final resolved = await _resolveImageFileFromText(outStr.substring(5).trim());
          if (resolved != null) return resolved;
        }
      }
    } catch (_) {}
  }

  return null;
}

Future<String?> _extractWindowsClipboardImagePath() async {
  try {
    final tmpOut =
        '${Directory.systemTemp.path}\\net_ai_win_clip_${DateTime.now().microsecondsSinceEpoch}.png';
    final psScript =
        'Add-Type -AssemblyName System.Windows.Forms,System.Drawing; '
        'if ([System.Windows.Forms.Clipboard]::ContainsImage()) { '
        r'$img = [System.Windows.Forms.Clipboard]::GetImage(); '
        r'if ($img -ne $null) { $img.Save(\"$tmpOut\", [System.Drawing.Imaging.ImageFormat]::Png); Write-Output \"OK\" } '
        '} elseif ([System.Windows.Forms.Clipboard]::ContainsFileDropList()) { '
        r'$files = [System.Windows.Forms.Clipboard]::GetFileDropList(); '
        r'foreach ($f in $files) { if ($f -match \"\\.(png|jpg|jpeg|webp|bmp|gif)$\") { Write-Output (\"FILE:\" + $f); break } } '
        '}';
    final res = await Process.run(
      'powershell',
      ['-NoProfile', '-NonInteractive', '-Command', psScript],
    );
    if (res.exitCode == 0) {
      final outStr = res.stdout.toString().trim();
      if (outStr == 'OK' && await File(tmpOut).exists()) {
        return tmpOut;
      }
      if (outStr.startsWith('FILE:')) {
        return await _resolveImageFileFromText(outStr.substring(5).trim());
      }
    }
  } catch (_) {}
  return null;
}

Future<String?> _extractMobileOrTextClipboardImagePath() async {
  try {
    final clip = await Clipboard.getData(Clipboard.kTextPlain);
    final raw = (clip?.text ?? '').trim();
    if (raw.isEmpty) return null;
    return await _resolveImageFileFromText(raw);
  } catch (_) {}
  return null;
}

String _cleanMathText(String input) {
  if (input.isEmpty) return input;
  final dollar = String.fromCharCode(36);
  var s = input;
  s = s.replaceAllMapped(
    RegExp(r'\\(?:text|mathrm|mathbf|mathit|operatorname)\{([^{}]*)\}'),
    (m) => m.group(1) ?? '',
  );
  final map = <String, String>{
    r'\\oplus': '⊕',
    r'\\otimes': '⊗',
    r'\\leq': '≤',
    r'\\le': '≤',
    r'\\geq': '≥',
    r'\\ge': '≥',
    r'\\neq': '≠',
    r'\\ne': '≠',
    r'\\approx': '≈',
    r'\\times': '×',
    r'\\cdot': '·',
    r'\\div': '÷',
    r'\\rightarrow': '→',
    r'\\leftarrow': '←',
    r'\\Rightarrow': '⇒',
    r'\\Leftarrow': '⇐',
    r'\\leftrightarrow': '↔',
    r'\\in': '∈',
    r'\\notin': '∉',
    r'\\subset': '⊂',
    r'\\subseteq': '⊆',
    r'\\cup': '∪',
    r'\\cap': '∩',
    r'\\sum': '∑',
    r'\\prod': '∏',
    r'\\infty': '∞',
    r'\\alpha': 'α',
    r'\\beta': 'β',
    r'\\gamma': 'γ',
    r'\\delta': 'δ',
    r'\\theta': 'θ',
    r'\\lambda': 'λ',
    r'\\mu': 'μ',
    r'\\pi': 'π',
    r'\\sigma': 'σ',
    r'\\omega': 'ω',
    r'\\Omega': 'Ω',
    r'\\Delta': 'Δ',
    r'\\Sigma': 'Σ',
    r'\\Pi': 'Π',
  };
  map.forEach((k, v) {
    s = s.replaceAll(k, v);
  });
  s = s.replaceAll(dollar + dollar, '');
  s = s.replaceAll(dollar, '');
  return s;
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

  // حالة صفحة الكويزات والفيديوهات
  bool _showQuizView = false;
  bool _showVideosView = false;
  Map<int, List<Map<String, String>>> _chapterVideos = <int, List<Map<String, String>>>{};
  int _selectedVideoChapter = 1;
  String? _selectedVideoUrl;
  String? _activeVideoUrl;
  WebViewController? _activeWebCtrl;
  bool _webViewSupported = false;
  Player? _mkPlayer;
  final Map<String, String> _streamUrlCache = {};
  bool _depsPreparedOnce = false;
  VideoController? _mkVideoController;
  bool _isPreparingVideo = false;
  VlcPlayerController? _vlcController;
  WebViewController? _inAppWebCtrl;
  Process? _mpvProc;
  double _videoDownloadProgress = 0.0;
  String? _activeVideoTitle;
  WebViewController? _videoWebCtrl;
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
    _loadChapterVideos();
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
            ? ['-q', '-f', 'bestvideo[height<=720]+bestaudio[ext=m4a]/bestvideo[height<=720]+bestaudio/best[height<=720]', '-r', '16000', '-c', '1', '-t', 'raw']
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
          .timeout(const Duration(seconds: 45));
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
    await Future<void>.delayed(Duration.zero);
    if (!mounted) return;
    final pickedPath = await _pickLinuxImagePath(
      _t('اختر صورة من الجهاز', 'Select an image from device'),
    );
    if (pickedPath != null && pickedPath.trim().isNotEmpty) {
      _addImagesToMessage([pickedPath.trim()]);
    }
  }

  Future<void> _pasteClipboardImage({bool silentIfEmpty = false}) async {
    if (_attachedImagePaths.length >= kMaxImagesPerMessage) {
      _notifyMaxImagesReached();
      return;
    }
    try {
      String? resolvedPath;
      if (Platform.isLinux) {
        resolvedPath = await _extractLinuxClipboardImagePath();
      } else if (Platform.isWindows) {
        resolvedPath = await _extractWindowsClipboardImagePath();
      } else {
        resolvedPath = await _extractMobileOrTextClipboardImagePath();
      }

      resolvedPath ??= await _extractMobileOrTextClipboardImagePath();

      if (resolvedPath != null && resolvedPath.trim().isNotEmpty) {
        _addImagesToMessage([resolvedPath]);
      } else if (!silentIfEmpty && mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text(
              _t(
                'لا توجد صورة منسوخة في الحافظة (تأكد من نسخ صورة أو تثبيت xclip/xsel/wl-paste على لينكس).',
                'No image found in clipboard (copy an image or install xclip/xsel/wl-paste on Linux).',
              ),
            ),
            duration: const Duration(seconds: 2),
          ),
        );
      }
    } catch (_) {}
  }

  Future<void> _pasteClipboardSmart() async {
    if (_attachedImagePaths.length < kMaxImagesPerMessage) {
      final beforeCount = _attachedImagePaths.length;
      await _pasteClipboardImage(silentIfEmpty: true);
      if (_attachedImagePaths.length > beforeCount) {
        return;
      }
    }

    final data = await Clipboard.getData(Clipboard.kTextPlain);
    final pastedText = data?.text;
    if (pastedText == null || pastedText.isEmpty) return;

    final current = _msgController.value;
    final start = current.selection.isValid ? current.selection.start : current.text.length;
    final end = current.selection.isValid ? current.selection.end : current.text.length;
    final safeStart = start.clamp(0, current.text.length);
    final safeEnd = end.clamp(safeStart, current.text.length);

    final updatedText = current.text.replaceRange(safeStart, safeEnd, pastedText);
    final newCursor = safeStart + pastedText.length;

    _msgController.value = TextEditingValue(
      text: updatedText,
      selection: TextSelection.collapsed(offset: newCursor),
    );
    _msgFocusNode.requestFocus();
  }

  void _scrollToBottom() {
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (_scrollController.hasClients) {
        _scrollController.animateTo(
          _scrollController.position.maxScrollExtent,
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
    for (final imgPath in imagePaths.take(kMaxImagesPerMessage)) {
      try {
        final bytes = await File(imgPath).readAsBytes();
        encodedImages.add(base64Encode(bytes));
      } catch (_) {}
    }

    try {
      final sessionHistory = [];
      try {
        final msgs = _currentSession.messages;
        for (final m in msgs) {
          final content = m.text.trim();
          if (content.isNotEmpty) {
            sessionHistory.add({
              'role': m.isUser ? 'user' : 'assistant',
              'content': content,
            });
          }
        }
        if (sessionHistory.isNotEmpty &&
            sessionHistory.last['role'] == 'user' &&
            sessionHistory.last['content'] == text) {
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
            Uri.parse('$kDefaultBackendUrl/ask'),
            headers: {'Content-Type': 'application/json'},
            body: jsonEncode(payload),
          )
          .timeout(const Duration(seconds: 45));

      if (!mounted) return;
      if (resp.statusCode == 200) {
        final data = jsonDecode(utf8.decode(resp.bodyBytes)) as Map<String, dynamic>;
        final answerText = (data['answer'] ?? data['response'] ?? '').toString().trim();
        setState(() {
          session.messages.add(
            ChatMessage(
              id: '${DateTime.now().microsecondsSinceEpoch}_a',
              text: answerText.isNotEmpty
                  ? answerText
                  : _t('لم يتم استلام نص من الخادم.', 'Empty response from server.'),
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
      if (mounted) {
        setState(() {
          session.messages.add(
            ChatMessage(
              id: '${DateTime.now().microsecondsSinceEpoch}_err',
              text: _t('تعذر إتمام الطلب: $e', 'Request failed: $e'),
              isUser: false,
            ),
          );
          _isSending = false;
        });
      }
    }
  }

  List<Map<String, String>> _allCourseVideos = [];
  String? _selectedVideoKey;
  String? _videoStatusMessage;

  Future<void> _loadChapterVideos() async {
    try {
      final raw = await rootBundle.loadString('assets/videos_nes312.txt');
      final parsed = <Map<String, String>>[];
      for (final rawLine in raw.split('\n')) {
        final line = rawLine.trim();
        if (line.isEmpty || line.startsWith('#')) continue;
        final parts = line.split('|').map((e) => e.trim()).toList();
        if (parts.length < 4) continue;
        final chStr = RegExp(r'\d+').firstMatch(parts[0])?.group(0) ?? parts[0];
        parsed.add({
          'chapter': chStr,
          'title_ar': parts[1],
          'title_en': parts[2],
          'url': parts[3],
        });
      }
      if (!mounted) return;
      setState(() {
        _allCourseVideos = parsed;
        final chVideos = _videosForChapter(_selectedVideoChapter);
        _selectedVideoKey = chVideos.isNotEmpty ? _videoItemKey(chVideos.first, 0) : null;
      });
    } catch (e) {
      debugPrint('Failed to load assets/videos_nes312.txt: $e');
      if (!mounted) return;
      setState(() {
        _videoStatusMessage = _t(
          'تعذر تحميل ملف الفيديوهات: $e',
          'Could not load videos asset: $e',
        );
      });
    }
  }

  List<Map<String, String>> _videosForChapter(int chapter) {
    return _allCourseVideos
        .where((v) => int.tryParse(v['chapter'] ?? '') == chapter)
        .toList();
  }

  String _videoItemKey(Map<String, String> v, int index) {
    return '${v['chapter']}_${index}_${v['url']}';
  }

  String _partLabel(int index, int chapter) {
    final partNum = index + 1;
    return _t('شابتر $chapter جزء $partNum', 'Chapter $chapter Part $partNum');
  }

  String? _extractYoutubeId(String url) {
    final uri = Uri.tryParse(url);
    if (uri == null) return null;
    if (uri.host.contains('youtu.be') && uri.pathSegments.isNotEmpty) {
      return uri.pathSegments.first;
    }
    final v = uri.queryParameters['v'];
    if (v != null && v.isNotEmpty) return v;
    final embedIdx = uri.pathSegments.indexOf('embed');
    if (embedIdx != -1 && embedIdx + 1 < uri.pathSegments.length) {
      return uri.pathSegments[embedIdx + 1];
    }
    return null;
  }

  Future<void> _downloadOrPrepareDependencies() async {
    if (_depsPreparedOnce) return;
    _depsPreparedOnce = true;
    if (!mounted) return;
    setState(() {
      _isPreparingVideo = true;
      _videoDownloadProgress = 0.5;
      _videoStatusMessage = _t(
        'جاري تجهيز مشغّل الفيديو داخل التطبيق...',
        'Preparing in-app video player...',
      );
    });
    await Future<void>.delayed(const Duration(milliseconds: 120));
    if (!mounted) return;
    setState(() {
      _videoDownloadProgress = 1.0;
      _isPreparingVideo = false;
    });
  }

  Future<void> _initEmbeddedPlayer(String embedUrl) async {
    try {
      final ctrl = WebViewController()
        ..setJavaScriptMode(JavaScriptMode.unrestricted)
        ..loadRequest(Uri.parse(embedUrl));
      if (!mounted) return;
      setState(() {
        _activeWebCtrl = ctrl;
        _webViewSupported = true;
      });
    } catch (e) {
      debugPrint('Embedded WebView not supported on this platform: $e');
      if (!mounted) return;
      setState(() {
        _activeWebCtrl = null;
        _webViewSupported = false;
      });
    }
  }

  bool _depsChecked = false;

  Future<void> _ensureLinuxDependenciesOnce() async {
    if (!Platform.isLinux || _depsChecked) return;
    _depsChecked = true;
    try {
      final home = Platform.environment['HOME'] ?? '';
      if (home.isEmpty) return;
      final marker = File('$home/.local/share/net_ai/deps_installed');
      if (await marker.exists()) return;

      final scriptPath = '${Directory.current.path}/setup_deps.sh';
      if (await File(scriptPath).exists()) {
        await Process.run('bash', [scriptPath]).timeout(const Duration(seconds: 45));
      }
    } catch (e) {
      debugPrint('Auto dependency setup skipped/error: $e');
    }
  }

  Future<void> _stopCurrentVideoPlayback() async {
    final vlc = _vlcController;
    _vlcController = null;
    if (vlc != null) {
      try {
        await vlc.stop();
        await vlc.dispose();
      } catch (_) {}
    }

    final proc = _mpvProc;
    _mpvProc = null;
    if (proc != null) {
      try {
        proc.kill(ProcessSignal.sigkill);
      } catch (_) {}
    }

    final oldPlayer = _mkPlayer;
    _mkPlayer = null;
    _mkVideoController = null;
    if (oldPlayer != null) {
      try {
        await oldPlayer.pause();
      } catch (_) {}
      try {
        await oldPlayer.dispose();
      } catch (_) {}
    }

    if (!mounted) return;
    setState(() {
      _isPreparingVideo = false;
    });
  }

  Future<String?> _resolveYtDlpExecutable() async {
    final candidates = <String>[
      'yt-dlp',
      '${Directory.current.path}/../../backend/venv/bin/yt-dlp',
      '${Platform.environment['HOME'] ?? ''}/.local/bin/yt-dlp',
      '/usr/local/bin/yt-dlp',
      '/usr/bin/yt-dlp',
    ];
    for (final bin in candidates) {
      if (bin.isEmpty) continue;
      if (!bin.contains('/')) {
        try {
          final check = await Process.run('which', [bin]).timeout(const Duration(seconds: 3));
          if (check.exitCode == 0) {
            final found = check.stdout.toString().trim().split('\n').first.trim();
            if (found.isNotEmpty) return found;
          }
        } catch (_) {}
      } else {
        try {
          if (await File(bin).exists()) return bin;
        } catch (_) {}
      }
    }
    return null;
  }

  Future<void> _playSelectedVideo() async {
    if (_isPreparingVideo) return;

    final chVideos = _videosForChapter(_selectedVideoChapter);
    if (chVideos.isEmpty) {
      setState(() {
        _videoStatusMessage = _t(
          'لا توجد محاضرات متاحة لهذا الشابتر.',
          'No lectures available for this chapter.',
        );
      });
      return;
    }

    Map<String, String> chosen = chVideos.first;
    for (int i = 0; i < chVideos.length; i++) {
      if (_videoItemKey(chVideos[i], i) == _selectedVideoKey) {
        chosen = chVideos[i];
        break;
      }
    }

    final url = (chosen['url'] ?? '').trim();
    final title = _t(chosen['title_ar'] ?? '', chosen['title_en'] ?? '');
    if (url.isEmpty) {
      setState(() {
        _videoStatusMessage = _t(
          'رابط المحاضرة غير متوفر.',
          'Lecture URL is empty.',
        );
      });
      return;
    }

    await _stopCurrentVideoPlayback();

    if (!mounted) return;
    setState(() {
      _isPreparingVideo = true;
      _videoStatusMessage = _t(
        'جاري تجهيز البث بدقة 720p داخل التطبيق...',
        'Preparing 720p playback inside app...',
      );
    });

    try {
      String mediaTarget = _streamUrlCache[url] ?? '';
      if (mediaTarget.isEmpty) {
        final ytdlpBin = await _resolveYtDlpExecutable();
        if (ytdlpBin != null) {
          final res = await Process.run(
            ytdlpBin,
            [
              '--no-playlist',
              '--no-warnings',
              '--socket-timeout',
              '8',
              '-S', 'res:720,tbr',
            '-f', 'bestvideo[height<=720]+bestaudio[ext=m4a]/bestvideo[height<=720]+bestaudio/best[height<=720]',
              '-g',
              url,
            ],
          ).timeout(const Duration(seconds: 15));

          if (res.exitCode == 0) {
            final lines = res.stdout
                .toString()
                .split('\n')
                .map((s) => s.trim())
                .where((s) => s.startsWith('http'))
                .toList();
            if (lines.isNotEmpty) {
              mediaTarget = lines.first;
              final audioPart = lines.length > 1 ? lines[1] : '';
              _streamUrlCache[url] = audioPart.isNotEmpty ? '$mediaTarget\n$audioPart' : mediaTarget;
            }
          }
        }
      }

      if (mediaTarget.isEmpty) {
        mediaTarget = url;
      }

      MediaKit.ensureInitialized();
      final player = Player();
      final videoCtrl = VideoController(
        player,
        configuration: const VideoControllerConfiguration(
          enableHardwareAcceleration: false,
        ),
      );
      try {
        final np = player.platform as dynamic;
        await np.setProperty('scale', 'ewa_lanczossharp');
        await np.setProperty('cscale', 'ewa_lanczossharp');
        await np.setProperty('dscale', 'mitchell');
        await np.setProperty('correct-downscaling', 'yes');
      } catch (_) {}
      player.stream.error.listen((err) {
        if (!mounted || _mkPlayer != player) return;
        setState(() {
          _videoStatusMessage = _t(
            'خطأ في مشغل الفيديو: $err',
            'Player stream error: $err',
          );
        });
      });
      player.stream.videoParams.listen((params) {
        if (!mounted || _mkPlayer != player) return;
        if ((params.w ?? 0) > 0 && (params.h ?? 0) > 0) {
          debugPrint('ACTUAL_VIDEO_RES: ${params.w}x${params.h}');
          setState(() {
            _videoStatusMessage = _t(
              'يعرض الآن داخل التطبيق (${params.w}x${params.h}): $title',
              'Playing inside app (${params.w}x${params.h}): $title',
            );
          });
        }
      });
      String audioTarget = '';
      if (mediaTarget.contains('\n')) {
        final parts = mediaTarget.split('\n');
        mediaTarget = parts.first.trim();
        if (parts.length > 1) audioTarget = parts[1].trim();
      }
      try {
        final np = player.platform as dynamic;
        await np.setProperty('ytdl', 'yes');
        await np.setProperty('ytdl-format', 'bestvideo[height<=720]+bestaudio/best[height<=720]');
        await np.setProperty('ytdl-raw-options', 'S:res:720,tbr');
      } catch (_) {}

      await player.open(Media(mediaTarget), play: true);
      try {
        await player.setVolume(100);
        await player.setAudioTrack(AudioTrack.auto());
      } catch (_) {}
            debugPrint('MEDIA_TARGET_LEN: ${mediaTarget.length} | AUDIO_TARGET_EMPTY: ${audioTarget.isEmpty}');
      if (audioTarget.isNotEmpty) {
        Future.delayed(const Duration(milliseconds: 600), () async {
          if (!mounted) return;
          try {
            await player.setAudioTrack(AudioTrack.uri(audioTarget));
            await player.setVolume(100);
            final nativePlayer = player.platform as dynamic;
            await nativePlayer.setProperty('mute', 'no');
            await nativePlayer.setProperty('volume', '100');
            debugPrint('APPLIED_AUDIO_TRACK_URI');
          } catch (e) {
            debugPrint('AUDIO_TRACK_ERR: $e');
          }
        });
      }

      if (!mounted) {
        await player.dispose();
        return;
      }

      setState(() {
        _mkPlayer = player;
        _mkVideoController = videoCtrl;
        _activeVideoTitle = title;
        _activeVideoUrl = url;
        _isPreparingVideo = false;
        _videoStatusMessage = _t(
          'يعرض الآن داخل التطبيق: $title',
          'Playing inside app: $title',
        );
      });
    } catch (e) {
      debugPrint('In-app video playback error: $e');
      if (!mounted) return;
      setState(() {
        _mkPlayer = null;
        _mkVideoController = null;
        _isPreparingVideo = false;
        _videoStatusMessage = _t(
          'تعذر تشغيل المحاضرة داخل التطبيق: $e',
          'Could not play lecture inside app: $e',
        );
      });
    }
  }

  Widget _buildVideosPageBody() {
    final isDark = widget.isDark;
    final chapters = [1, 2, 3, 4, 5, 6];
    final chVideos = _videosForChapter(_selectedVideoChapter);

    String activeKey;
    if (chVideos.isEmpty) {
      activeKey = '';
    } else {
      final keys = [for (int i = 0; i < chVideos.length; i++) _videoItemKey(chVideos[i], i)];
      activeKey = (_selectedVideoKey != null && keys.contains(_selectedVideoKey))
          ? _selectedVideoKey!
          : keys.first;
    }

    return Center(
      child: ConstrainedBox(
        constraints: const BoxConstraints(maxWidth: 780),
        child: Padding(
          padding: const EdgeInsets.all(24),
          child: Column(
            mainAxisAlignment: MainAxisAlignment.center,
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Row(
                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                children: [
                  Text(
                    _t('محاضرات الفيديو (NES 312)', 'Lecture Videos (NES 312)'),
                    style: const TextStyle(fontSize: 22, fontWeight: FontWeight.bold),
                  ),
                ],
              ),
              const SizedBox(height: 24),
              Row(
                children: [
                  Expanded(
                    child: DropdownButtonFormField<int>(
                      value: _selectedVideoChapter,
                      decoration: InputDecoration(
                        labelText: _t('شابتر', 'Chapter'),
                        filled: true,
                        fillColor: isDark ? const Color(0xFF1E222B) : Colors.white,
                        border: OutlineInputBorder(borderRadius: BorderRadius.circular(10)),
                      ),
                      items: chapters
                          .map(
                            (ch) => DropdownMenuItem<int>(
                              value: ch,
                              child: Text(_t('شابتر $ch', 'Chapter $ch')),
                            ),
                          )
                          .toList(),
                      onChanged: (val) {
                        if (val == null) return;
                        final nextList = _videosForChapter(val);
                        _stopCurrentVideoPlayback();
                        setState(() {
                          _selectedVideoChapter = val;
                          _selectedVideoKey = nextList.isNotEmpty
                              ? _videoItemKey(nextList.first, 0)
                              : null;
                          _videoStatusMessage = null;
                        });
                      },
                    ),
                  ),
                  const SizedBox(width: 14),
                  Expanded(
                    flex: 2,
                    child: DropdownButtonFormField<String>(
                      value: chVideos.isEmpty ? null : activeKey,
                      decoration: InputDecoration(
                        labelText: _t('جزء', 'Part'),
                        filled: true,
                        fillColor: isDark ? const Color(0xFF1E222B) : Colors.white,
                        border: OutlineInputBorder(borderRadius: BorderRadius.circular(10)),
                      ),
                      items: [
                        for (int i = 0; i < chVideos.length; i++)
                          DropdownMenuItem<String>(
                            value: _videoItemKey(chVideos[i], i),
                            child: Text(_partLabel(i, _selectedVideoChapter)),
                          ),
                      ],
                      onChanged: chVideos.isEmpty
                          ? null
                          : (val) {
                              if (val == null) return;
                              _stopCurrentVideoPlayback();
                              setState(() {
                                _selectedVideoKey = val;
                                _videoStatusMessage = null;
                              });
                            },
                    ),
                  ),
                ],
              ),
              const SizedBox(height: 20),
              SizedBox(
                height: 48,
                child: ElevatedButton.icon(
                  style: ElevatedButton.styleFrom(
                    backgroundColor: const Color(0xFF16A34A),
                    foregroundColor: Colors.white,
                    shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
                  ),
                  onPressed: _isPreparingVideo ? null : _playSelectedVideo,
                  icon: _isPreparingVideo
                      ? const SizedBox(
                          width: 18,
                          height: 18,
                          child: CircularProgressIndicator(strokeWidth: 2, color: Colors.white),
                        )
                      : const Icon(Icons.play_arrow),
                  label: Text(
                    _isPreparingVideo ? _t('جاري التجهيز...', 'Preparing...') : _t('تشغيل', 'Play'),
                    style: const TextStyle(fontSize: 16, fontWeight: FontWeight.w600),
                  ),
                ),
              ),
              if (_mkVideoController != null) ...[
                const SizedBox(height: 18),
                SizedBox(
                  height: 360,
                  width: double.infinity,
                  child: ClipRRect(
                    borderRadius: BorderRadius.circular(10),
                    child: DecoratedBox(
                      decoration: BoxDecoration(
                        color: Colors.black,
                        border: Border.all(color: Colors.white24),
                      ),
                      child: Video(controller: _mkVideoController!, fit: BoxFit.contain),
                    ),
                  ),
                ),
              ],

            ],
          ),
        ),
      ),
    );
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
                  Row(
                    mainAxisSize: MainAxisSize.min,
                    children: [
const SizedBox(width: 8),
                      TextButton.icon(
                    onPressed: () => setState(() => _showQuizView = false),
                    icon: const Icon(Icons.chat_bubble_outline, size: 18),
                    label: Text(_t('العودة للشات', 'Back to Chat')),
                  ),
                    ],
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
                  final qText = _cleanQuizDisplayText((q['question'] ?? '').toString());
                  final chLabel = (q['chapter'] ?? '').toString();
                  final ansText = _cleanQuizDisplayText((q['answer'] ?? '').toString());
                  final expText = _cleanQuizDisplayText((q['explanation'] ?? '').toString());
                  final opts =
                      ((q['options'] as List?) ?? const []).map((e) => _cleanQuizDisplayText(e.toString())).toList();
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
                return Material(type: MaterialType.transparency, child: ListTile(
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
                      _showVideosView = false;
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
                ));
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
                    setState(() {
                      _showVideosView = true;
                      _showQuizView = false;
                    });
                  },
                  icon: const Icon(Icons.ondemand_video, size: 17),
                  label: Text(
                    _t('الفيديوهات', 'Videos'),
                    style: const TextStyle(fontSize: 12.5, fontWeight: FontWeight.bold),
                  ),
                ),
                const SizedBox(height: 8),
                OutlinedButton.icon(
                  onPressed: () {
                    final scaffoldState = Scaffold.maybeOf(context);
                    if (scaffoldState != null &&
                        scaffoldState.hasDrawer &&
                        scaffoldState.isDrawerOpen) {
                      Navigator.of(context).pop();
                    }
                    setState(() {
                      _showQuizView = !_showQuizView;
                      if (_showQuizView) _showVideosView = false;
                    });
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
            Container(
              width: double.infinity,
              padding: const EdgeInsets.all(12),
              decoration: BoxDecoration(
                color: isDark ? const Color(0xFF0C1318) : const Color(0xFFF7FAFC),
                borderRadius: BorderRadius.circular(10),
                border: Border.all(
                  color: isDark
                      ? Colors.tealAccent.withValues(alpha: 0.25)
                      : Colors.teal.withValues(alpha: 0.3),
                ),
              ),
              child: Wrap(
                spacing: 8,
                runSpacing: 10,
                crossAxisAlignment: WrapCrossAlignment.center,
                children: [
                  for (var i = 0; i < flowNodes.length; i++) ...[
                    Container(
                      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
                      decoration: BoxDecoration(
                        color: isDark ? const Color(0xFF162731) : Colors.white,
                        borderRadius: BorderRadius.circular(10),
                        border: Border.all(
                          color: isDark
                              ? Colors.tealAccent.withValues(alpha: 0.45)
                              : Colors.teal.withValues(alpha: 0.55),
                        ),
                        boxShadow: [
                          BoxShadow(
                            color: Colors.black.withValues(alpha: isDark ? 0.25 : 0.06),
                            blurRadius: 6,
                            offset: const Offset(0, 2),
                          ),
                        ],
                      ),
                      child: Row(
                        mainAxisSize: MainAxisSize.min,
                        children: [
                          Container(
                            width: 20,
                            height: 20,
                            alignment: Alignment.center,
                            decoration: BoxDecoration(
                              color: Colors.teal.withValues(alpha: isDark ? 0.25 : 0.14),
                              borderRadius: BorderRadius.circular(6),
                            ),
                            child: Text(
                              '${i + 1}',
                              style: TextStyle(
                                fontSize: 11,
                                fontWeight: FontWeight.bold,
                                color: isDark ? Colors.tealAccent : Colors.teal.shade800,
                              ),
                            ),
                          ),
                          const SizedBox(width: 8),
                          SelectableText(
                            flowNodes[i],
                            textDirection: TextDirection.ltr,
                            style: TextStyle(
                              fontSize: 12.5,
                              fontWeight: FontWeight.w600,
                              color: fg,
                            ),
                          ),
                        ],
                      ),
                    ),
                    if (i < flowNodes.length - 1)
                      Icon(
                        Icons.trending_flat,
                        size: 20,
                        color: isDark ? Colors.tealAccent : Colors.teal,
                      ),
                  ],
                ],
              ),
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
      child: ConstrainedBox(
        constraints: const BoxConstraints(maxWidth: 680),
        child: Container(
          margin: const EdgeInsets.only(bottom: 12),
          padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 11),
          decoration: BoxDecoration(
            color: bg,
            borderRadius: BorderRadius.circular(14),
            border: Border.all(
              color: isDark ? Colors.white10 : Colors.black12,
            ),
          ),
          child: IntrinsicWidth(
            child: Column(
              mainAxisSize: MainAxisSize.min,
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
        titleSpacing: isWide ? 16 : 0,
        title: Row(
          children: [
            const Text('net.AI', style: TextStyle(fontWeight: FontWeight.bold)),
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
            child: _showVideosView
                ? _buildVideosPageBody()
                : _showQuizView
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
                            const SingleActivator(LogicalKeyboardKey.keyV, control: true):
                                const _PasteImageIntent(),
                            const SingleActivator(LogicalKeyboardKey.keyV, meta: true):
                                const _PasteImageIntent(),
                          },
                          child: Actions(
                            actions: {
                              _PasteImageIntent: CallbackAction<_PasteImageIntent>(
                                onInvoke: (_) {
                                  _pasteClipboardSmart();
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


  Future<void> _generateQuiz() async {
    if (_isGeneratingQuiz) return;
    setState(() {
      _isGeneratingQuiz = true;
      _quizError = null;
      _quizErrorKind = null;
    });

    try {
      List<int>? chapters;
      if (_quizChaptersMode == 'select') {
        final raw = _quizChaptersCtrl.text.trim();
        final nums = RegExp(r'\d+')
            .allMatches(raw)
            .map((m) => int.tryParse(m.group(0) ?? ''))
            .whereType<int>()
            .toList();
        if (nums.isEmpty) {
          setState(() {
            _quizErrorKind = 'missing_chapter';
            _isGeneratingQuiz = false;
          });
          return;
        }
        for (final n in nums) {
          if (n < 1 || n > 6) {
            setState(() {
              _quizErrorKind = 'invalid_chapter:$n';
              _isGeneratingQuiz = false;
            });
            return;
          }
        }
        chapters = nums;
      }

      final payload = jsonEncode({
        'count': _quizCount,
        'difficulty': _quizDifficulty,
        'question_type': _quizType,
        'chapters': chapters,
        'lang': widget.isArabic ? 'ar' : 'en',
      });

      http.Response? resp;
      for (final path in ['/quiz', '/generate-quiz', '/quiz/generate', '/generate_quiz']) {
        final candidate = await http
            .post(
              Uri.parse('${widget.backendUrl}$path'),
              headers: {'Content-Type': 'application/json'},
              body: payload,
            )
            .timeout(const Duration(seconds: 150));
        resp = candidate;
        if (candidate.statusCode != 404) break;
      }

      if (!mounted || resp == null) return;
      if (resp.statusCode == 200) {
        final decoded = jsonDecode(utf8.decode(resp.bodyBytes));
        final qs = (decoded is Map && decoded['questions'] is List)
            ? (decoded['questions'] as List)
            : (decoded is Map && decoded['quiz'] is List)
                ? (decoded['quiz'] as List)
                : (decoded is List ? decoded : const []);
        setState(() {
          _quizQuestions = qs;
          _selectedMcqAnswers.clear();
          _revealedAnswers.clear();
          _isGeneratingQuiz = false;
          if (qs.isEmpty) {
            _quizError = _t(
              'لم يتم إرجاع أسئلة للكويز. تأكد من تشغيل الباك-إند.',
              'No quiz questions returned. Ensure backend is running.',
            );
          }
        });
      } else {
        setState(() {
          _quizError = _t(
            'تعذر توليد الكويز (رمز ${resp!.statusCode}): ${resp.body}',
            'Failed to generate quiz (status ${resp!.statusCode}): ${resp.body}',
          );
          _isGeneratingQuiz = false;
        });
      }
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _quizError = _t(
          'تعذر الاتصال لتوليد الكويز: $e',
          'Quiz request failed: $e',
        );
        _isGeneratingQuiz = false;
      });
    }
  }
  Future<void> _renameSession(dynamic s) async {
    if (s == null || !mounted) return;
    final String sid = (s.id ?? '').toString();
    final String currentTitle = (s.title ?? '').toString();
    final controller = TextEditingController(text: currentTitle);

    final String? newTitle = await showDialog<String>(
      context: context,
      builder: (dialogCtx) {
        return AlertDialog(
          title: Text(_t('إعادة تسمية المحادثة', 'Rename Chat')),
          content: TextField(
            controller: controller,
            autofocus: true,
            decoration: InputDecoration(
              hintText: _t('أدخل اسماً جديداً', 'Enter a new title'),
            ),
            onSubmitted: (val) => Navigator.of(dialogCtx).pop(val.trim()),
          ),
          actions: [
            TextButton(
              onPressed: () => Navigator.of(dialogCtx).pop(),
              child: Text(_t('إلغاء', 'Cancel')),
            ),
            FilledButton(
              onPressed: () => Navigator.of(dialogCtx).pop(controller.text.trim()),
              child: Text(_t('حفظ', 'Save')),
            ),
          ],
        );
      },
    );
    controller.dispose();

    if (!mounted || newTitle == null || newTitle.isEmpty) return;
    setState(() {
      for (final item in _sessions) {
        if (item.id.toString() == sid) {
          item.title = newTitle;
          break;
        }
      }
    });
    await _saveSessions();
  }

  Future<void> _deleteSession(dynamic s) async {
    if (s == null || !mounted) return;
    final String sid = (s.id ?? '').toString();

    setState(() {
      _sessions.removeWhere((item) => item.id.toString() == sid);
      if (_activeSessionId == sid) {
        _activeSessionId = _sessions.isNotEmpty ? _sessions.first.id.toString() : '';
      }
    });

    if (_sessions.isEmpty) {
      _createNewSession(switchToChat: false);
    } else {
      await _saveSessions();
    }
  }


  Future<void> _retryFromUserMessage(dynamic msg) async {
    if (_isSending) return;
    final text = (msg?.text ?? '').toString().trim();
    final List<String> imgs = (msg?.imagePaths is List)
        ? List<String>.from(msg.imagePaths)
        : const <String>[];
    if (text.isEmpty && imgs.isEmpty) return;
    await _dispatchQuestion(
      text: text,
      imagePaths: imgs,
      appendUserBubble: true,
    );
  }

  Future<void> _sendMessage() async {
    if (_isSending) return;
    final txt = _msgController.text.trim();
    final imgs = List<String>.from(_attachedImagePaths);
    if (txt.isEmpty && imgs.isEmpty) return;
    await _dispatchQuestion(
      text: txt,
      imagePaths: imgs,
      appendUserBubble: true,
    );
  }

}
class _PasteImageIntent extends Intent {
  const _PasteImageIntent();
}
