// Plays a generated "slides video": bilingual slides drawn natively + the narration audio of every slide.
// Fully separate from the Videos tab player (own audio Player, own state).
import 'dart:async';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:media_kit/media_kit.dart';

class SlidesPlayer extends StatefulWidget {
  final Map<String, dynamic> doc;
  final bool isArabic;
  final VoidCallback onClose;
  const SlidesPlayer({super.key, required this.doc, required this.isArabic, required this.onClose});

  @override
  State<SlidesPlayer> createState() => _SlidesPlayerState();
}

class _SlidesPlayerState extends State<SlidesPlayer> {
  static const Color _bg = Color(0xFF0F172A);
  static const Color _card = Color(0xFF1E293B);
  static const Color _accent = Color(0xFF38BDF8);

  Player? _player;
  StreamSubscription<bool>? _doneSub;
  Timer? _readTimer;
  int _index = 0;
  bool _playing = false;
  bool _captions = true;

  List<Map<String, dynamic>> get _slides {
    final raw = widget.doc['slides'];
    if (raw is! List) return <Map<String, dynamic>>[];
    return raw.whereType<Map>().map((m) => Map<String, dynamic>.from(m)).toList();
  }

  bool get _hasAudio => _slides.any((s) => (s['audio_path'] ?? '').toString().isNotEmpty);

  @override
  void initState() {
    super.initState();
    try {
      final p = Player();
      _player = p;
      _doneSub = p.stream.completed.listen((done) {
        if (done) _onSlideFinished();
      });
    } catch (_) {}
    _goTo(0);
  }

  @override
  void dispose() {
    _readTimer?.cancel();
    _doneSub?.cancel();
    final p = _player;
    _player = null;
    try {
      p?.dispose();
    } catch (_) {}
    super.dispose();
  }

  Future<void> _goTo(int i) async {
    final slides = _slides;
    if (slides.isEmpty || !mounted) return;
    final idx = i < 0 ? 0 : (i >= slides.length ? slides.length - 1 : i);
    _readTimer?.cancel();
    setState(() {
      _index = idx;
      _playing = true;
    });
    final path = (slides[idx]['audio_path'] ?? '').toString();
    if (path.isNotEmpty && File(path).existsSync() && _player != null) {
      try {
        await _player!.open(Media(path), play: true);
        return;
      } catch (_) {}
    }
    // no audio for this slide: keep it on screen for a reading time, then continue
    final words = (slides[idx]['narration'] ?? '').toString().trim().split(RegExp(r'\s+')).length;
    final secs = (words / 2.4).ceil();
    _readTimer = Timer(Duration(seconds: secs < 5 ? 5 : (secs > 40 ? 40 : secs)), _onSlideFinished);
  }

  void _onSlideFinished() {
    if (!mounted) return;
    if (_index < _slides.length - 1) {
      _goTo(_index + 1);
    } else {
      setState(() => _playing = false);
    }
  }

  Future<void> _togglePlay() async {
    if (_playing) {
      _readTimer?.cancel();
      try {
        await _player?.pause();
      } catch (_) {}
      if (mounted) setState(() => _playing = false);
    } else {
      await _goTo(_index);
    }
  }

  bool _hasArabic(String t) => RegExp(r'[\u0600-\u06FF]').hasMatch(t);

