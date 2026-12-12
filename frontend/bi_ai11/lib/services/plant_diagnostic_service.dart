import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:http/http.dart' as http;

import 'api_config.dart';

class PlantPrediction {
  const PlantPrediction({
    required this.label,
    required this.confidence,
  });

  final String label;
  final double confidence;

  String get displayLabel => label.replaceAll(RegExp(r'_+'), ' ');

  factory PlantPrediction.fromJson(Map<String, dynamic> json) {
    final label = json['label'];
    final confidence = json['confidence'];
    if (label is! String || confidence is! num) {
      throw const FormatException('Invalid prediction returned by the API.');
    }

    return PlantPrediction(
      label: label,
      confidence: confidence.toDouble(),
    );
  }
}

class PlantDiagnosticResult {
  const PlantDiagnosticResult({
    required this.disease,
    required this.confidence,
    required this.predictions,
    required this.latencyMs,
    required this.modelVersion,
    required this.gradcamBase64,
  });

  final String disease;
  final double confidence;
  final List<PlantPrediction> predictions;
  final double latencyMs;
  final String modelVersion;
  final String gradcamBase64;

  String get displayDisease => _formatClassName(disease);

  String get plantName {
    final className = disease.replaceAll(RegExp(r'_+'), ' ').trim();
    final firstWord = className.split(' ').first;
    return firstWord[0].toUpperCase() + firstWord.substring(1).toLowerCase();
  }

  bool get isHealthy => disease.toLowerCase().endsWith('healthy');

  static String _formatClassName(String className) {
    return className
        .replaceAll(RegExp(r'_+'), ' ')
        .trim()
        .split(' ')
        .map((word) => word.isEmpty
            ? word
            : '${word[0].toUpperCase()}${word.substring(1).toLowerCase()}')
        .join(' ');
  }

  factory PlantDiagnosticResult.fromJson(Map<String, dynamic> json) {
    final predictedClass = json['predicted_class'];
    final confidence = json['confidence'];
    final rawPredictions = json['top_predictions'];
    final latencyMs = json['latency_ms'];
    final modelVersion = json['model_version'];
    final gradcamBase64 = json['gradcam_base64'];

    if (predictedClass is! String ||
        confidence is! num ||
        rawPredictions is! List ||
        latencyMs is! num ||
        modelVersion is! String ||
        gradcamBase64 is! String ||
        gradcamBase64.isEmpty) {
      throw const FormatException('Invalid diagnostic response from the API.');
    }

    return PlantDiagnosticResult(
      disease: predictedClass,
      confidence: confidence.toDouble(),
      predictions: rawPredictions.map((prediction) {
        if (prediction is! Map<String, dynamic>) {
          throw const FormatException('Invalid prediction in API response.');
        }
        return PlantPrediction.fromJson(prediction);
      }).toList(growable: false),
      latencyMs: latencyMs.toDouble(),
      modelVersion: modelVersion,
      gradcamBase64: gradcamBase64,
    );
  }
}

class PlantDiagnosticException implements Exception {
  const PlantDiagnosticException(this.message);

  final String message;

  @override
  String toString() => message;
}

class PlantDiagnosticService {
  static final Uri _endpoint = Uri.parse('${ApiConfig.diseaseApi}/predict');
  static const Duration _timeout = Duration(seconds: 120);

  static Future<PlantDiagnosticResult> diagnosePlant({
    required String imagePath,
  }) async {
    final request = http.MultipartRequest('POST', _endpoint)
      ..files.add(await http.MultipartFile.fromPath('file', imagePath));

    try {
      final streamedResponse = await request.send().timeout(_timeout);
      final response =
          await http.Response.fromStream(streamedResponse).timeout(_timeout);

      if (response.statusCode != 200) {
        var message = 'The diagnosis service returned ${response.statusCode}.';
        try {
          final body = jsonDecode(response.body);
          if (body is Map<String, dynamic> && body['detail'] is String) {
            message = body['detail'] as String;
          }
        } on FormatException {
          // Keep the HTTP status message when the server does not return JSON.
        }
        throw PlantDiagnosticException(message);
      }

      final body = jsonDecode(response.body);
      if (body is! Map<String, dynamic>) {
        throw const FormatException(
            'Invalid diagnostic response from the API.');
      }
      return PlantDiagnosticResult.fromJson(body);
    } on TimeoutException {
      throw const PlantDiagnosticException(
        'The diagnosis request timed out. Check that the API and model are running.',
      );
    } on SocketException catch (error) {
      throw PlantDiagnosticException(
        'Could not connect to the diagnosis API: ${error.message}',
      );
    } on http.ClientException catch (error) {
      throw PlantDiagnosticException(
        'Could not connect to the diagnosis API: ${error.message}',
      );
    }
  }
}
