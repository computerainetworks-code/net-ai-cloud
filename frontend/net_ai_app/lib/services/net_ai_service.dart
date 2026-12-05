import 'dart:convert';
import 'package:http/http.dart' as http;

class NetAiResponse {
  final String question;
  final String answer;
  final List<String> sources;
  final String? mathUsed;

  NetAiResponse({
    required this.question,
    required this.answer,
    required this.sources,
    this.mathUsed,
  });

  factory NetAiResponse.fromJson(Map<String, dynamic> json) {
    final rawSources = json['sources'];
    return NetAiResponse(
      question: (json['question'] ?? '').toString(),
      answer: (json['answer'] ?? '').toString(),
      sources: rawSources is List
          ? rawSources.map((e) => e.toString()).toList()
          : const [],
      mathUsed: json['math_used']?.toString(),
    );
  }
}

class NetAiService {
  // على لينكس/ديسكتوب مع الباك إند المحلي على 8001 نستخدم 127.0.0.1:8001
  // وعند الرفع على Render نستبدله برابط الخدمة السحابية
  final String baseUrl;
  final http.Client _client;

  NetAiService({
    this.baseUrl = 'http://127.0.0.1:8001',
    http.Client? client,
  }) : _client = client ?? http.Client();

  Future<bool> checkHealth() async {
    final uri = Uri.parse('$baseUrl/health');
    final res = await _client.get(uri).timeout(const Duration(seconds: 10));
    return res.statusCode >= 200 && res.statusCode < 300;
  }

  Future<NetAiResponse> askQuestion({
    required String question,
    int topK = 4,
  }) async {
    final uri = Uri.parse('$baseUrl/ask');
    final res = await _client
        .post(
          uri,
          headers: {'Content-Type': 'application/json'},
          body: jsonEncode({
            'question': question.trim(),
            'top_k': topK,
          }),
        )
        .timeout(const Duration(seconds: 60));

    if (res.statusCode < 200 || res.statusCode >= 300) {
      throw Exception('فشل الاتصال بالخادم (${res.statusCode}): ${res.body}');
    }

    final decoded =
        jsonDecode(utf8.decode(res.bodyBytes)) as Map<String, dynamic>;
    return NetAiResponse.fromJson(decoded);
  }
}
