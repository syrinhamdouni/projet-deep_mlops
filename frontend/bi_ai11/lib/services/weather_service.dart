import 'package:http/http.dart' as http;

import 'api_config.dart';

class WeatherService {
  static const Duration _timeout = Duration(seconds: 10);

  static Future<http.Response> fetchCurrentWeather({
    required double latitude,
    required double longitude,
    required String idToken,
    http.Client? client,
  }) async {
    final apiBase = Uri.parse(ApiConfig.backendApi);
    final basePath = apiBase.path.replaceFirst(RegExp(r'/$'), '');
    final endpoint = apiBase.replace(
      path: '$basePath/weather/current',
      queryParameters: {
        'lat': latitude.toString(),
        'lon': longitude.toString(),
      },
    );
    final requestClient = client ?? http.Client();

    try {
      return await requestClient.get(
        endpoint,
        headers: {'Authorization': 'Bearer $idToken'},
      ).timeout(_timeout);
    } finally {
      if (client == null) {
        requestClient.close();
      }
    }
  }
}
