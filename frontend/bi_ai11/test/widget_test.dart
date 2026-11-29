import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:bi_ai/onboarding_screen.dart';

void main() {
  testWidgets('Onboarding starts with a page view', (tester) async {
    await tester.pumpWidget(const MaterialApp(home: OnboardingScreen()));

    expect(find.byType(PageView), findsOneWidget);
    await tester.pumpWidget(const SizedBox.shrink());
  });
}
