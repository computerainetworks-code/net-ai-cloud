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
import 'package:record/record.dart';
import 'package:speech_to_text/speech_to_text.dart' as stt;
import 'services/api_service.dart';
import 'services/video_library.dart';
import 'widgets/chat_video_card.dart';
import 'screens/my_videos_screen.dart';
import 'widgets/slides_player.dart';
import 'package:flutter/services.dart';
import 'package:http/http.dart' as http;
import 'package:shared_preferences/shared_preferences.dart';
import 'package:url_launcher/url_launcher.dart';
import 'package:webview_flutter/webview_flutter.dart';

const int kMaxImagesPerMessage = 3;

void main() {
  _warmUpServers();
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
    var clean = name.trim().replaceAll(RegExp(r'^[-_]+|[-_]+$'), '').trim();
    if (clean.toLowerCase() == 'client') clean = 'Client';
    if (clean.toLowerCase() == 'server') clean = 'Server';
    if (clean.isNotEmpty && clean.length >= 2 && !actors.contains(clean)) {
      actors.add(clean);
    }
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

class _FlowEdge {
  final String from;
  final String to;
  final String label;
  final bool dashed;
  const _FlowEdge({required this.from, required this.to, this.label = '', this.dashed = false});
}

class _ParsedFlow {
  final String direction;
  final List<String> nodes;
  final List<_FlowEdge> edges;
  const _ParsedFlow({required this.direction, required this.nodes, required this.edges});
}

String _preserveDiagramLabel(String raw) {
  var s = raw.trim();
  s = s.replaceAll(RegExp(r'^(?:flowchart|graph)\s+(?:TD|TB|LR|RL|BT)\b', caseSensitive: true), '').trim();
  // Strip node ID only when followed by bracket/paren/brace label, keeping the inner text & numbers intact
  final bracketMatch = RegExp(r'^[A-Za-z0-9_\-]+\s*(?:\[(.+)\]|\((.+)\)|\{(.+)\})$').firstMatch(s);
  if (bracketMatch != null) {
    s = (bracketMatch.group(1) ?? bracketMatch.group(2) ?? bracketMatch.group(3) ?? s).trim();
  }
  s = s.replaceAll(RegExp(r'^["`]|["`]$'), '').trim();
  s = s.replaceAll(RegExp(r'\s+'), ' ');
  return s;
}

_ParsedFlow? _tryParseFlow(String code) {
  final rawLines = code
      .split('\n')
      .map((l) => l.trim())
      .where((l) => l.isNotEmpty && !l.startsWith('%%') && l.toLowerCase() != 'end')
      .toList();
  if (rawLines.isEmpty) return null;

  var dir = 'TB';
  final headerMatch = RegExp(r'^(?:flowchart|graph)\s+(TD|TB|LR|RL|BT)\b', caseSensitive: true)
      .firstMatch(rawLines.first);
  if (headerMatch != null) {
    final d = headerMatch.group(1)!.toUpperCase();
    dir = (d == 'LR' || d == 'RL') ? 'LR' : 'TB';
  }

  final nodes = <String>[];
  final edges = <_FlowEdge>[];
  void addNode(String n) {
    if (n.isNotEmpty && !nodes.contains(n)) nodes.add(n);
  }

  for (final line in rawLines) {
    if (RegExp(r'^(?:flowchart|graph|sequenceDiagram|autonumber|participant|subgraph)\b', caseSensitive: true)
        .hasMatch(line)) {
      continue;
    }
    final edgeMatch = RegExp(r'^(.+?)\s*(-->|---|==>|-\.->)\s*(?:\|([^|]+)\|\s*)?(.+)$')
        .firstMatch(line);
    if (edgeMatch != null) {
      final a = _preserveDiagramLabel(edgeMatch.group(1)!);
      final arrow = edgeMatch.group(2)!;
      final lbl = (edgeMatch.group(3) ?? '').trim();
      final b = _preserveDiagramLabel(edgeMatch.group(4)!);
      addNode(a);
      addNode(b);
      if (a.isNotEmpty && b.isNotEmpty) {
        edges.add(_FlowEdge(from: a, to: b, label: lbl, dashed: arrow.contains('-.')));
      }
    } else {
      addNode(_preserveDiagramLabel(line));
    }
  }

  if (nodes.isEmpty) return null;
  return _ParsedFlow(direction: dir, nodes: nodes, edges: edges);
}

class _NetworkFlowPainter extends CustomPainter {
  final _ParsedFlow flow;
  final bool isDark;

  _NetworkFlowPainter({required this.flow, required this.isDark});

  @override
  void paint(Canvas canvas, Size size) {
    final fill = isDark ? const Color(0xFF152530) : Colors.white;
    final accent = isDark ? const Color(0xFF2DD4BF) : const Color(0xFF0F766E);
    final fg = isDark ? const Color(0xFFE6EDF3) : const Color(0xFF0F172A);
    final linePaint = Paint()
      ..color = isDark ? const Color(0xFF94A3B8) : const Color(0xFF334155)
      ..strokeWidth = 1.6
      ..style = PaintingStyle.stroke;

    final count = flow.nodes.length;
    const padX = 14.0;
    const padY = 16.0;
    const boxH = 40.0;
    const gapY = 36.0;
    final boxW = (size.width - padX * 2).clamp(120.0, 520.0);
    final centerX = size.width / 2;

    final positions = <String, Offset>{};
    for (var i = 0; i < count; i++) {
      final cy = padY + boxH / 2 + i * (boxH + gapY);
      final n = flow.nodes[i];
      positions[n] = Offset(centerX, cy);
      final rect = RRect.fromRectAndRadius(
        Rect.fromCenter(center: Offset(centerX, cy), width: boxW, height: boxH),
        const Radius.circular(8),
      );
      canvas.drawRRect(rect, Paint()..color = fill);
      canvas.drawRRect(rect, Paint()..color = accent..strokeWidth = 1.5..style = PaintingStyle.stroke);

      final tp = TextPainter(
        text: TextSpan(
          text: n,
          style: TextStyle(color: fg, fontSize: 12, fontWeight: FontWeight.w600),
        ),
        textDirection: TextDirection.ltr,
        maxLines: 2,
        ellipsis: '...',
      )..layout(maxWidth: boxW - 16);
      tp.paint(canvas, Offset(centerX - tp.width / 2, cy - tp.height / 2));
    }

    for (final e in flow.edges) {
      final p1 = positions[e.from];
      final p2 = positions[e.to];
      if (p1 == null || p2 == null) continue;
      final startY = p2.dy >= p1.dy ? p1.dy + boxH / 2 : p1.dy - boxH / 2;
      final endY = p2.dy >= p1.dy ? p2.dy - boxH / 2 : p2.dy + boxH / 2;
      canvas.drawLine(Offset(centerX, startY), Offset(centerX, endY), linePaint);
      final dirSign = endY >= startY ? 1.0 : -1.0;
      canvas.drawLine(Offset(centerX, endY), Offset(centerX - 6, endY - 6 * dirSign), linePaint);
      canvas.drawLine(Offset(centerX, endY), Offset(centerX + 6, endY - 6 * dirSign), linePaint);

      if (e.label.isNotEmpty) {
        final lp = TextPainter(
          text: TextSpan(
            text: e.label,
            style: TextStyle(color: accent, fontSize: 11, fontWeight: FontWeight.bold),
          ),
          textDirection: TextDirection.ltr,
          maxLines: 1,
          ellipsis: '...',
        )..layout(maxWidth: boxW - 24);
        lp.paint(canvas, Offset(centerX + 10, (startY + endY) / 2 - lp.height / 2));
      }
    }
  }

  @override
  bool shouldRepaint(covariant _NetworkFlowPainter oldDelegate) =>
      oldDelegate.flow != flow || oldDelegate.isDark != isDark;
}

List<String> _extractFlowNodes(String code) {
  final parsed = _tryParseFlow(code);
  return parsed?.nodes ?? const <String>[];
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
    const rowH = 66.0;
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
        final stepIdx = seq.steps.indexOf(st) + 1;
        final numberedLabel = '$stepIdx. ${st.label}';
        final safeMaxW = (size.width - 36).clamp(110.0, 500.0);
        final rawMidX = (x1 + x2) / 2;
        final clampedX = rawMidX.clamp(safeMaxW / 2 + 18, size.width - safeMaxW / 2 - 18);
        _drawText(
          canvas,
          numberedLabel,
          Offset(clampedX, y - 15),
          maxWidth: safeMaxW,
          color: textColor,
          fontSize: 11.2,
          bold: true,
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


String _formatQuizChapterTitle(dynamic rawChapter, bool isArabic) {
  final s = (rawChapter ?? '').toString().trim();
  final m = RegExp(r'\d+').firstMatch(s);
  final numStr = m?.group(0);
  const arNames = {
    '1': 'الشابتر 1: مقدمة الشبكات',
    '2': 'الشابتر 2: طبقة التطبيق',
    '3': 'الشابتر 3: طبقة النقل',
    '4': 'الشابتر 4: طبقة الشبكة (Data Plane)',
    '5': 'الشابتر 5: التوجيه (Control Plane)',
    '6': 'الشابتر 6: طبقة الربط والـ LAN',
  };
  const enNames = {
    '1': 'Chapter 1: Networking Basics',
    '2': 'Chapter 2: Application Layer',
    '3': 'Chapter 3: Transport Layer',
    '4': 'Chapter 4: Network Layer',
    '5': 'Chapter 5: Routing & Control',
    '6': 'Chapter 6: Link Layer & LAN',
  };
  if (numStr != null) {
    return isArabic ? (arNames[numStr] ?? 'الشابتر $numStr') : (enNames[numStr] ?? 'Chapter $numStr');
  }
  return s.isEmpty ? (isArabic ? 'شابتر الشبكات' : 'NES 312 Chapter') : s;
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

Uint8List _normalizeWavBytes(Uint8List rawBytes) {
  if (rawBytes.length <= 44) return rawBytes;
  final out = Uint8List.fromList(rawBytes);
  final bd = ByteData.sublistView(out);
  int maxPeak = 1;
  for (int i = 44; i + 1 < out.length; i += 2) {
    final s = bd.getInt16(i, Endian.little).abs();
    if (s > maxPeak) maxPeak = s;
  }
  // رفع الصوت الخفيف تلقائياً للوصول إلى مستوى واضح دون تشويه
  double gain = 24000.0 / maxPeak;
  if (gain < 1.0) gain = 1.0;
  if (gain > 8.0) gain = 8.0;
  if (gain <= 1.05) return out;
  for (int i = 44; i + 1 < out.length; i += 2) {
    final s = bd.getInt16(i, Endian.little);
    final boosted = (s * gain).round().clamp(-32767, 32767);
    bd.setInt16(i, boosted, Endian.little);
  }
  return out;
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
    final isAr = isArabic;
    if (imageCount > 0) return isArabic ? 'تحليل صورة ($imageCount)' : 'Image analysis ($imageCount)';
    final raw = (question ?? '').toString().trim();
    final secMatch = RegExp(r'(\d+\.\d+(?:\.\d+)?)').firstMatch(raw);
    final chMatch = RegExp(r'(?:chapter|شابتر|ch)\s*(\d+)', caseSensitive: false).firstMatch(raw);

    const topics = <String, String>{
      'udp': 'UDP',
      'tcp': 'TCP',
      'http': 'HTTP',
      'dns': 'DNS',
      'link layer': 'Link Layer',
      'transport': 'Transport Layer',
      'network': 'Network Layer',
      'routing': 'Routing',
      'congestion': 'Congestion Control',
      'socket': 'Sockets',
    };
    final low = raw.toLowerCase();
    String topic = '';
    for (final entry in topics.entries) {
      if (low.contains(entry.key)) {
        topic = entry.value;
        break;
      }
    }

    final parts = <String>[];
    if (chMatch != null) parts.add('CH ${chMatch.group(1)}');
    if (secMatch != null) parts.add('Sec ${secMatch.group(1)}');
    if (topic.isNotEmpty) parts.add(topic);
    if (parts.isNotEmpty) return parts.join(' · ');

    final cleaned = raw
        .replaceAll(RegExp(r'^(هيدي|بدي|اعطيني|عطيني|سوي|شغل|فيديو|مقطع|لـ|عن|تاع)\s+', caseSensitive: false), '')
        .replaceAll(RegExp(r'\s+'), ' ')
        .trim();
    if (cleaned.isEmpty) return isAr ? 'محادثة جديدة' : 'New Chat';
    final words = cleaned.split(' ').take(4).join(' ');
    return words.length > 36 ? '${words.substring(0, 36).trim()}…' : words;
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
  final List<Map<String, dynamic>> videos;

  ChatMessage({
    required this.id,
    required this.text,
    required this.isUser,
    List<String>? imagePaths,
    String? singleImagePath,
    DateTime? createdAt,
    this.videos = const [],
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
        if (videos.isNotEmpty) 'videos': videos,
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
      videos: ((json['videos'] as List?) ?? const [])
          .whereType<Map>()
          .map((e) => Map<String, dynamic>.from(e))
          .toList(),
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
  static const int _dailyMyVideoLimit = 3;
  static const String _myVideoQuotaKey = 'net_ai_my_video_quota_v1';
  int _myVideoUsedToday = 0;
  String _myVideoQuotaDay = '';
  Map<String, dynamic>? _activeMyVideoSlidesDoc;
  int _mySlideIndex = 0;
  String? _playingMyVideoId;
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

  bool _isTopicClearForVideo(String raw) {
    final t = raw.trim().replaceAll(RegExp(r'\s+'), ' ');
    if (t.length < 2) return false;
    final words = t.split(' ').where((w) => w.isNotEmpty).toList();
    if (words.isEmpty) return false;
    final hasValidToken = words.any((w) {
      final cleaned = w.replaceAll(RegExp(r'[^\u0600-\u06FFa-zA-Z0-9-]'), '');
      if (cleaned.length < 2) return false;
      // رفض الكلمات العربية أو الإنجليزية العشوائية بدون حروف علة/تشكيل واضح أو مكررة بشكل غريب
      if (RegExp(r'(.)\1{3,}').hasMatch(cleaned)) return false;
      final isLatin = RegExp(r'^[a-zA-Z0-9-]+$').hasMatch(cleaned);
      if (isLatin && cleaned.length >= 4 && !RegExp(r'[aeiouAEIOU]').hasMatch(cleaned)) {
        return false;
      }
      return true;
    });
    if (!hasValidToken) return false;
    final letterCount = RegExp(r'[\u0600-\u06FFa-zA-Z]').allMatches(t).length;
    return letterCount >= 2;
  }

  bool _isConnected = true;

  // تسجيل صوتي فعلي: رمادي غامق في الصمت، وأبيض أثناء الكلام
  bool _isRecordingVoice = false;
  bool _isTranscribing = false;
  final stt.SpeechToText _speech = stt.SpeechToText();
  final AudioRecorder _audioRecorder = AudioRecorder();
    Timer? _micAmpTimer;
  Timer? _maxVoiceRecordTimer;
  static const Duration _maxVoiceDuration = Duration(minutes: 3);
  String? _activeRecordPath;
  bool _nativeSttAvailable = false;
  String _liveSpokenText = '';
  bool _isSpeakingNow = false;
  Process? _recProcess;
  StreamSubscription<List<int>>? _recSub;
  final List<int> _recordedPcmBytes = [];

  // حالة صفحة الكويزات والفيديوهات
  bool _showMyVideosView = false;
  bool _showArabicSubtitle = true;
  bool _translateToArabic = true;
  String _currentArabicSubtitle = '';
  bool _isGeneratingVideo = false;
  static const String _myVideosPrefKey = 'net_ai_my_generated_videos_v1';
  List<Map<String, String>> _myGeneratedVideos = [];
  String? _selectedMyVideoKey;
  bool _myVideoFullscreen = false;
  bool _showQuizView = false;
  bool _showVideosView = false;
  Map<int, List<Map<String, String>>> _chapterVideos = <int, List<Map<String, String>>>{};
  int _selectedVideoChapter = 1;
  String? _selectedVideoUrl;
  String? _activeVideoUrl;
  String? _myVideoUrl;
  String? _activeCatalogVideoUrl;
  String? _catalogVideoUrl;
  WebViewController? _activeWebCtrl;
  bool _webViewSupported = false;
  Player? _mkPlayer;
  final Map<String, String> _streamUrlCache = {};
  bool _depsPreparedOnce = false;
  VideoController? _mkVideoController;
  Player? _myPlayer;
  VideoController? _myVideoController;
  bool _isPreparingVideo = false;
  WebViewController? _inAppWebCtrl;
  Process? _mpvProc;
  double _videoDownloadProgress = 0.0;
  String? _activeVideoTitle;
  WebViewController? _videoWebCtrl;
  int _quizCount = 5;
  String _quizDifficulty = 'hard';
  String _quizType = 'mixed';
  String _quizChaptersMode = 'all';
  final TextEditingController _quizChaptersCtrl = TextEditingController();
  bool _isGeneratingQuiz = false;
  String? _quizError;
  String? _quizErrorKind;
  List<dynamic> _quizQuestions = [];
  final Map<int, String> _selectedMcqAnswers = {};
  final Set<int> _revealedAnswers = {};

  bool _isPlayableMediaUrl(String? u) {
    final s = (u ?? '').trim().toLowerCase();
    if (s.isEmpty) return false;
    if (s.endsWith('.json')) return false;
    return s.startsWith('http://') || s.startsWith('https://') || s.startsWith('/') || s.startsWith('file://');
  }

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
    _loadMyGeneratedVideos();
  }

  double? _lastAmpDb;
  int _unchangedAmpTicks = 0;

  void _startMicAmplitudeMonitor() {
    _maxVoiceRecordTimer?.cancel();
    _maxVoiceRecordTimer = null;
    _stopMicAmplitudeMonitor();
    _lastAmpDb = null;
    _unchangedAmpTicks = 0;
    _micAmpTimer = Timer.periodic(const Duration(milliseconds: 100), (_) async {
      if (!mounted || !_isRecordingVoice) {
        _stopMicAmplitudeMonitor();
        return;
      }
      try {
        final amp = await _audioRecorder.getAmplitude();
        final currentDb = amp.current;
        if (_lastAmpDb != null && (currentDb - _lastAmpDb!).abs() < 0.1) {
          _unchangedAmpTicks++;
        } else {
          _unchangedAmpTicks = 0;
        }
        _lastAmpDb = currentDb;

        final speakingNow = (currentDb > -26.0) && (_unchangedAmpTicks < 3);
        if (mounted && _isSpeakingNow != speakingNow) {
          setState(() => _isSpeakingNow = speakingNow);
        }
      } catch (_) {
        if (mounted && _isSpeakingNow) {
          setState(() => _isSpeakingNow = false);
        }
      }
    });
  }

  void _stopMicAmplitudeMonitor() {
    _micAmpTimer?.cancel();
    _micAmpTimer = null;
  }


  @override
  void dispose() {
    _stopMicAmplitudeMonitor();
    _msgFocusNode.dispose();
    _quizChaptersCtrl.dispose();
    _msgController.dispose();
    _scrollController.dispose();
    super.dispose();
  }

  void _stopRecProcessQuietly() {
    try {
      _recProcess?.kill(ProcessSignal.sigterm);
    } catch (_) {}
    _recProcess = null;
  }

  String _polishVoiceTranscript(String rawText, {required bool isArabic}) {
    var t = rawText.trim();
    if (t.isEmpty) return '';

    // إزالة وسوم الأصوات المربعة/الدائرية فقط مع الإبقاء على محتوى الكلام
    t = t.replaceAll(RegExp(r'\[[^\]]*\]'), ' ');
    t = t.replaceAll(RegExp(r'\([^)]*\)'), ' ');
    t = t.replaceAll(RegExp(r'\s+'), ' ').trim();
    if (t.isEmpty) return '';

    // تجاهل الهلوسات الواضحة فقط عند السكوت التام
    final lowerTrim = t.toLowerCase().trim();
    const silentHallucinations = {
      'thank you.', 'thanks for watching.', 'subscribe', 'bye.',
      'مشترك', 'شكراً للمشاهدة', 'شكرا للمشاهدة', 'اشتركوا في القناة'
    };
    if (silentHallucinations.contains(lowerTrim)) return '';

    if (isArabic) {
      final replacements = <RegExp, String>{
        RegExp(r'\bتكتار\b'): 'تقدر',
        RegExp(r'\bتحكير\b'): 'تحكيلي',
        RegExp(r'\bفاهن\b'): 'فاهم',
        RegExp(r'\bالالكترون\b'): 'الإلكتروني',
        RegExp(r'\bالالكتروني\b'): 'الإلكتروني',
        RegExp(r'\bدكتور الماده\b'): 'دكتور المادة',
        RegExp(r'\bشو اسمه\b'): 'شو اسمه',
      };
      replacements.forEach((pattern, rep) {
        t = t.replaceAll(pattern, rep);
      });
    }

    return t.replaceAll(RegExp(r'\s+'), ' ').trim();
  }

  Future<String> _runWhisperModel({
    required String binPath,
    required String modelPath,
    required String wavPath,
    required String promptText,
    required int threads,
    required bool isArabic,
  }) async {
    final res = await Process.run(
      binPath,
      [
        '-m',
        modelPath,
        '-f',
        wavPath,
        '-l',
        'auto',
        '--prompt',
        promptText,
        '-t',
        '$threads',
        '--best-of',
        '1',
        '--beam-size',
        '1',
        '-nt',
        '--no-timestamps',
      ],
    ).timeout(const Duration(seconds: 18));

    if (res.exitCode != 0) return '';

    final rawLines = res.stdout.toString().split('\n');
    final textLines = <String>[];
    for (final line in rawLines) {
      final trimmed = line.trim();
      if (trimmed.isEmpty) continue;
      final lower = trimmed.toLowerCase();
      if (lower.startsWith('whisper_') ||
          lower.startsWith('main:') ||
          lower.startsWith('system_info:') ||
          lower.startsWith('read_audio_data:')) {
        continue;
      }
      textLines.add(trimmed);
    }
    return _polishVoiceTranscript(textLines.join(' '), isArabic: isArabic);
  }

  Future<String> _transcribeLocallyWithWhisper(String wavPath) async {
    try {
      final audioFile = File(wavPath);
      if (!await audioFile.exists() || await audioFile.length() < 400) {
        return '';
      }

      final home = Platform.environment['HOME'] ?? '';
      final cwd = Directory.current.path;
      final binCandidates = <String>[
        if (home.isNotEmpty) '$home/Desktop/net.ai project/backend/whisper.cpp/build/bin/whisper-cli',
        '$cwd/backend/whisper.cpp/build/bin/whisper-cli',
        '$cwd/../../backend/whisper.cpp/build/bin/whisper-cli',
        '$cwd/whisper.cpp/build/bin/whisper-cli',
        if (home.isNotEmpty) '$home/.local/share/net_ai/whisper/whisper-cli',
        '/usr/local/bin/whisper-cli',
        '/usr/bin/whisper-cli',
      ];

      String? binPath;
      for (final b in binCandidates) {
        if (b.isNotEmpty && await File(b).exists()) {
          binPath = b;
          break;
        }
      }
      if (binPath == null) return '';

      final smallCandidates = <String>[
        if (home.isNotEmpty) '$home/Desktop/net.ai project/backend/whisper.cpp/models/ggml-small-q5_1.bin',
        '$cwd/backend/whisper.cpp/models/ggml-small-q5_1.bin',
        '$cwd/../../backend/whisper.cpp/models/ggml-small-q5_1.bin',
      ];
      final baseCandidates = <String>[
        if (home.isNotEmpty) '$home/Desktop/net.ai project/backend/whisper.cpp/models/ggml-base-q5_1.bin',
        '$cwd/backend/whisper.cpp/models/ggml-base-q5_1.bin',
        '$cwd/../../backend/whisper.cpp/models/ggml-base-q5_1.bin',
      ];

      String? smallModel;
      for (final m in smallCandidates) {
        if (m.isNotEmpty && await File(m).exists()) {
          smallModel = m;
          break;
        }
      }

      String? baseModel;
      for (final m in baseCandidates) {
        if (m.isNotEmpty && await File(m).exists()) {
          baseModel = m;
          break;
        }
      }

      final primaryModel = smallModel ?? baseModel;
      if (primaryModel == null) return '';

      final isAr = widget.isArabic;
      final promptText = isAr
          ? 'شابتر، سكشن، فيديو، بروتوكول، شبكة، TCP، UDP، IP، DNS، HTTP.'
          : 'chapter, section, video, protocol, TCP, UDP, IP, DNS, HTTP, RTT.';

      final cpuCount = Platform.numberOfProcessors;
      final threads = (cpuCount >= 8 ? 6 : (cpuCount > 1 ? cpuCount - 1 : 2)).clamp(2, 8);

      final firstTry = await _runWhisperModel(
        binPath: binPath,
        modelPath: primaryModel,
        wavPath: wavPath,
        promptText: promptText,
        threads: threads,
        isArabic: isAr,
      );
      if (firstTry.isNotEmpty) return firstTry;

      // محاولة فورية بنموذج base إذا رجّع النموذج الأول فارغاً
      if (baseModel != null && baseModel != primaryModel) {
        final secondTry = await _runWhisperModel(
          binPath: binPath,
          modelPath: baseModel,
          wavPath: wavPath,
          promptText: promptText,
          threads: threads,
          isArabic: isAr,
        );
        if (secondTry.isNotEmpty) return secondTry;
      }
    } catch (_) {}
    return '';
  }


  Future<void> _startMicRecording() async {
    if (_isRecordingVoice || _isSending || _isTranscribing) return;
    _recordedPcmBytes.clear();
    _liveSpokenText = '';
    _activeRecordPath = null;
    _nativeSttAvailable = false;

    try {
      final hasPerm = await _audioRecorder.hasPermission();
      if (!hasPerm) {
        if (mounted) {
          _showAlertBox(
            _t('يرجى السماح بصلاحية المايكروفون أولاً.', 'Please grant microphone permission first.'),
            isError: true,
          );
        }
        return;
      }

      final tmpPath =
          '${Directory.systemTemp.path}/net_ai_mic_${DateTime.now().millisecondsSinceEpoch}.wav';
      await _audioRecorder.start(
        const RecordConfig(
          encoder: AudioEncoder.wav,
          sampleRate: 16000,
          numChannels: 1,
        ),
        path: tmpPath,
      );
      _maxVoiceRecordTimer?.cancel();
      _maxVoiceRecordTimer = Timer(_maxVoiceDuration, () async {
        if (!mounted || !_isRecordingVoice) return;
        final spokenText = await _stopMicAndTranscribe();
        if (!mounted) return;
        if (spokenText.isNotEmpty) {
          final current = _msgController.text.trim();
          _msgController.text = current.isEmpty ? spokenText : '$current $spokenText';
        }
        _showAlertBox(
          _t(
            'مسموح بحد أقصى 3 دقائق تفريغ صوتي لكل رسالة. تم إيقاف التسجيل وإرسال المقطع.',
            'Maximum 3 minutes of voice transcription allowed per message. Recording stopped and sent.',
          ),
        );
      });
      _activeRecordPath = tmpPath;

      if (mounted) {
        setState(() {
          _isSpeakingNow = false;
          _isRecordingVoice = true;
        });
        _startMicAmplitudeMonitor();
      }
    } catch (e) {
      if (mounted) {
        setState(() {
          _isRecordingVoice = false;
          _isSpeakingNow = false;
        });
        _showAlertBox(
          _t('تعذر بدء التسجيل: $e', 'Failed to start recording: $e'),
          isError: true,
        );
      }
    }
  }

  Future<String> _stopMicAndTranscribe() async {
    try {
      if (false) {
        await _speech.stop();
      }
    } catch (_) {}
    if (_liveSpokenText.trim().isNotEmpty) {
      final captured = _liveSpokenText.trim();
      _liveSpokenText = '';
      return _polishVoiceTranscript(captured, isArabic: widget.isArabic);
    }

    String? recPath = _activeRecordPath;
    _activeRecordPath = null;
    _liveSpokenText = '';
    _nativeSttAvailable = false;

    try {
      if (await _audioRecorder.isRecording()) {
        final stoppedPath = await _audioRecorder.stop();
        if (stoppedPath != null && stoppedPath.trim().isNotEmpty) {
          recPath = stoppedPath.trim();
        }
      }
    } catch (_) {}

    _recordedPcmBytes.clear();

    _stopMicAmplitudeMonitor();
    if (mounted) {
      setState(() {
        _isRecordingVoice = false;
        _isSpeakingNow = false;
      });
    }

    if (recPath == null || recPath.isEmpty) {
      if (mounted) {
        _showAlertBox(
          _t('لم يتم حفظ ملف تسجيل صوتي.', 'No recorded audio file was saved.'),
          isError: true,
        );
      }
      return '';
    }

    try {
      final f = File(recPath);
      if (await f.exists()) {
        final len = await f.length();
        if (len > 1024) {
          if (mounted) setState(() => _isTranscribing = true);
          var text = await VoiceApi.transcribeWav(recPath, isArabic: widget.isArabic);
          text = _polishVoiceTranscript(text, isArabic: widget.isArabic);
          if (mounted) setState(() => _isTranscribing = false);
          try {
            await f.delete();
          } catch (_) {}
          if (text.trim().isEmpty && mounted) {
            _showAlertBox(
              _t('لم يتم التقاط كلام واضح، جرّب التحدث بوضوح لثانيتين.', 'No clear speech detected, try speaking clearly for a couple seconds.'),
              isError: true,
            );
          }
          return text.trim();
        } else if (mounted) {
          _showAlertBox(
            _t('التسجيل قصير جدًا أو فارغ.', 'Recording is too short or empty.'),
            isError: true,
          );
        }
        try {
          await f.delete();
        } catch (_) {}
      }
    } catch (e) {
      if (mounted) {
        setState(() => _isTranscribing = false);
        _showAlertBox(
          _t('خطأ أثناء معالجة الصوت: $e', 'Audio processing error: $e'),
          isError: true,
        );
      }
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
        final decoded = jsonDecode(raw);
        if (decoded is List) {
          loaded = decoded
              .whereType()
              .map((e) => ChatSession.fromJson(Map<String, dynamic>.from(e)))
              .where((s) => s.messages.isNotEmpty)
              .toList();
        }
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
          .timeout(const Duration(seconds: 15));
      if (!mounted) return;
      setState(() => _isConnected = resp.statusCode == 200);
    } catch (_) {
      if (!mounted) return;
      setState(() => _isConnected = false);
    }
  }

  void _notifyMaxImagesReached() {
    _showAlertBox(
      _t(
        'الحد الأقصى لكل رسالة هو 3 صور.',
        'Maximum limit per message is 3 images.',
      ),
      isError: true,
      localizedMessageBuilder: () => _t(
        'الحد الأقصى لكل رسالة هو 3 صور.',
        'Maximum limit per message is 3 images.',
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
    if (_attachedImagePaths.length >= 3) {
      _showAlertBox(
        _t(
          'الحد الأقصى لكل رسالة هو 3 صور.',
          'Maximum limit per message is 3 images.',
        ),
        isError: true,
      );
      return;
    }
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
      final sessionHistory = <Map<String, String>>[];
      try {
        final msgs = session.messages;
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
        const int maxContextMessages = 14;
        if (sessionHistory.length > maxContextMessages) {
          sessionHistory.removeRange(0, sessionHistory.length - maxContextMessages);
        }
      } catch (_) {}

      final payload = <String, dynamic>{
        'question': text,
        'top_k': 5,
        'shown_video_ids': await VideoLibrary.shownIds(),
        'image_base64': encodedImages.isNotEmpty ? encodedImages.first : null,
        if (sessionHistory.isNotEmpty) 'history': sessionHistory,
      };
      if (encodedImages.isNotEmpty) {
        payload['images_base64'] = encodedImages;
      }

      final resp = await http
          .post(
            Uri.parse('$kChatBackendUrl/ask'),
            headers: {'Content-Type': 'application/json'},
            body: jsonEncode(payload),
          )
          .timeout(const Duration(seconds: 45));

      if (!mounted) return;
      if (resp.statusCode == 200) {
        final data = jsonDecode(utf8.decode(resp.bodyBytes)) as Map<String, dynamic>;
        final answerText = (data['answer'] ?? data['response'] ?? '').toString().trim();
        var replyText = answerText;
        final replyMermaid = (data['mermaid'] ?? '').toString().trim();
        if (replyMermaid.isNotEmpty && !replyText.contains('```mermaid')) {
          replyText = '$replyText\n\n```mermaid\n$replyMermaid\n```'.trim();
        }
        var rawVideos = data['videos'];
        final offer = data['video_offer'];
        if ((rawVideos is! List || rawVideos.isEmpty) && offer is Map && offer['videos'] is List) {
          rawVideos = offer['videos'];
          replyText = '$answerText\n\n${_t('بدك تحضر فيديو يشرح هذا القسم؟', 'Want to watch a video about this section?')}';
        }
        final replyVideos = rawVideos is List
            ? rawVideos.whereType<Map>().map((e) => Map<String, dynamic>.from(e)).toList()
            : <Map<String, dynamic>>[];
        setState(() {
          session.messages.add(
            ChatMessage(
              id: '${DateTime.now().microsecondsSinceEpoch}_a',
              text: replyText.isNotEmpty
                  ? replyText
                  : _t('لم يتم استلام نص من الخادم.', 'Empty response from server.'),
              isUser: false,
              videos: replyVideos,
            ),
          );
          _isSending = false;
        });
        await _saveSessions();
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
        await _saveSessions();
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
        await _saveSessions();
      }
    }
  }

  List<Map<String, String>> _allCourseVideos = [];
  String? _selectedVideoKey;
  String? _videoStatusMessage;
  Map<String, double> _videoWatchPercent = <String, double>{};
  Set<String> _videoWatchedIds = <String>{};

  String _normalizeNetworkVideoTitle(String rawTitle, int fallbackIndex) {
    final cleaned = rawTitle.trim();
    final match = RegExp(r'network\s*vid(?:eo|oe)?\s*(\d+)', caseSensitive: false)
        .firstMatch(cleaned);
    if (match != null) {
      return 'Network Video ${match.group(1)}';
    }
    return cleaned.isNotEmpty ? cleaned : 'Network Video $fallbackIndex';
  }

  String _videoEntryId(Map<String, String> item, int index) {
    final title = (item['title'] ?? '').trim();
    return title.isNotEmpty ? title : 'video_$index';
  }

  Future<void> _loadVideoWatchProgress() async {
    try {
      final prefs = await SharedPreferences.getInstance();
      final pctList = prefs.getStringList('network_video_pct_v1') ?? const <String>[];
      final watchedList = prefs.getStringList('network_video_watched_v1') ?? const <String>[];
      final pctMap = <String, double>{};
      for (final entry in pctList) {
        final sep = entry.lastIndexOf('::');
        if (sep > 0) {
          final id = entry.substring(0, sep);
          final val = double.tryParse(entry.substring(sep + 2));
          if (val != null) {
            pctMap[id] = val.clamp(0.0, 100.0);
          }
        }
      }
      if (!mounted) return;
      setState(() {
        _videoWatchPercent = pctMap;
        _videoWatchedIds = watchedList.toSet();
      });
    } catch (_) {}
  }

  Future<void> _saveVideoWatchProgress() async {
    try {
      final prefs = await SharedPreferences.getInstance();
      final pctList = _videoWatchPercent.entries
          .map((e) => '${e.key}::${e.value.toStringAsFixed(1)}')
          .toList();
      await prefs.setStringList('network_video_pct_v1', pctList);
      await prefs.setStringList('network_video_watched_v1', _videoWatchedIds.toList());
    } catch (_) {}
  }

  Future<void> _updateVideoProgress(String videoId, double percent, {bool persist = false}) async {
    final clamped = percent.clamp(0.0, 100.0);
    final prev = _videoWatchPercent[videoId] ?? 0.0;
    final nextPct = clamped > prev ? clamped : prev;
    final markWatched = nextPct >= 1.0 || _videoWatchedIds.contains(videoId);
    if (!mounted) return;
    setState(() {
      _videoWatchPercent[videoId] = nextPct;
      if (markWatched) {
        _videoWatchedIds.add(videoId);
      }
    });
    if (persist) {
      await _saveVideoWatchProgress();
    }
  }

  Future<void> _toggleVideoWatchedManual(String videoId) async {
    final isCurrentlyWatched = _videoWatchedIds.contains(videoId);
    setState(() {
      if (isCurrentlyWatched) {
        _videoWatchedIds.remove(videoId);
      } else {
        _videoWatchedIds.add(videoId);
        if ((_videoWatchPercent[videoId] ?? 0.0) < 100.0) {
          _videoWatchPercent[videoId] = 100.0;
        }
      }
    });
    await _saveVideoWatchProgress();
  }

  Future<void> _loadChapterVideos() async {
    await _loadVideoWatchProgress();
    try {
      final raw = await rootBundle.loadString('assets/network_videos.txt');
      final parsed = <Map<String, String>>[];
      int idx = 0;
      for (final rawLine in raw.split('\n')) {
        final line = rawLine.trim();
        if (line.isEmpty || line.startsWith('#')) continue;
        String titlePart = '';
        String urlPart = '';
        if (line.contains('|')) {
          final parts = line.split('|');
          titlePart = parts.first.trim();
          urlPart = parts.sublist(1).join('|').trim();
        } else if (line.contains('->')) {
          final parts = line.split('->');
          titlePart = parts.first.trim();
          urlPart = parts.sublist(1).join('->').trim();
        } else {
          final urlMatch = RegExp(r'https?://\S+').firstMatch(line);
          if (urlMatch != null) {
            urlPart = urlMatch.group(0)!.trim();
            titlePart = line.replaceAll(urlPart, '').trim();
          }
        }
        if (titlePart.isEmpty && urlPart.isEmpty) continue;
        idx += 1;
        final title = _normalizeNetworkVideoTitle(titlePart, idx);
        parsed.add({
          'chapter': '1',
          'title': title,
          'title_ar': title,
          'title_en': title,
          'url': urlPart,
        });
      }
      if (!mounted) return;
      setState(() {
        _allCourseVideos = parsed;
        _selectedVideoKey = parsed.isNotEmpty ? _videoEntryId(parsed.first, 0) : null;
      });
    } catch (e) {
      debugPrint('Failed to load assets/network_videos.txt: $e');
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
    return _allCourseVideos;
  }

  String _videoItemKey(Map<String, String> v, int index) {
    return _videoEntryId(v, index);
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
        await Process.run('bash', [scriptPath]).timeout(const Duration(seconds: 15));
      }
    } catch (e) {
      debugPrint('Auto dependency setup skipped/error: $e');
    }
  }

  Future<void> _stopCurrentVideoPlayback() async {
    final activeId = _selectedVideoKey;
    if (activeId != null && _mkPlayer != null) {
      final posMs = _mkPlayer!.state.position.inMilliseconds;
      final durMs = _mkPlayer!.state.duration.inMilliseconds;
      if (durMs > 0 && posMs > 0) {
        await _updateVideoProgress(activeId, (posMs / durMs) * 100.0, persist: true);
      }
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
      unawaited(() async {
        try { await oldPlayer.pause(); } catch (_) {}
        try { await oldPlayer.dispose(); } catch (_) {}
      }());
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

  final Map<String, String> _assetVideoUrlCache = <String, String>{};

  Future<String?> _lookupUrlFromNetworkVideosAsset(String targetTitle) async {
    final key = targetTitle.trim().toLowerCase();
    if (key.isEmpty) return null;
    if (_assetVideoUrlCache.containsKey(key)) {
      return _assetVideoUrlCache[key];
    }
    try {
      final raw = await rootBundle.loadString('assets/network_videos.txt');
      for (final rawLine in raw.split('\n')) {
        final line = rawLine.trim();
        if (line.isEmpty || line.startsWith('#')) continue;
        if (line.contains('|')) {
          final parts = line.split('|');
          final candidateTitle = parts.first.trim().toLowerCase();
          final candidateUrl = parts.sublist(1).join('|').trim();
          if (candidateTitle.isNotEmpty && candidateUrl.isNotEmpty) {
            _assetVideoUrlCache[candidateTitle] = candidateUrl;
          }
        }
      }
      return _assetVideoUrlCache[key];
    } catch (_) {}
    return null;
  }



  Future<void> _playSelectedVideo() async {
    if (_isPreparingVideo) return;

    if (_allCourseVideos.isEmpty) {
      await _loadChapterVideos();
    }
    if (_allCourseVideos.isEmpty) {
      setState(() {
        _videoStatusMessage = _t(
          'لا توجد فيديوهات في ملف assets/network_videos.txt.',
          'No videos found in assets/network_videos.txt.',
        );
      });
      return;
    }

    Map<String, String> chosen = _allCourseVideos.first;
    for (int i = 0; i < _allCourseVideos.length; i++) {
      if (_videoEntryId(_allCourseVideos[i], i) == _selectedVideoKey) {
        chosen = _allCourseVideos[i];
        break;
      }
    }

    final title = (chosen['title'] ?? '').trim().isNotEmpty
        ? (chosen['title'] ?? '').trim()
        : _t(chosen['title_ar'] ?? '', chosen['title_en'] ?? '');
    final assetUrl = await _lookupUrlFromNetworkVideosAsset(title);
    final url = (assetUrl ?? chosen['url'] ?? '').trim();
    if (url.isEmpty) {
      setState(() {
        _videoStatusMessage = _t(
          'تعذر إيجاد رابط الفيديو ($title) في ملف النص.',
          'Could not find URL for $title in text file.',
        );
      });
      return;
    }

    await _stopCurrentVideoPlayback();

    if (!mounted) return;
    setState(() {
      _isPreparingVideo = true;
      _videoStatusMessage = _t(
        'جاري تجهيز الفيديو ($title)...',
        'Preparing video ($title)...',
      );
    });

    try {
      String mediaTarget = (_streamUrlCache[url] ?? '').trim();
      final ytdlpBin = mediaTarget.isEmpty ? await _resolveYtDlpExecutable() : null;

      if (mediaTarget.isEmpty && ytdlpBin != null) {
        try {
          final res = await Process.run(
            ytdlpBin,
            [
              '--no-playlist',
              '--no-warnings',
              '--no-check-formats',
              '--socket-timeout',
              '2',
              '--retries',
              '0',
              '--extractor-args',
              'youtube:player_client=android,web',
              '-f',
              'best[height<=720][acodec!=none][vcodec!=none]/best[acodec!=none][vcodec!=none]/best[height<=720]/best',
              '-g',
              url,
            ],
          ).timeout(const Duration(seconds: 4));

          if (res.exitCode == 0) {
            final lines = res.stdout
                .toString()
                .split('\n')
                .map((s) => s.trim())
                .where((s) => s.startsWith('http'))
                .toList();
            if (lines.isNotEmpty) {
              mediaTarget = lines.first;
              _streamUrlCache[url] = mediaTarget;
            }
          }
        } catch (_) {
          // Proceed immediately to player within strict time budget
        }
      }

      if (mediaTarget.isEmpty) {
        mediaTarget = url;
      }

      MediaKit.ensureInitialized();
      final player = Player(configuration: PlayerConfiguration(vo: Platform.isLinux ? 'x11' : null));
      final videoCtrl = VideoController(
        player,
        configuration: const VideoControllerConfiguration(
          enableHardwareAcceleration: false,
        ),
      );

      try {
        final np = player.platform as dynamic;
        await np.setProperty('cache', 'yes');
        await np.setProperty('cache-secs', '4');
        await np.setProperty('demuxer-max-bytes', '16777216');
        await np.setProperty('demuxer-max-back-bytes', '4194304');
        await np.setProperty('scale', 'bilinear');
        await np.setProperty('cscale', 'bilinear');
        await np.setProperty('dscale', 'bilinear');
        await np.setProperty('video-sync', 'audio');
        await np.setProperty('framedrop', 'vo');
        await np.setProperty('mute', 'no');
        await np.setProperty('volume', '100');
        await np.setProperty('ytdl', 'yes');
        await np.setProperty(
          'ytdl-format',
          'best[height<=720][acodec!=none][vcodec!=none]/best[acodec!=none][vcodec!=none]/best[height<=720]/best',
        );
      } catch (_) {}

      final videoId = title;
      player.stream.error.listen((err) {
        if (!mounted || _mkPlayer != player) return;
        setState(() {
          _videoStatusMessage = _t(
            'خطأ في مشغل الفيديو: $err',
            'Player stream error: $err',
          );
        });
      });

      player.stream.position.listen((pos) {
        if (!mounted || _mkPlayer != player) return;
        final durMs = player.state.duration.inMilliseconds;
        if (durMs > 0) {
          final pct = (pos.inMilliseconds / durMs) * 100.0;
          final prevPct = _videoWatchPercent[videoId] ?? 0.0;
          if (pct - prevPct >= 1.0 || (prevPct < 1.0 && pct >= 1.0) || pct >= 95.0) {
            _updateVideoProgress(
              videoId,
              pct,
              persist: (prevPct < 1.0 && pct >= 1.0) || pct >= 95.0,
            );
          }
        }
      });

      try {
        await player.open(Media(mediaTarget), play: true).timeout(const Duration(seconds: 8));
      } catch (e) {
        if (mounted) {
          setState(() {
            _isPreparingVideo = false;
            _videoStatusMessage = _t('تعذر تشغيل الفيديو: $e', 'Failed to play video: $e');
          });
        }
        unawaited(() async { try { await player.dispose(); } catch (_) {} }());
        return;
      }
      try {
        await player.setVolume(100);
        await player.setAudioTrack(AudioTrack.auto());
      } catch (_) {}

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
      if (!mounted) return;
      setState(() {
        _isPreparingVideo = false;
        _videoStatusMessage = _t(
          'تعذر تشغيل الفيديو خلال الوقت المحدد: $e',
          'Could not start video within time limit: $e',
        );
      });
    }
  }

  Future<void> _loadMyGeneratedVideos() async {
    try {
      final prefs = await SharedPreferences.getInstance();
      final raw = prefs.getString(_myVideosPrefKey);
      if (raw == null || raw.trim().isEmpty) return;
      final decoded = jsonDecode(raw);
      if (decoded is! List) return;
      final list = <Map<String, String>>[];
      for (final item in decoded) {
        if (item is Map) {
          final map = <String, String>{};
          item.forEach((k, v) {
            if (k != null && v != null) map[k.toString()] = v.toString();
          });
          if ((map['topic'] ?? '').isNotEmpty && ((map['url'] ?? '').isNotEmpty || (map['local_path'] ?? '').isNotEmpty || (map['id'] ?? '').isNotEmpty)) {
            list.add(map);
          }
        }
      }
      if (!mounted) return;
      setState(() {
        _myGeneratedVideos = list;
        if (_selectedMyVideoKey == null && list.isNotEmpty) {
          _selectedMyVideoKey = list.first['id'] ?? list.first['topic'];
        }
      });
    } catch (_) {}
  }

  Future<void> _saveMyGeneratedVideos() async {
    try {
      final prefs = await SharedPreferences.getInstance();
      await prefs.setString(_myVideosPrefKey, jsonEncode(_myGeneratedVideos));
    } catch (_) {}
  }

  Map<String, String>? _findExistingGeneratedVideo(String topic) {
    final norm = topic.trim().toLowerCase();
    for (final v in _myGeneratedVideos) {
      final t = (v['topic'] ?? '').trim().toLowerCase();
      if (t == norm || (t.isNotEmpty && norm.length >= 4 && (t.contains(norm) || norm.contains(t)))) {
        return v;
      }
    }
    return null;
  }

  // يعيد null إذا كان الموضوع صالحاً، أو رسالة مناسبة حسب نوع المشكلة
  String? _validateVideoInputDynamic(String input) {
    final raw = input.trim();
    if (raw.isEmpty) {
      return _t(
        'المدخل فارغ؛ اكتب موضوعاً أو سؤالاً واضحاً في شبكات الحاسوب.',
        'Input is empty; enter a clear Computer Networks topic or question.',
      );
    }

    final normalized = raw
        .replaceAll(RegExp(r'[؟\?!\.,:;،\-_/\\]+'), ' ')
        .replaceAll(RegExp(r'\s+'), ' ')
        .trim();
    final lower = normalized.toLowerCase();

    // 1. كشف الكلام العشوائي أو الطلاسم أو التكرار غير المفهوم
    final compactNoSpace = raw.replaceAll(RegExp(r'\s+'), '');
    if (RegExp(r'(.)\1{2,}').hasMatch(compactNoSpace) || RegExp(r'(.{2,3})\1+').hasMatch(compactNoSpace.toLowerCase())) {
      return _t(
        'المدخل غير مفهوم أو عشوائي؛ اكتب عبارة واضحة وذات معنى.',
        'The input is random or unclear; write a clear, meaningful phrase.',
      );
    }

    final words = normalized.split(' ').where((w) => w.isNotEmpty).toList();
    if (words.isEmpty) {
      return _t(
        'المدخل غير مفهوم أو عشوائي؛ اكتب عبارة واضحة وذات معنى.',
        'The input is random or unclear; write a clear, meaningful phrase.',
      );
    }

    const knownNetworkingTerms = {
      'tcp', 'udp', 'ip', 'ipv4', 'ipv6', 'osi', 'dns', 'dhcp', 'arp', 'nat',
      'http', 'https', 'ftp', 'ssh', 'smtp', 'pop3', 'imap', 'icmp', 'bgp', 'ospf',
      'rip', 'vlan', 'lan', 'wan', 'man', 'pan', 'mac', 'cidr', 'subnet', 'subnetting',
      'router', 'switch', 'hub', 'bridge', 'gateway', 'firewall', 'vpn', 'socket', 'sockets',
      'handshake', 'congestion', 'throughput', 'latency', 'jitter', 'packet', 'packets',
      'frame', 'frames', 'protocol', 'protocols', 'ethernet', 'wifi', 'wi-fi', 'tls', 'ssl',
      'شبكة', 'شبكات', 'بروتوكول', 'بروتوكولات', 'راوتر', 'سويتش', 'موجه', 'مبدل',
      'عنوان', 'ايبي', 'آيبي', 'طبقة', 'طبقات', 'منفذ', 'منافذ', 'حزمة', 'حزم',
      'توجيه', 'تبديل', 'إيثرنت', 'واي فاي', 'جدار ناري', 'تشفير', 'قناع الشبكة', 'تجزئة'
    };

    int gibberishCount = 0;
    int goodCount = 0;
    bool hasNetworkingTerm = false;

    for (final w in words) {
      final tok = w.replaceAll(RegExp(r'[^A-Za-z\u0600-\u06FF0-9]'), '').toLowerCase();
      if (tok.isEmpty) continue;
      if (knownNetworkingTerms.contains(tok)) {
        hasNetworkingTerm = true;
        goodCount++;
        continue;
      }
      if (RegExp(r'^[a-z]+$').hasMatch(tok)) {
        final hasVowel = RegExp(r'[aeiouy]').hasMatch(tok);
        final badConsonants = RegExp(r'[qxzjkv]{2,}|[^aeiouy]{4,}').hasMatch(tok);
        if (tok.length > 15 || (tok.length >= 3 && !hasVowel) || badConsonants) {
          gibberishCount++;
        } else {
          goodCount++;
        }
      } else if (RegExp(r'^[\u0600-\u06FF]+$').hasMatch(tok)) {
        if (tok.length < 2 || tok.length > 12) {
          gibberishCount++;
        } else {
          goodCount++;
        }
      } else if (RegExp(r'^[0-9]+$').hasMatch(tok)) {
        goodCount++;
      } else {
        gibberishCount++;
      }
    }

    if (goodCount == 0 || gibberishCount > goodCount) {
      return _t(
        'المدخل غير مفهوم أو عشوائي؛ اكتب سؤالاً أو موضوعاً واضحاً.',
        'The input is random or unclear; enter a clear question or topic.',
      );
    }

    // 2. كشف السؤال الناقص أو المبهم غير المكتمل
    const incompleteExact = {
      'ما هو', 'ما هي', 'شو هو', 'شو هي', 'ايش هو', 'ايش هي', 'ماهو', 'ماهي',
      'الفرق', 'الفرق بين', 'فرق بين', 'مقارنة', 'قارن بين', 'اشرح', 'اشرح لي',
      'شرح', 'فيديو', 'موضوع', 'سؤال', 'كيف يشتغل', 'كيف يعمل', 'ليش', 'لماذا',
      'عرف', 'وضح', 'ما الفرق', 'شو الفرق',
      'what is', 'what are', 'difference', 'difference between', 'compare',
      'explain', 'explain to me', 'video', 'topic', 'question', 'how it works',
      'how does', 'why', 'define', 'what is the difference'
    };
    if (incompleteExact.contains(lower)) {
      return _t(
        'السؤال غير كامل أو مبهم؛ اكتب السؤال كاملاً وحدد الموضوع المطلوب.',
        'Your question is incomplete or vague; write the full question and specify the topic.',
      );
    }

    const stopWords = {
      'ما', 'هو', 'هي', 'شو', 'ايش', 'الفرق', 'بين', 'او', 'أو', 'و', 'في', 'على',
      'من', 'الى', 'إلى', 'عن', 'كيف', 'لماذا', 'ليش', 'اشرح', 'لي', 'وضح', 'عرف',
      'what', 'is', 'are', 'the', 'difference', 'between', 'or', 'and', 'in', 'on',
      'of', 'to', 'for', 'a', 'an', 'how', 'why', 'explain', 'me', 'about', 'define'
    };
    final coreWords = words.where((w) => !stopWords.contains(w.toLowerCase())).toList();
    if (coreWords.isEmpty || (words.length <= 2 && coreWords.length == 1 && coreWords.first.trim().length < 3)) {
      return _t(
        'السؤال غير كامل أو مبهم؛ اكتب السؤال كاملاً وحدد الموضوع المطلوب.',
        'Your question is incomplete or vague; write the full question and specify the topic.',
      );
    }

    // 3. كشف المواضيع الخارجة عن مادة شبكات الحاسوب أو الأسئلة غير الصحيحة/غير المتعلقة بالشبكات
    const outOfScopeTerms = {
      'كبسة', 'منسف', 'طبخ', 'وصفة', 'مقلوبة', 'شاورما', 'بيتزا', 'قهوة', 'رز', 'دجاج', 'لحم', 'أكل', 'طعام',
      'كرة القدم', 'ميسي', 'رونالدو', 'ريال مدريد', 'برشلونة', 'مباراة', 'فيلم', 'مسلسل', 'أغنية', 'موسيقى',
      'التفاعلات الكيميائية', 'الخلية النباتية', 'الحرب العالمية', 'الإعراب', 'معدة', 'قلب', 'بركان', 'مجرة',
      'recipe', 'cook', 'cooking', 'pizza', 'coffee', 'food', 'football', 'soccer', 'messi', 'ronaldo',
      'movie', 'song', 'music', 'chemistry', 'biology', 'history', 'grammar', 'volcano', 'galaxy'
    };
    for (final kw in outOfScopeTerms) {
      if (lower.contains(kw)) {
        return _t(
          'هذا الموضوع خارج مادة شبكات الحاسوب؛ اكتب موضوعاً يتعلق بالشبكات.',
          'This topic is outside Computer Networks; enter a networking-related topic.',
        );
      }
    }

    if (!hasNetworkingTerm) {
      return _t(
        'هذا المدخل ليس ضمن مادة شبكات الحاسوب؛ اكتب موضوعاً أو سؤالاً خاصاً بالشبكات.',
        'This input is outside Computer Networks; enter a Computer Networks topic or question.',
      );
    }

    return null;
  }


  Future<void> _openGenerateVideoDialog() async {
    if (_isGeneratingVideo) return;
    final ctrl = TextEditingController();
    unawaited(VideoQuota.refresh());
    void closeDialog(BuildContext ctx, String? result) {
      FocusScope.of(ctx).unfocus();
      Navigator.of(ctx).pop(result);
    }

    final topic = await showDialog<String>(
      context: context,
      builder: (ctx) {
        return StatefulBuilder(
          builder: (ctx, setDialogState) {
            final canGenerate = ctrl.text.trim().isNotEmpty;
            return AlertDialog(
              title: Text(
                _t('توليد فيديو تعليمي', 'Generate Educational Video'),
                style: const TextStyle(fontWeight: FontWeight.bold),
              ),
              content: Column(
                mainAxisSize: MainAxisSize.min,
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  Text(
                    _t(
                      'ما هو الموضوع أو السؤال الذي تريد شرحه في فيديو من محتوى المادة؟',
                      'What topic or question would you like explained in a video from course material?',
                    ),
                    style: const TextStyle(fontSize: 13.5),
                  ),
                  if (VideoQuota.label(widget.isArabic).isNotEmpty) ...[
                    const SizedBox(height: 6),
                    Text(
                      VideoQuota.label(widget.isArabic),
                      style: const TextStyle(fontSize: 12, color: Colors.grey),
                    ),
                  ],
                  const SizedBox(height: 12),
                  TextField(
                    controller: ctrl,
                    textDirection: widget.isArabic ? TextDirection.rtl : TextDirection.ltr,
                    onChanged: (_) => setDialogState(() {}),
                    decoration: InputDecoration(
                      hintText: _t('مثال: الفرق بين TCP و UDP', 'e.g., Difference between TCP and UDP'),
                      border: OutlineInputBorder(borderRadius: BorderRadius.circular(10)),
                    ),
                    onSubmitted: (val) {
                      if (val.trim().isNotEmpty) {
                        closeDialog(ctx, val.trim());
                      }
                    },
                  ),
                ],
              ),
              actions: [
                TextButton(
                  onPressed: () => closeDialog(ctx, null),
                  child: Text(_t('إلغاء', 'Cancel')),
                ),
                FilledButton.icon(
                  onPressed: canGenerate ? () => closeDialog(ctx, ctrl.text.trim()) : null,
                  icon: const Icon(Icons.movie_creation_outlined, size: 18),
                  label: Text(_t('توليد', 'Generate')),
                ),
              ],
            );
          },
        );
      },
    );
    if (topic == null || !mounted) return;
    final cleanTopic = topic.trim();
    Future.delayed(const Duration(milliseconds: 600), () {
      try {
        ctrl.dispose();
      } catch (_) {}
    });
    final validationMsg = _validateVideoInputDynamic(cleanTopic);
    if (validationMsg != null) {
      _showAlertBox(validationMsg, isError: true);
      return;
    }



    final existing = _findExistingGeneratedVideo(cleanTopic);
    if (existing != null) {
      final key = existing['id'] ?? existing['topic'];
      setState(() {
        _selectedMyVideoKey = key;
        _showMyVideosView = true;
        _showQuizView = false;
        _showVideosView = false;
        _videoStatusMessage = _t(
          'هذا الفيديو موجود مسبقاً في "فيديوهاتي" وتم فتحه مباشرة.',
          'This topic already exists in "My Videos" and was opened directly.',
        );
      });
      await _openMyVideoReplay(existing);
      return;
    }


    setState(() {
      _isGeneratingVideo = true;
      _videoStatusMessage = _t(
        'جاري التحقق من الطلب...',
        'Checking your request...',
      );
    });

    String? gateJti;
    String deviceIdForVideo = '';
    try {
      deviceIdForVideo = await DeviceId.get();
      final cachedCourse = await CourseCache.lookup(cleanTopic);
      final relatedCourses = cachedCourse == null ? await CourseCache.related(cleanTopic) : <CachedCourse>[];
      // 1) chat server: validation + daily limit (server clock) + course chunks (skipped when already on this device)
      final gate = await VideoApi.gate(
        cleanTopic,
        isArabic: widget.isArabic,
        deviceId: deviceIdForVideo,
        skipContext: cachedCourse != null && cachedCourse.context.isNotEmpty,
      );
      gateJti = gate.jti;
      final courseContext = cachedCourse != null && cachedCourse.context.isNotEmpty
          ? cachedCourse.context
          : CourseCache.mergeContext(gate.context, relatedCourses);
      if (mounted) {
        setState(() {
          _videoStatusMessage = _t(
            'جاري إرسال الطلب لسيرفر الفيديو...',
            'Sending the request to the video server...',
          );
        });
      }
      // 2) video server: script -> speech per slide
      final doc = await VideoApi.generate(
        cleanTopic,
        isArabic: widget.isArabic,
        ticket: gate.ticket,
        context: courseContext,
        script: cachedCourse?.script,
        prior: CourseCache.priorSummary(relatedCourses),
        onStatus: (st) {
          if (!mounted) return;
          setState(() {
            _videoStatusMessage = st == 'queued'
                ? _t('الطلب بالانتظار في الدور...', 'Waiting in the queue...')
                : st == 'downloading'
                    ? _t('جاري تحميل الشرائح والصوت...', 'Downloading slides and audio...')
                    : _t('جاري توليد الشرح والصوت...', 'Writing the explanation and recording the voice...');
          });
        },
      );
      if (mounted) {
        setState(() {
          _videoStatusMessage = _t('جاري حفظ الفيديو على جهازك...', 'Saving the video on your device...');
        });
      }
      final jsonPath = await VideoApi.saveLocally(doc);
      await CourseCache.store(cleanTopic, context: courseContext, script: doc);
      await VideoApi.commit(deviceIdForVideo, gateJti);
      if (!mounted) return;
      final vidId = DateTime.now().millisecondsSinceEpoch.toString();
      final vidEntry = <String, String>{
        'id': vidId,
        'title': cleanTopic,
        'topic': cleanTopic,
        'path': jsonPath,
        'local_path': jsonPath,
        'artifact_type': 'slides_json',
        'downloaded_at': DateTime.now().toIso8601String(),
      };
      setState(() {
        _myGeneratedVideos.removeWhere(
          (item) => (item['topic'] ?? item['title'] ?? '').toString().toLowerCase() == cleanTopic.toLowerCase(),
        );
        _myGeneratedVideos.insert(0, vidEntry);
        _selectedMyVideoKey = vidId;
        _showMyVideosView = true;
        _showQuizView = false;
        _showVideosView = false;
        _isGeneratingVideo = false;
        _videoStatusMessage = _t(
          'تم توليد الفيديو وحفظه على جهازك. يمكنك إعادة تشغيله بدون إنترنت.',
          'Video generated and saved on your device. You can replay it offline.',
        );
      });
      try {
        await _saveMyGeneratedVideos();
      } catch (_) {}
      await _openMyVideoReplay(vidEntry);
    } catch (e) {
      if (gateJti != null) {
        await VideoApi.release(deviceIdForVideo, gateJti);
      }
      if (!mounted) return;
      if (e is VideoApiException && e.rejected) {
        setState(() {
          _isGeneratingVideo = false;
          _videoStatusMessage = null;
        });
        _showAlertBox(e.message, isError: true);
        return;
      }
      setState(() {
        _isGeneratingVideo = false;
        _videoStatusMessage = _t(
          'تعذر توليد الفيديو: ${_cleanErrorMessage(e)}',
          'Failed to generate video: ${_cleanErrorMessage(e)}',
        );
      });
    }
  }

  String _cleanErrorMessage(Object err) {
    String raw = err.toString().trim();
    raw = raw.replaceFirst(RegExp(r'^Exception:\s*'), '');

    final jsonMatch = RegExp(r'\{.*\}', dotAll: true).firstMatch(raw);
    if (jsonMatch != null) {
      String inner = jsonMatch.group(0)!;
      try {
        final decodedOuter = jsonDecode(inner);
        if (decodedOuter is Map && decodedOuter['detail'] != null) {
          var d = decodedOuter['detail'].toString().trim();
          if (d.startsWith('{') && d.endsWith('}')) {
            try {
              final decodedInner = jsonDecode(d);
              if (decodedInner is Map && decodedInner['detail'] != null) {
                d = decodedInner['detail'].toString().trim();
              }
            } catch (_) {}
          }
          raw = d.replaceAll('\\"', '"').trim();
        }
      } catch (_) {
        final detailMatch = RegExp(r'"detail"\s*:\s*"([^"]+)"').allMatches(inner);
        if (detailMatch.isNotEmpty) {
          raw = detailMatch.last.group(1)!.replaceAll('\\"', '"').trim();
        }
      }
    }

    raw = raw.replaceFirst(RegExp(r'^HTTP\s+\d+:\s*'), '').trim();
    final lower = raw.toLowerCase();

    if (lower.contains('invalid') || lower.contains('random') || lower.contains('عشوائي') || lower.contains('غير صحيح') || lower.contains('ناقص')) {
      return _t(
        'المدخل غير واضح أو ناقص؛ اكتب موضوعاً أو سؤالاً صحيحاً في الشبكات.',
        'Input is unclear or incomplete; please enter a valid networking topic or question.',
      );
    }
    if (lower.contains('timeout') || lower.contains('timed out')) {
      return _t(
        'استغرق الاتصال وقتاً أطول من المعتاد؛ حاول مرة أخرى.',
        'The request took longer than expected; please try again.',
      );
    }
    if (raw.isEmpty || lower.startsWith('http ') || lower.contains('socketexception') || lower.contains('clientexception')) {
      return _t(
        'تعذر إتمام الطلب حالياً؛ يرجى المحاولة مرة أخرى.',
        'Unable to complete the request right now; please try again.',
      );
    }
    return raw;
  }


  void _refreshActiveAlertLanguage() {
    if (!mounted || _activeToastEntry == null) return;
    _activeToastSetState?.call(() {});
    _activeToastEntry?.markNeedsBuild();
  }

  OverlayEntry? _activeToastEntry;
  Timer? _activeToastTimer;
  Timer? _activeToastExitTimer;
  String Function()? _activeToastMessageBuilder;
  bool _activeToastIsError = false;
  void Function(void Function())? _activeToastSetState;
void _playSoftAlertChime() {
    if (!Platform.isLinux) return;
    Future<void>(() async {
      for (final soundPath in const [
        '/usr/share/sounds/freedesktop/stereo/message.oga',
        '/usr/share/sounds/freedesktop/stereo/bell.oga',
        '/usr/share/sounds/freedesktop/stereo/dialog-warning.oga',
      ]) {
        if (File(soundPath).existsSync()) {
          try {
            final res = await Process.run('paplay', ['--volume=18000', soundPath]);
            if (res.exitCode == 0) return;
          } catch (_) {}
        }
      }
      try {
        final res = await Process.run('canberra-gtk-play', ['-i', 'message', '-V', '-6']);
        if (res.exitCode == 0) return;
      } catch (_) {}
      try {
        await Process.run('python3', [
          '-c',
          'import math, struct, subprocess, tempfile, wave; '
          'sr=22050; dur=0.16; freq=640.0; '
          'f=tempfile.NamedTemporaryFile(suffix=".wav", delete=False); '
          'w=wave.open(f.name, "wb"); w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr); '
          'frames=bytearray(); '
          '[frames.extend(struct.pack("<h", int(2000 * math.sin(2*math.pi*freq*(i/sr)) * min(1.0, min(i/(sr*0.02), (int(sr*dur)-i)/(sr*0.04)))))) for i in range(int(sr*dur))]; '
          'w.writeframes(frames); w.close(); '
          'subprocess.run(["aplay", "-q", f.name], check=False)'
        ]);
      } catch (_) {}
    });
  }

  void _showAlertBox(
    String message, {
    bool isError = false,
    String Function()? localizedMessageBuilder,
  }) {
    if (!mounted) return;
    _activeToastTimer?.cancel();
    _activeToastExitTimer?.cancel();
    _activeToastEntry?.remove();
    _activeToastEntry = null;
    _activeToastSetState = null;

    _playSoftAlertChime();

    final fallbackRaw = message.trim().isEmpty
        ? _t('المدخل غير واضح؛ يرجى كتابة موضوع صحيح في شبكات الحاسوب.', 'Input is unclear; please enter a valid Computer Networks topic.')
        : message;
    _activeToastMessageBuilder = localizedMessageBuilder ?? (() => fallbackRaw);
    _activeToastIsError = isError;

    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted) return;
      final overlay = Overlay.maybeOf(context, rootOverlay: true);
      if (overlay == null) return;

      final scheme = Theme.of(context).colorScheme;
      final pistachio = scheme.primary.toARGB32() != 0 ? scheme.primary : const Color(0xFF7CE8D3);
      const outerLightEdge = Color(0xFF2B4148);
      const innerLightEdge = Color(0xFF1F3339);
      const boxBg = Color(0xFF0F181B);

      bool visible = false;
      late OverlayEntry entry;
      entry = OverlayEntry(
        builder: (ctx) {
          return StatefulBuilder(
            builder: (ctx, setToastState) {
              _activeToastSetState = setToastState;
              final rawText = (_activeToastMessageBuilder?.call() ?? fallbackRaw).trim();
              final displayMsg = rawText.isEmpty ? fallbackRaw : _cleanErrorMessage(rawText);
              final size = MediaQuery.of(ctx).size;
              final horizPad = (size.width * 0.03).clamp(12.0, 28.0);
              final maxAvailW = (size.width - horizPad * 2).clamp(200.0, 400.0);
              final boxWidth = (size.width * 0.32).clamp(220.0, maxAvailW);
              final topPos = (size.height * 0.04).clamp(16.0, 48.0);
              final rightPos = (size.width * 0.025).clamp(12.0, 28.0);
              final maxBoxH = (size.height * 0.32).clamp(108.0, 200.0);

              return Positioned(
                top: topPos,
                right: rightPos,
                child: IgnorePointer(
                  child: AnimatedSlide(
                    offset: visible ? Offset.zero : const Offset(0.0, -0.22),
                    duration: const Duration(milliseconds: 340),
                    curve: Curves.easeOutCubic,
                    child: AnimatedOpacity(
                      opacity: visible ? 1.0 : 0.0,
                      duration: const Duration(milliseconds: 300),
                      curve: Curves.easeInOutCubic,
                      child: Material(
                        color: Colors.transparent,
                        elevation: 18,
                        child: Container(
                          width: boxWidth,
                          constraints: BoxConstraints(
                            minHeight: 100,
                            maxHeight: maxBoxH,
                          ),
                          padding: const EdgeInsets.all(2.5),
                          decoration: BoxDecoration(
                            color: outerLightEdge,
                            borderRadius: BorderRadius.circular(22),
                            border: Border.all(
                              color: outerLightEdge.withValues(alpha: 0.95),
                              width: 1.0,
                            ),
                          ),
                          child: Container(
                            padding: const EdgeInsets.all(2.0),
                            decoration: BoxDecoration(
                              borderRadius: BorderRadius.circular(20),
                              border: Border.all(
                                color: pistachio.withValues(alpha: _activeToastIsError ? 0.92 : 1.0),
                                width: 1.6,
                              ),
                            ),
                            child: Container(
                              padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
                              decoration: BoxDecoration(
                                color: boxBg,
                                borderRadius: BorderRadius.circular(18),
                                border: Border.all(color: innerLightEdge, width: 1.0),
                              ),
                              child: Column(
                                mainAxisSize: MainAxisSize.min,
                                crossAxisAlignment: CrossAxisAlignment.start,
                                mainAxisAlignment: MainAxisAlignment.center,
                                children: [
                                  Row(
                                    mainAxisSize: MainAxisSize.min,
                                    children: [
                                      Container(
                                        width: 9,
                                        height: 9,
                                        decoration: BoxDecoration(
                                          color: pistachio,
                                          shape: BoxShape.circle,
                                        ),
                                      ),
                                      const SizedBox(width: 8),
                                      Text(
                                        _t('تنبيه', 'Notice'),
                                        style: TextStyle(
                                          color: pistachio,
                                          fontSize: 13,
                                          fontWeight: FontWeight.w700,
                                        ),
                                      ),
                                    ],
                                  ),
                                  const SizedBox(height: 8),
                                  Flexible(
                                    child: Text(
                                      displayMsg,
                                      maxLines: 4,
                                      overflow: TextOverflow.ellipsis,
                                      style: const TextStyle(
                                        color: Colors.white,
                                        fontSize: 13.5,
                                        fontWeight: FontWeight.w500,
                                        height: 1.4,
                                      ),
                                    ),
                                  ),
                                ],
                              ),
                            ),
                          ),
                        ),
                      ),
                    ),
                  ),
                ),
              );
            },
          );
        },
      );

      _activeToastEntry = entry;
      overlay.insert(entry);
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (!mounted || _activeToastEntry != entry) return;
        _activeToastSetState?.call(() {
          visible = true;
        });
      });

      _activeToastTimer = Timer(const Duration(seconds: 5), () {
        if (!mounted || _activeToastEntry != entry) return;
        _activeToastSetState?.call(() {
          visible = false;
        });
        _activeToastExitTimer = Timer(const Duration(milliseconds: 340), () {
          try {
            entry.remove();
          } catch (_) {}
          if (_activeToastEntry == entry) {
            _activeToastEntry = null;
            _activeToastSetState = null;
          }
        });
      });
    });
  }

  bool _isClearlyInvalidVideoTopic(String input) {
    final raw = input.trim();
    if (raw.length < 3) return true;

    final cleaned = raw
        .replaceAll(RegExp(r'[^A-Za-z\u0600-\u06FF\s\?]'), ' ')
        .replaceAll(RegExp(r'\s+'), ' ')
        .trim();
    if (cleaned.isEmpty) return true;

    final noPunct = cleaned.replaceAll('?', '').trim();
    final compact = noPunct.replaceAll(RegExp(r'\s+'), '');
    if (compact.length < 3) return true;

    // تكرار أحرف عشوائية مثل ههههه أو asdf أو 1111
    if (RegExp(r'(.)\1{3,}').hasMatch(raw.replaceAll(RegExp(r'\s+'), ''))) {
      return true;
    }

    // أسئلة أو عبارات مبهمة/ناقصة بدون موضوع حقيقي
    const vaguePhrases = {
      'ما هو', 'ما هي', 'شو هو', 'شو هي', 'ايش هو', 'ايش هي',
      'الفرق', 'الفرق بين', 'اشرح', 'اشرح لي', 'شرح', 'فيديو', 'موضوع',
      'سؤال', 'كيف يشتغل', 'كيف يعمل', 'ليش', 'لماذا',
      'what is', 'what are', 'difference', 'difference between',
      'explain', 'explain to me', 'video', 'topic', 'question', 'how it works', 'why'
    };
    final lowerNorm = noPunct.toLowerCase();
    if (vaguePhrases.contains(lowerNorm)) return true;

    final words = noPunct.split(RegExp(r'\s+')).where((w) => w.isNotEmpty).toList();
    if (words.isEmpty) return true;

    const stopOnly = {
      'ما', 'هو', 'هي', 'شو', 'ايش', 'الفرق', 'بين', 'او', 'أو', 'و', 'في', 'على', 'من', 'الى', 'إلى',
      'what', 'is', 'are', 'the', 'difference', 'between', 'or', 'and', 'in', 'on', 'of', 'to', 'for', 'a', 'an'
    };
    final meaningfulWords = words.where((w) => !stopOnly.contains(w.toLowerCase())).toList();
    if (meaningfulWords.isEmpty) return true;

    int weirdEnCount = 0;
    int validEnCount = 0;
    int validArCount = 0;
    for (final w in meaningfulWords) {
      if (RegExp(r'^[A-Za-z]+$').hasMatch(w)) {
        final hasVowel = RegExp(r'[aeiouyAEIOUY]').hasMatch(w);
        final hasWeirdCluster = RegExp(r'[qxzjkv]{2,}|[^aeiouyAEIOUY]{5,}').hasMatch(w.toLowerCase());
        if ((w.length >= 4 && !hasVowel) || hasWeirdCluster) {
          weirdEnCount++;
        } else {
          validEnCount++;
        }
      } else if (RegExp(r'^[\u0600-\u06FF]+$').hasMatch(w)) {
        if (w.length >= 2) {
          validArCount++;
        } else {
          weirdEnCount++;
        }
      }
    }

    if (validEnCount == 0 && validArCount == 0 && weirdEnCount > 0) return true;
    if (meaningfulWords.length == 1 && meaningfulWords.first.length >= 6 && validEnCount == 0 && validArCount == 0) {
      return true;
    }

    return false;
  }



  Future<void> _playGeneratedVideo(Map<String, String> item) async {
    final _lp0 = (item['local_path'] ?? '').trim().toLowerCase();
    if ((item['artifact_type'] ?? '') == 'slides_json' || _lp0.endsWith('.json')) {
      await _openMyVideoReplay(item);
      return;
    }
    final localPath = (item['local_path'] ?? '').trim();
    final remoteUrl = (item['url'] ?? '').trim();
    String target = remoteUrl;
    if (localPath.isNotEmpty && await File(localPath).exists() && await File(localPath).length() > 200000) {
      target = localPath;
    } else if (remoteUrl.isNotEmpty) {
      try {
        final dlResp = await http.get(Uri.parse(remoteUrl));
        if (dlResp.statusCode == 200 && dlResp.bodyBytes.isNotEmpty) {
          final localDir = await appVideosDir();
          final safeId = ((item['id'] ?? item['topic'] ?? 'video').toString())
              .replaceAll(RegExp(r'[^a-zA-Z0-9_-]'), '_');
          final f = File('${localDir.path}${Platform.pathSeparator}$safeId.mp4');
          final _b = dlResp.bodyBytes;
          final _isJson = _b.isNotEmpty && (_b[0] == 123 || _b[0] == 91);
          if (_isJson) {
            setState(() {
              _videoStatusMessage = _t(
                'هذا الفيديو بصيغة شرائح صوتية (JSON) وليس ملف MP4 جاهز.',
                'This generated item is slide JSON, not a playable MP4.',
              );
            });
            return;
          }
          await f.writeAsBytes(_b, flush: true);
          if (await f.exists() && await f.length() > 0) {
            target = f.path;
            item['local_path'] = f.path;
            await _saveMyGeneratedVideos();
          }
        }
      } catch (_) {}
    }
    if (target.isEmpty) return;
    final topic = (item['topic'] ?? 'Generated Video').trim();
    final lowerTarget = target.toLowerCase();
    final artifactType = (item['artifact_type'] ?? '').toString().toLowerCase();
    final isJsonArtifact = artifactType == 'slides_json' ||
        lowerTarget.endsWith('.json') ||
        lowerTarget.contains('.json?');
    if (isJsonArtifact) {
      setState(() {
        _myVideoUrl = target;
        _videoStatusMessage = _t(
          'تم توليد شرائح العرض ($topic) — افتحها كعارض شرائح بدل مشغل الفيديو',
          'Slides JSON ready ($topic) — open in slides viewer instead of video player',
        );
      });
      return;
    }
    final player = Player(configuration: PlayerConfiguration(vo: Platform.isLinux ? 'x11' : null));
    final ctrl = VideoController(player);
    final prevMy = _myPlayer;
    setState(() {
      _myPlayer = null;
      _myVideoController = null;
      _myVideoUrl = target;
      _videoStatusMessage = _t('جاري تشغيل: $topic', 'Playing: $topic');
    });
    if (prevMy != null) {
      unawaited(() async {
        try { await prevMy.pause(); } catch (_) {}
        try { await prevMy.dispose(); } catch (_) {}
      }());
    }
    if (!mounted) {
      try {
        await player.dispose();
      } catch (_) {}
      return;
    }
    setState(() {
      _myPlayer = player;
      _myVideoController = ctrl;
    });
    await player.open(Media(target), play: true);
  }

  Future<void> _deleteMyGeneratedVideo(String id) async {
    Map<String, String>? target;
    for (final v in _myGeneratedVideos) {
      if ((v['id'] ?? v['topic']) == id) {
        target = v;
        break;
      }
    }
    if (target != null) {
      final lp = (target['local_path'] ?? '').trim();
      if (lp.isNotEmpty) {
        try {
          final f = File(lp);
          if (await f.exists()) await f.delete();
        } catch (_) {}
      }
    }
    final deletingSelected = _selectedMyVideoKey == id;
    if (deletingSelected) {
      _selectedMyVideoKey = null;
      _myVideoUrl = null;
    }
    if (deletingSelected) {
      try {
        await _mkPlayer?.stop();
      } catch (_) {}
    }
    setState(() {
      _myGeneratedVideos.removeWhere((v) => (v['id'] ?? v['topic']) == id);
      if (deletingSelected) {
        _selectedMyVideoKey = null;
        _myVideoFullscreen = false;
        _mkVideoController = null;
      }
    });
    await _saveMyGeneratedVideos();
  }
  Future<String> _translateSubtitleText(String text) async {
    final clean = text.trim();
    if (clean.isEmpty) return '';
    if (!_translateToArabic) return clean;
    if (RegExp(r'[\u0600-\u06FF]').hasMatch(clean)) return clean;
    try {
      final resp = await http
          .post(
            Uri.parse('${widget.backendUrl}/chat'),
            headers: {'Content-Type': 'application/json'},
            body: jsonEncode({
              'message': 'Translate this subtitle accurately and concisely into natural Arabic only (no extra commentary):\n$clean',
              'history': [],
            }),
          )
          .timeout(const Duration(seconds: 6));
      if (resp.statusCode == 200) {
        final data = jsonDecode(resp.body);
        final out = (data is Map ? (data['reply'] ?? data['response'] ?? data['answer'] ?? '') : '').toString().trim();
        if (out.isNotEmpty) return out;
      }
    } catch (_) {}
    return clean;
  }

  String _todayKey() {
    final now = DateTime.now();
    final m = now.month.toString().padLeft(2, '0');
    final d = now.day.toString().padLeft(2, '0');
    return '${now.year}-$m-$d';
  }

  String _timeUntilMidnightLabel() {
    final now = DateTime.now();
    final nextMidnight = DateTime(now.year, now.month, now.day).add(const Duration(days: 1));
    final diff = nextMidnight.difference(now);
    final h = diff.inHours;
    final m = diff.inMinutes.remainder(60);
    return _t('${h}س ${m}د', '${h}h ${m}m');
  }

  Future<void> _loadMyVideoQuota() async {
    final prefs = await SharedPreferences.getInstance();
    final today = _todayKey();
    final raw = prefs.getString(_myVideoQuotaKey);
    int used = 0;
    if (raw != null && raw.isNotEmpty) {
      try {
        final decoded = jsonDecode(raw);
        if (decoded is Map && decoded['day'] == today) {
          used = (decoded['used'] as num?)?.toInt() ?? 0;
        }
      } catch (_) {}
    }
    if (!mounted) return;
    setState(() {
      _myVideoQuotaDay = today;
      _myVideoUsedToday = used.clamp(0, _dailyMyVideoLimit);
    });
  }

  Future<bool> _consumeMyVideoQuota() async {
    await _loadMyVideoQuota();
    if (_myVideoUsedToday >= _dailyMyVideoLimit) return false;
    final prefs = await SharedPreferences.getInstance();
    final today = _todayKey();
    final nextUsed = (_myVideoUsedToday + 1).clamp(0, _dailyMyVideoLimit);
    await prefs.setString(_myVideoQuotaKey, jsonEncode({'day': today, 'used': nextUsed}));
    if (mounted) {
      setState(() {
        _myVideoQuotaDay = today;
        _myVideoUsedToday = nextUsed;
      });
    }
    return true;
  }

  Future<void> _openMyVideoReplay(Map<String, String> vid) async {
    final id = (vid['id'] ?? vid['topic'] ?? '').toString();
    final topic = (vid['topic'] ?? 'Generated Video').toString();
    final rawUrl = (vid['url'] ?? vid['download_url'] ?? '').toString().trim();
    final localPath = (vid['local_path'] ?? '').toString().trim();

    Map<String, dynamic>? slidesDoc;
    try {
      if (localPath.isNotEmpty && File(localPath).existsSync() && localPath.toLowerCase().endsWith('.json')) {
        final parsed = jsonDecode(await File(localPath).readAsString());
        if (parsed is Map<String, dynamic>) slidesDoc = parsed;
      }
    } catch (_) {}

    if (slidesDoc == null && rawUrl.isNotEmpty) {
      final resolvedUrl = rawUrl.startsWith('http')
          ? rawUrl
          : '${kVideoWorkerUrl}${rawUrl.startsWith('/') ? '' : '/'}$rawUrl';
      try {
        final resp = await http.get(Uri.parse(resolvedUrl)).timeout(const Duration(seconds: 20));
        if (resp.statusCode == 200) {
          final parsed = jsonDecode(resp.body);
          if (parsed is Map<String, dynamic>) {
            slidesDoc = parsed;
            if (localPath.isNotEmpty) {
              try {
                await File(localPath).parent.create(recursive: true);
                await File(localPath).writeAsString(resp.body);
              } catch (_) {}
            }
          }
        }
      } catch (_) {}
    }

    if (!mounted) return;
    setState(() {
      _selectedMyVideoKey = id;
      _playingMyVideoId = id;
      _mySlideIndex = 0;
      _activeMyVideoSlidesDoc = slidesDoc ?? {
        'title': topic,
        'slides': [
          {
            'title': topic,
            'script': vid['script'] ?? _t(
              'عرض تقديمي مبسّط يشرح الفكرة العامة لموضوع $topic مع نقاط رئيسية.',
              'Concise overview slides explaining $topic with key takeaways.',
            ),
          }
        ],
      };
    });
  }

  Widget _buildMyVideosQuotaBanner() {
    final remaining = (_dailyMyVideoLimit - _myVideoUsedToday).clamp(0, _dailyMyVideoLimit);
    final exhausted = remaining == 0;
    return Container(
      width: double.infinity,
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: Colors.teal.withValues(alpha: 0.35)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            _t('مرحباً بك في My Videos', 'Welcome to My Videos'),
            style: const TextStyle(fontSize: 16, fontWeight: FontWeight.bold),
          ),
          const SizedBox(height: 4),
          Text(
            _t(
              'يجهّز شرائح واضحة + سكربت من Gemini + شرحاً صوتياً للفكرة العامة، بمشغل مستقل تماماً عن قسم Videos.',
              'Generates clean slides + Gemini script + voice overview in a player fully isolated from Videos.',
            ),
          ),
          const SizedBox(height: 10),
          Row(
            children: [
              Text(
                _t(
                  'الحصة اليومية: $_myVideoUsedToday / $_dailyMyVideoLimit',
                  'Daily quota: $_myVideoUsedToday / $_dailyMyVideoLimit',
                ),
                style: const TextStyle(fontWeight: FontWeight.w600),
              ),
              const SizedBox(width: 12),
              Expanded(
                child: Text(
                  exhausted
                      ? _t(
                          'انتهت حصتك اليومية — إعادة التعيين بعد ${_timeUntilMidnightLabel()}',
                          'Daily limit reached — resets in ${_timeUntilMidnightLabel()}',
                        )
                      : _t(
                          'متبقي $remaining فيديوهات اليوم',
                          '$remaining videos remaining today',
                        ),
                  textAlign: TextAlign.end,
                ),
              ),
            ],
          ),
        ],
      ),
    );
  }

  Widget _buildMyVideoIndependentViewer() {
    final doc = _activeMyVideoSlidesDoc;
    if (doc == null) return const SizedBox.shrink();
    return SlidesPlayer(
      key: ValueKey('${_playingMyVideoId ?? ''}_${doc['key'] ?? doc['title'] ?? ''}'),
      doc: doc,
      isArabic: widget.isArabic,
      onClose: () => setState(() {
        _activeMyVideoSlidesDoc = null;
        _playingMyVideoId = null;
      }),
    );
  }

  Widget _buildMyVideosPageBody() {
    if (_myVideoQuotaDay != _todayKey()) { _loadMyVideoQuota(); }
    VideoQuota.ensure().then((did) {
      if (did && mounted) setState(() {});
    });
    final isDark = widget.isDark;
    final hasPlayer = _mkVideoController != null && _selectedMyVideoKey != null;

    if (hasPlayer && _myVideoFullscreen) {
      return Container(
        color: Colors.black,
        padding: const EdgeInsets.all(12),
        child: Stack(
          children: [
            Positioned.fill(
              child: Column(
                children: [
                  Expanded(
                    child: Container(
                      color: Colors.black,
                      child: Video(controller: _mkVideoController!, fit: BoxFit.contain),
                    ),
                  ),
                  if (_showArabicSubtitle)
                    Container(
                      width: double.infinity,
                      color: Colors.black87,
                      padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 8),
                      child: Directionality(
                        textDirection: TextDirection.rtl,
                        child: Text(
                          _currentArabicSubtitle.trim().isNotEmpty ? _currentArabicSubtitle : _t('جاري عرض الترجمة العربية المتزامنة مع الشرح...', 'Live Arabic subtitle synced with narration...'),
                          style: const TextStyle(color: Colors.amberAccent, fontSize: 13.5, height: 1.4),
                          textAlign: TextAlign.right,
                        ),
                      ),
                    ),
                ],
              ),
            ),
            Positioned(
              top: 8,
              right: 8,
              child: IconButton.filledTonal(
                tooltip: _t('تصغير الشاشة', 'Exit Fullscreen'),
                onPressed: () => setState(() => _myVideoFullscreen = false),
                icon: const Icon(Icons.fullscreen_exit),
              ),
            ),
          ],
        ),
      );
    }

    return Padding(
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Text(
                _t('فيديوهاتي', 'My Videos'),
                style: const TextStyle(fontSize: 20, fontWeight: FontWeight.bold),
              ),
              const SizedBox(width: 12),
              const Spacer(),
            ],
          ),
          const SizedBox(height: 12),
          if (_videoStatusMessage != null && _videoStatusMessage!.trim().isNotEmpty) ...[
            Container(
              width: double.infinity,
              padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
              decoration: BoxDecoration(
                color: isDark ? Colors.white10 : Colors.black.withValues(alpha: 0.05),
                borderRadius: BorderRadius.circular(10),
              ),
              child: Text(_videoStatusMessage!, style: const TextStyle(fontSize: 12.5)),
            ),
            const SizedBox(height: 12),
          ],
          Expanded(
            child: _myGeneratedVideos.isEmpty
                ? Center(
                    child: Text(
                      _t(
  'فيديوهاتي هو المكان اللي بتنحفظ فيه الفيديوهات اللي نزّلتها من الشات. لسا ما في شي هون. لما تنزّل فيديو من بطاقة بالشات بيظهر هون ويقدر يشغّله.',
  'My Videos keeps the videos you saved from the chat. Nothing here yet. When you save a video from a chat card, it appears here.',
),
                    ),
                  )
                : Wrap(
                    spacing: 12,
                    runSpacing: 12,
                    children: _myGeneratedVideos.map((vid) {
                      final key = (vid['id'] ?? vid['topic'] ?? '').toString();
                      final topic = (vid['topic'] ?? '').toString();
                      final createdRaw = (vid['created_at'] ?? '').toString();
                      final dateShort = createdRaw.length >= 10 ? createdRaw.substring(0, 10) : createdRaw;
                      final selected = _selectedMyVideoKey == key;

                      return Container(
                        width: 230,
                        padding: const EdgeInsets.all(12),
                        decoration: BoxDecoration(
                          color: isDark ? const Color(0xFF15221E) : Colors.white,
                          borderRadius: BorderRadius.circular(12),
                          border: Border.all(
                            color: selected
                                ? const Color(0xFF39C68A)
                                : (isDark ? Colors.white24 : Colors.black12),
                            width: selected ? 1.6 : 1.0,
                          ),
                        ),
                        child: Column(
                          mainAxisSize: MainAxisSize.min,
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Text(
                              topic,
                              maxLines: 1,
                              overflow: TextOverflow.ellipsis,
                              style: const TextStyle(fontSize: 15, fontWeight: FontWeight.bold),
                            ),
                            if (dateShort.isNotEmpty) ...[
                              const SizedBox(height: 4),
                              Text(
                                dateShort,
                                style: TextStyle(
                                  fontSize: 12,
                                  color: isDark ? Colors.white70 : Colors.black54,
                                ),
                              ),
                            ],
                            const SizedBox(height: 10),
                            Row(
                              children: [
                                Expanded(
                                  child: TextButton.icon(
                                    onPressed: () => _playGeneratedVideo(vid),
                                    icon: const Icon(Icons.play_arrow, size: 18),
                                    label: Text(_t('تشغيل', 'Play')),
                                  ),
                                ),
                                IconButton(
                                  tooltip: _t('حذف', 'Delete'),
                                  onPressed: () => _deleteMyGeneratedVideo(key),
                                  icon: Icon(Icons.delete_outline, size: 18, color: Colors.redAccent.shade200),
                                ),
                              ],
                            ),
                          ],
                        ),
                      );
                    }).toList(),
                  ),
          ),
          if (VideoQuota.label(widget.isArabic).isNotEmpty)
            Padding(
              padding: const EdgeInsets.only(top: 8),
              child: Text(
                VideoQuota.label(widget.isArabic),
                style: const TextStyle(fontSize: 12, color: Colors.grey),
              ),
            ),
          if (_activeMyVideoSlidesDoc != null) _buildMyVideoIndependentViewer(),
          if (hasPlayer) ...[
            const SizedBox(height: 12),
            Container(
              width: 560,
              height: 315,
              decoration: BoxDecoration(
                color: Colors.black,
                borderRadius: BorderRadius.circular(12),
              ),
              clipBehavior: Clip.antiAlias,
              child: Stack(
                children: [
                  Positioned.fill(
                    child: Video(controller: _mkVideoController!, fit: BoxFit.contain),
                  ),
                  Positioned(
                    top: 8,
                    right: 8,
                    child: Row(
                      mainAxisSize: MainAxisSize.min,
                      children: [
                        const SizedBox(width: 6),
                        IconButton.filledTonal(
                          tooltip: _t('ملء الشاشة', 'Fullscreen'),
                          onPressed: () => setState(() => _myVideoFullscreen = true),
                          icon: const Icon(Icons.fullscreen),
                        ),
                      ],
                    ),
                  ),
                  if (_showArabicSubtitle)
                    Positioned(
                      left: 12,
                      right: 12,
                      bottom: 8,
                      child: Container(
                        padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
                        decoration: BoxDecoration(
                          color: Colors.black87,
                          borderRadius: BorderRadius.circular(8),
                        ),
                        child: Directionality(
                          textDirection: TextDirection.rtl,
                          child: Text(
                            _currentArabicSubtitle.trim().isNotEmpty ? _currentArabicSubtitle : _t('جاري عرض الترجمة العربية المتزامنة مع الشرح...', 'Live Arabic subtitle synced with narration...'),
                            style: const TextStyle(color: Colors.amberAccent, fontSize: 12.5),
                            textAlign: TextAlign.right,
                          ),
                        ),
                      ),
                    ),
                ],
              ),
            ),
          ],
        ],
      ),
    );
  }

  Widget _buildVideosPageBody() {
    final isDark = widget.isDark;
    final videos = _allCourseVideos;
    final activeKey = (_selectedVideoKey != null &&
            videos.asMap().entries.any((e) => _videoEntryId(e.value, e.key) == _selectedVideoKey))
        ? _selectedVideoKey!
        : (videos.isNotEmpty ? _videoEntryId(videos.first, 0) : '');

    Map<String, String>? selectedItem;
    for (int i = 0; i < videos.length; i++) {
      if (_videoEntryId(videos[i], i) == activeKey) {
        selectedItem = videos[i];
        break;
      }
    }
    if (selectedItem == null && videos.isNotEmpty) {
      selectedItem = videos.first;
    }

    final selectedTitle = selectedItem != null
        ? (selectedItem['title'] ?? 'Network Video 1').trim()
        : 'Network Video 1';
    final selectedPct = (_videoWatchPercent[selectedTitle] ?? 0.0).clamp(0.0, 100.0);
    final isSeen = _videoWatchedIds.contains(selectedTitle) || selectedPct >= 1.0;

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
                  Text(
                    '${videos.length} ${_t('فيديو', 'videos')}',
                    style: TextStyle(
                      fontSize: 13,
                      color: isDark ? Colors.white70 : Colors.black54,
                    ),
                  ),
                ],
              ),
              const SizedBox(height: 22),
              if (videos.isEmpty)
                Center(
                  child: Text(
                    _videoStatusMessage ??
                        _t(
                          'لا توجد فيديوهات في assets/network_videos.txt',
                          'No videos in assets/network_videos.txt',
                        ),
                  ),
                )
              else
                Container(
                  padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 6),
                  decoration: BoxDecoration(
                    color: isDark ? const Color(0xFF1A1F29) : Colors.white,
                    borderRadius: BorderRadius.circular(12),
                    border: Border.all(
                      color: isDark ? Colors.white12 : Colors.black12,
                    ),
                  ),
                  child: Row(
                    children: [
                      Expanded(
                        child: DropdownButtonHideUnderline(
                          child: DropdownButton<String>(
                            value: activeKey.isEmpty ? null : activeKey,
                            isExpanded: true,
                            menuMaxHeight: 320,
                            dropdownColor: isDark ? const Color(0xFF1E2430) : Colors.white,
                            borderRadius: BorderRadius.circular(12),
                            icon: const Icon(Icons.keyboard_arrow_down_rounded),
                            items: [
                              for (int i = 0; i < videos.length; i++)
                                DropdownMenuItem<String>(
                                  value: _videoEntryId(videos[i], i),
                                  child: Text(
                                    (videos[i]['title'] ?? 'Network Video ${i + 1}').trim(),
                                    overflow: TextOverflow.ellipsis,
                                    style: const TextStyle(
                                      fontSize: 15,
                                      fontWeight: FontWeight.w500,
                                    ),
                                  ),
                                ),
                            ],
                            onChanged: (val) {
                              if (val == null || val == activeKey) return;
                              _stopCurrentVideoPlayback();
                              setState(() {
                                _selectedVideoKey = val;
                                _videoStatusMessage = null;
                              });
                            },
                          ),
                        ),
                      ),
                      const SizedBox(width: 12),
                      Text(
                        '${selectedPct.toStringAsFixed(0)}%',
                        style: TextStyle(
                          fontSize: 14,
                          fontWeight: FontWeight.w700,
                          color: isDark ? Colors.tealAccent.shade100 : Colors.teal.shade800,
                        ),
                      ),
                      const SizedBox(width: 12),
                      Icon(
                        isSeen ? Icons.visibility : Icons.visibility_outlined,
                        size: 23,
                        color: isSeen
                            ? const Color(0xFF2563EB)
                            : (isDark ? Colors.grey.shade500 : Colors.grey.shade500),
                      ),
                    ],
                  ),
                ),
              const SizedBox(height: 18),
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
              if (false && _videoStatusMessage != null) ...[
                const SizedBox(height: 10),
                Text(
                  _videoStatusMessage!,
                  textAlign: TextAlign.center,
                  style: TextStyle(
                    fontSize: 12.5,
                    color: isDark ? Colors.white70 : Colors.black87,
                  ),
                ),
              ],
              if (_mkVideoController != null) ...[
                const SizedBox(height: 16),
                SizedBox(
                  height: 340,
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
                          if (chLabel.isNotEmpty)
                            Row(
                              mainAxisAlignment: MainAxisAlignment.spaceBetween,
                              children: [
                                Container(
                                  padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
                                  decoration: BoxDecoration(
                                    color: isDark ? const Color(0xFF1A2A36) : const Color(0xFFE6F0FA),
                                    borderRadius: BorderRadius.circular(8),
                                  ),
                                  child: Text(
                                    widget.isArabic ? 'سؤال ${idx + 1}' : 'Question ${idx + 1}',
                                    textDirection: TextDirection.ltr,
                                    style: const TextStyle(fontSize: 12, fontWeight: FontWeight.w700),
                                  ),
                                ),
                                Container(
                                  padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
                                  decoration: BoxDecoration(
                                    color: isDark ? const Color(0xFF1F2D38) : const Color(0xFFEAF2F8),
                                    borderRadius: BorderRadius.circular(8),
                                  ),
                                  child: Text(
                                    () {
                                      final m = RegExp(r'\d+').firstMatch(chLabel);
                                      final n = m?.group(0);
                                      if (n != null) {
                                        return widget.isArabic ? 'الشابتر $n' : 'Chapter $n';
                                      }
                                      return chLabel;
                                    }(),
                                    textDirection: TextDirection.ltr,
                                    style: const TextStyle(fontSize: 12, fontWeight: FontWeight.w600),
                                  ),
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
                  title:Text(
                    s.title,
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    textDirection: titleDir,
                  ),
                  onTap: () {
                    setState(() {
                      _activeSessionId = s.id;
                      _showMyVideosView = false;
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
                    if (scaffoldState != null && scaffoldState.hasDrawer && scaffoldState.isDrawerOpen) {
                      Navigator.of(context).pop();
                    }
                    setState(() {
                      _showMyVideosView = true;
                      _showVideosView = false;
                      _showQuizView = false;
                    });
                    _loadMyGeneratedVideos();
                  },
                  icon: const Icon(Icons.video_library_outlined, size: 17),
                  label: Text(
                    _t('فيديوهاتي', 'My Videos'),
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
                      _showVideosView = true;
                      _showMyVideosView = false;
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
                      if (_showQuizView) {
                        _showMyVideosView = false;
                        _showVideosView = false;
                      }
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
    final flow = seq == null ? _tryParseFlow(code) : null;
    final flowNodes = (seq == null && flow == null) ? _extractFlowNodes(code) : <String>[];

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
          if (seq != null)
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
          else if (flow != null)
            Container(
              height: (36.0 + flow.nodes.length * 76.0).clamp(140.0, 440.0),
              width: double.infinity,
              decoration: BoxDecoration(
                color: isDark ? const Color(0xFF0C1318) : const Color(0xFFFAFCFC),
                borderRadius: BorderRadius.circular(8),
                border: Border.all(color: isDark ? Colors.white10 : Colors.black12),
              ),
              child: CustomPaint(
                size: Size.infinite,
                painter: _NetworkFlowPainter(flow: flow, isDark: isDark),
              ),
            )
          else if (flowNodes.isNotEmpty)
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
    if (msg.videos.isEmpty) return _buildTextBubble(msg);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      mainAxisSize: MainAxisSize.min,
      children: [
        _buildTextBubble(msg),
        Align(
          alignment: AlignmentDirectional.centerStart,
          child: ConstrainedBox(
            constraints: const BoxConstraints(maxWidth: 680),
            child: ChatVideoCard(key: ValueKey('videos_${msg.id}'), video: msg.videos, isArabic: widget.isArabic),
          ),
        ),
      ],
    );
  }

  Widget _buildTextBubble(ChatMessage msg) {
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
                :_showMyVideosView
     ? MyVideosScreen(key: const PageStorageKey('my_videos_screen'), isArabic: widget.isArabic)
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
                                      _t('مرحبًا بك، بماذا تريد أن نبدأ اليوم؟', 'Welcome! What would you like to start with today?'),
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
                                const SizedBox(width: 6),
                                IconButton.outlined(
                                  tooltip: _t('اختيار صورة', 'Select Picture'),
                                  onPressed: _isSending ? null : _pickImage,
                                  icon: const Icon(Icons.image_outlined),
                                ),
                                const SizedBox(width: 6),
                                IconButton.outlined(
                                  tooltip: _isRecordingVoice ? _t('إيقاف التسجيل', 'Stop Recording') : _t('تسجيل صوتي', 'Voice Input'),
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
      const retryDelays = [3, 6, 10, 15, 15, 20];
      bool allNotFound = false;

      for (int attempt = 0; attempt <= retryDelays.length; attempt++) {
        if (!mounted) return;
        bool sawNon404 = false;
        resp = null;
        allNotFound = false;

        for (final path in ['/quiz', '/generate-quiz', '/quiz/generate', '/generate_quiz']) {
          try {
            final candidate = await http
                .post(
                  Uri.parse('$kQuizBackendUrl$path'),
                  headers: {'Content-Type': 'application/json'},
                  body: payload,
                )
                .timeout(const Duration(seconds: 90));
            resp = candidate;
            if (candidate.statusCode != 404) {
              sawNon404 = true;
              break;
            }
          } catch (_) {
            resp = null;
          }
        }

        if (!mounted) return;

        if (resp != null && resp.statusCode == 200) {
          break;
        }

        final isBusyStatus = resp != null &&
            (resp.statusCode == 502 || resp.statusCode == 503 || resp.statusCode == 504 || resp.statusCode == 429);
        final isTransientError = resp == null || isBusyStatus;

        if (!sawNon404 && resp != null && resp.statusCode == 404) {
          allNotFound = true;
          break;
        }

        if (isTransientError && attempt < retryDelays.length) {
          final waitSec = retryDelays[attempt];
          setState(() {
            _quizError = _t(
              'السيرفر مشغول أو يتأخر حالياً، جاري الانتظار وإعادة المحاولة (${attempt + 1}/${retryDelays.length})...',
              'Server is busy or delayed; waiting to retry (${attempt + 1}/${retryDelays.length})...',
            );
          });
          await Future.delayed(Duration(seconds: waitSec));
          continue;
        }

        break;
      }

      if (!mounted) return;

      if (resp != null && resp.statusCode == 200) {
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
          _quizError = null;
          _isGeneratingQuiz = false;
          if (qs.isEmpty) {
            _quizError = _t(
              'لم يتم إرجاع أسئلة للكويز. تأكد من تشغيل الباك-إند.',
              'No quiz questions returned. Ensure backend is running.',
            );
          }
        });
      } else if (allNotFound || (resp != null && resp.statusCode == 404)) {
        setState(() {
          _quizError = _t(
            'نعتذر، توليد الكويز غير متاح حالياً.',
            'Sorry, quiz generation is currently unavailable.',
          );
          _isGeneratingQuiz = false;
        });
      } else {
        setState(() {
          _quizError = _t(
            'السيرفر ما زال مشغولاً ولم يرد بعد عدة محاولات. جرّب مرة ثانية بعد قليل.',
            'Server remained busy after multiple retries. Please try again shortly.',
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
    if (_isRecordingVoice) {
      final voiceCaptured = await _stopMicAndTranscribe();
      if (voiceCaptured.isNotEmpty) {
        final cur = _msgController.text.trim();
        _msgController.text = cur.isEmpty ? voiceCaptured : '$cur $voiceCaptured';
        _msgController.selection = TextSelection.fromPosition(
          TextPosition(offset: _msgController.text.length),
        );
      }
    }
    if (_isSending || _isTranscribing) return;
    if (_isRecordingVoice) {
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
void _warmUpServers() {
  for (final u in [kChatBackendUrl, kQuizBackendUrl]) {
    unawaited(http.get(Uri.parse('$u/health')).then((_) {}, onError: (_) {}));
  }
}
