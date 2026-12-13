import 'package:flutter_test/flutter_test.dart';
import 'package:net_ai_app/main.dart';

void main() {
  testWidgets('App root builds cleanly', (WidgetTester tester) async {
    await tester.pumpWidget(const NetAiApp());
    expect(find.byType(NetAiApp), findsOneWidget);
  });
}
