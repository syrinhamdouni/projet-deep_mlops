import 'dart:convert';

import 'package:bi_ai/services/api_config.dart';
import 'package:bi_ai/services/weather_service.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

void main() {
  test('sends coordinates and Firebase bearer token to FastAPI', () async {
    final payload = {
      'main': {'temp': 21.4, 'humidity': 61},
      'weather': [
        {'description': 'partly cloudy'}
      ],
      'wind': {'speed': 3.2},
      'name': 'Tunis',
    };
    final client = MockClient((request) async {
      expect(request.method, 'GET');
      expect(
        request.url.origin,
        Uri.parse(ApiConfig.backendApi).origin,
      );
      expect(request.url.path, '/weather/current');
      expect(request.url.queryParameters['lat'], '36.8');
      expect(request.url.queryParameters['lon'], '10.1');
      expect(request.url.queryParameters.containsKey('appid'), isFalse);
      expect(request.headers['authorization'], 'Bearer test-id-token');
      return http.Response(jsonEncode(payload), 200);
    });
    addTearDown(client.close);

    final response = await WeatherService.fetchCurrentWeather(
      latitude: 36.8,
      longitude: 10.1,
      idToken: 'test-id-token',
      client: client,
    );

    expect(response.statusCode, 200);
    expect(jsonDecode(response.body), payload);
  });

  test('returns non-success responses unchanged for existing UI handling',
      () async {
    final client = MockClient((_) async {
      return http.Response('{"detail":"unavailable"}', 502);
    });
    addTearDown(client.close);

    final response = await WeatherService.fetchCurrentWeather(
      latitude: 36.8,
      longitude: 10.1,
      idToken: 'test-id-token',
      client: client,
    );

    expect(response.statusCode, 502);
    expect(response.body, '{"detail":"unavailable"}');
  });
}
