import 'package:bi_ai/services/plant_diagnostic_service.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  group('PlantDiagnosticResult.fromJson', () {
    test('parses the FastAPI prediction response', () {
      final result = PlantDiagnosticResult.fromJson({
        'predicted_class': 'Tomato_Early_blight',
        'confidence': 0.82,
        'top_predictions': [
          {'label': 'Tomato_Early_blight', 'confidence': 0.82},
          {'label': 'Tomato_Late_blight', 'confidence': 0.12},
        ],
        'latency_ms': 14.5,
        'model_version': 'onnx-1',
        'gradcam_base64': 'cG5n',
      });

      expect(result.displayDisease, 'Tomato Early Blight');
      expect(result.plantName, 'Tomato');
      expect(result.confidence, 0.82);
      expect(result.predictions, hasLength(2));
      expect(result.predictions[1].confidence, 0.12);
      expect(result.modelVersion, 'onnx-1');
      expect(result.gradcamBase64, 'cG5n');
      expect(result.isHealthy, isFalse);
    });

    test('identifies healthy model classes', () {
      final result = PlantDiagnosticResult.fromJson({
        'predicted_class': 'Pepper__bell___healthy',
        'confidence': 0.91,
        'top_predictions': [
          {'label': 'Pepper__bell___healthy', 'confidence': 0.91},
        ],
        'latency_ms': 10,
        'model_version': 'onnx-1',
        'gradcam_base64': 'cG5n',
      });

      expect(result.displayDisease, 'Pepper Bell Healthy');
      expect(result.isHealthy, isTrue);
    });

    test('rejects responses that do not match the API contract', () {
      expect(
        () => PlantDiagnosticResult.fromJson({'disease': 'Tomato healthy'}),
        throwsFormatException,
      );
    });
  });
}