  Widget _bulletCard(dynamic b) {
    String en = '';
    String ar = '';
    if (b is Map) {
      en = (b['en'] ?? '').toString().trim();
      ar = (b['ar'] ?? '').toString().trim();
    } else {
      ar = b.toString().trim();
    }
    return Container(
      margin: const EdgeInsets.only(bottom: 8),
      padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
      decoration: BoxDecoration(color: _card, borderRadius: BorderRadius.circular(12)),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          if (en.isNotEmpty)
            Directionality(
              textDirection: TextDirection.ltr,
              child: Text(en, style: const TextStyle(color: _accent, fontSize: 16, fontWeight: FontWeight.bold)),
            ),
          if (ar.isNotEmpty)
            Directionality(
              textDirection: _hasArabic(ar) ? TextDirection.rtl : TextDirection.ltr,
              child: Text(ar, style: const TextStyle(color: Colors.white, fontSize: 15, height: 1.4)),
            ),
        ],
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final slides = _slides;
    if (slides.isEmpty) return const SizedBox.shrink();
    final s = slides[_index];
    final ar = widget.isArabic;
    final headAr = (s['heading_ar'] ?? s['title'] ?? '').toString().trim();
    final headEn = (s['heading_en'] ?? '').toString().trim();
    final mainHead = ar ? (headAr.isNotEmpty ? headAr : headEn) : (headEn.isNotEmpty ? headEn : headAr);
    final subHead = ar ? headEn : headAr;
    final bulletsRaw = s['bullets'] ?? s['points'];
    final bullets = bulletsRaw is List ? bulletsRaw : const [];
    final narration = (s['narration'] ?? s['script'] ?? '').toString().trim();
    final docTitle = (ar ? (widget.doc['title_ar'] ?? widget.doc['title']) : (widget.doc['title_en'] ?? widget.doc['title']) ?? '')
        .toString();

    return Container(
      width: double.infinity,
      margin: const EdgeInsets.only(top: 12),
      constraints: const BoxConstraints(maxWidth: 920),
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: _bg,
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: _accent.withValues(alpha: 0.5)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        mainAxisSize: MainAxisSize.min,
        children: [
          Row(
            children: [
              Expanded(
                child: Text(
                  docTitle,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: const TextStyle(color: Colors.white70, fontSize: 13, fontWeight: FontWeight.w600),
                ),
              ),
              IconButton(
                tooltip: ar ? 'الترجمة النصية' : 'Captions',
                onPressed: () => setState(() => _captions = !_captions),
                icon: Icon(_captions ? Icons.closed_caption : Icons.closed_caption_off, color: Colors.white70),
              ),
              IconButton(
                tooltip: ar ? 'إغلاق' : 'Close',
                onPressed: widget.onClose,
                icon: const Icon(Icons.close, color: Colors.white70),
              ),
            ],
          ),
          ClipRRect(
            borderRadius: BorderRadius.circular(4),
            child: LinearProgressIndicator(
              value: (_index + 1) / slides.length,
              minHeight: 4,
              backgroundColor: Colors.white12,
              color: _accent,
            ),
          ),
          const SizedBox(height: 14),
          Directionality(
            textDirection: ar ? TextDirection.rtl : TextDirection.ltr,
            child: Text(mainHead, style: const TextStyle(color: Colors.white, fontSize: 24, fontWeight: FontWeight.bold)),
          ),
          if (subHead.isNotEmpty && subHead != mainHead)
            Padding(
              padding: const EdgeInsets.only(top: 2),
              child: Directionality(
                textDirection: _hasArabic(subHead) ? TextDirection.rtl : TextDirection.ltr,
                child: Text(subHead, style: const TextStyle(color: _accent, fontSize: 14)),
              ),
            ),
          const SizedBox(height: 12),
          ...bullets.map(_bulletCard),
          if (_captions && narration.isNotEmpty)
            Container(
              margin: const EdgeInsets.only(top: 4),
              padding: const EdgeInsets.all(10),
              decoration: BoxDecoration(color: Colors.black38, borderRadius: BorderRadius.circular(10)),
              child: Directionality(
                textDirection: _hasArabic(narration) ? TextDirection.rtl : TextDirection.ltr,
                child: Text(narration, style: const TextStyle(color: Colors.white70, fontSize: 13, height: 1.45)),
              ),
            ),
          if (!_hasAudio)
            Padding(
              padding: const EdgeInsets.only(top: 6),
              child: Text(
                ar ? 'الصوت غير متوفر لهذا الفيديو؛ الشرائح تتقدم تلقائياً.' : 'No audio for this video; slides advance automatically.',
                style: const TextStyle(color: Colors.white38, fontSize: 11.5),
              ),
            ),
          const SizedBox(height: 8),
          Row(
            mainAxisAlignment: MainAxisAlignment.center,
            children: [
              IconButton(
                onPressed: _index > 0 ? () => _goTo(_index - 1) : null,
                icon: const Icon(Icons.skip_previous, color: Colors.white),
              ),
              IconButton(
                iconSize: 38,
                onPressed: _togglePlay,
                icon: Icon(_playing ? Icons.pause_circle_filled : Icons.play_circle_fill, color: _accent),
              ),
              IconButton(
                onPressed: _index < slides.length - 1 ? () => _goTo(_index + 1) : null,
                icon: const Icon(Icons.skip_next, color: Colors.white),
              ),
              IconButton(
                tooltip: ar ? 'إعادة من البداية' : 'Replay from start',
                onPressed: () => _goTo(0),
                icon: const Icon(Icons.replay, color: Colors.white70),
              ),
              Text('${_index + 1} / ${slides.length}', style: const TextStyle(color: Colors.white54, fontSize: 12)),
            ],
          ),
        ],
      ),
    );
  }
}
