// YouTube player for a single card. Own WebView instance per card (android/ios).
// Desktop (linux/windows): WebView is not supported there, so the link opens in the browser.
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:url_launcher/url_launcher.dart';
import 'package:webview_flutter/webview_flutter.dart';

String youtubeEmbedUrl(String url) {
  final u = Uri.tryParse(url.trim());
  if (u == null) return url;
  String? id;
  if (u.host.contains('youtu.be')) {
    id = u.pathSegments.isNotEmpty ? u.pathSegments.first : null;
  } else if (u.host.contains('youtube.com')) {
    id = u.queryParameters['v'];
    if (id == null && u.pathSegments.length >= 2 && (u.pathSegments.first == 'embed' || u.pathSegments.first == 'shorts')) {
      id = u.pathSegments[1];
    }
  }
  return id == null ? url : 'https://www.youtube.com/embed/$id';
}

bool get supportsInlineYoutube => Platform.isAndroid || Platform.isIOS;

class YoutubeBox extends StatefulWidget {
  final String url;
  const YoutubeBox({super.key, required this.url});

  @override
  State<YoutubeBox> createState() => _YoutubeBoxState();
}

class _YoutubeBoxState extends State<YoutubeBox> {
  WebViewController? _ctrl;

  @override
  void initState() {
    super.initState();
    if (supportsInlineYoutube) {
      _ctrl = WebViewController()
        ..setJavaScriptMode(JavaScriptMode.unrestricted)
        ..loadRequest(Uri.parse(youtubeEmbedUrl(widget.url)));
    } else {
      launchUrl(Uri.parse(widget.url), mode: LaunchMode.externalApplication);
    }
  }

  @override
  Widget build(BuildContext context) {
    if (_ctrl == null) {
      return Center(
        child: TextButton.icon(
          onPressed: () => launchUrl(Uri.parse(widget.url), mode: LaunchMode.externalApplication),
          icon: const Icon(Icons.open_in_new),
          label: const Text('YouTube'),
        ),
      );
    }
    return WebViewWidget(controller: _ctrl!);
  }
}
