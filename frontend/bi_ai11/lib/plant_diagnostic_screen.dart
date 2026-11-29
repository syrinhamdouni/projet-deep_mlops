import 'dart:convert';
import 'dart:io';
import 'package:flutter/material.dart';
import 'package:pdf/pdf.dart';
import 'package:pdf/widgets.dart' as pw;
import 'package:printing/printing.dart';
import 'package:cloud_firestore/cloud_firestore.dart';
import 'package:firebase_auth/firebase_auth.dart';
import 'user_manager.dart';
import 'image_helper.dart';
import '../services/plant_diagnostic_service.dart';

class PlantDiagnosticScreen extends StatefulWidget {
  final String imagePath;
  const PlantDiagnosticScreen({super.key, required this.imagePath});

  @override
  State<PlantDiagnosticScreen> createState() => _PlantDiagnosticScreenState();
}

class _PlantDiagnosticScreenState extends State<PlantDiagnosticScreen>
    with SingleTickerProviderStateMixin {
  late AnimationController _controller;
  bool _isAnalyzing = true;
  PlantDiagnosticResult? diagnosticResult;
  String? _errorMessage;

  @override
  void initState() {
    super.initState();

    _controller = AnimationController(
      duration: const Duration(seconds: 2),
      vsync: this,
    )..repeat(reverse: true);

    _analyzeImage();
  }

  Future<void> _analyzeImage() async {
    try {
      final result = await PlantDiagnosticService.diagnosePlant(
        imagePath: widget.imagePath,
      );

      if (mounted) {
        setState(() {
          diagnosticResult = result;
          _errorMessage = null;
          _isAnalyzing = false;
        });

        _controller.stop();

        _saveDiagnosticToFirebase();
      }
    } catch (error) {
      if (mounted) {
        setState(() {
          _errorMessage = error.toString();
          _isAnalyzing = false;
        });
        _controller.stop();
      }
    }
  }

  void _retryAnalysis() {
    setState(() {
      _isAnalyzing = true;
      _errorMessage = null;
      diagnosticResult = null;
    });
    _controller.repeat(reverse: true);
    _analyzeImage();
  }

  @override
  void dispose() {
    _controller.dispose();
    super.dispose();
  }

  Future<void> _saveDiagnosticToFirebase() async {
    try {
      final user = FirebaseAuth.instance.currentUser;
      if (user != null) {
        final result = diagnosticResult!;
        await FirebaseFirestore.instance
            .collection('users')
            .doc(user.uid)
            .collection('diagnostics')
            .add({
          'disease': result.disease,
          'confidence': result.confidence * 100,
          'modelVersion': result.modelVersion,
          'date': FieldValue.serverTimestamp(),
          'imagePath': widget.imagePath,
        });
      }
    } catch (e) {
      debugPrint("Erreur lors de l'enregistrement Firebase: $e");
    }
  }

  Future<void> _saveAsPdf() async {
    final pdf = pw.Document();
    final imageBytes = await File(widget.imagePath).readAsBytes();
    final image = pw.MemoryImage(imageBytes);
    final userName = UserManager().user.name;
    final result = diagnosticResult!;

    pdf.addPage(
      pw.Page(
        pageFormat: PdfPageFormat.a4,
        build: (pw.Context context) {
          return pw.Padding(
            padding: const pw.EdgeInsets.all(20),
            child: pw.Column(
              crossAxisAlignment: pw.CrossAxisAlignment.start,
              children: [
                pw.Row(
                  mainAxisAlignment: pw.MainAxisAlignment.spaceBetween,
                  children: [
                    pw.Text('FarmPulse - Rapport',
                        style: pw.TextStyle(
                            color: PdfColors.green,
                            fontWeight: pw.FontWeight.bold)),
                    pw.Text(
                        'Date: ${DateTime.now().toString().substring(0, 10)}'),
                  ],
                ),
                pw.SizedBox(height: 10),
                pw.Text('Agriculteur: $userName'),
                pw.Divider(),
                pw.SizedBox(height: 20),
                pw.Center(
                  child: pw.Text('Rapport de Diagnostic de Plante',
                      style: pw.TextStyle(
                          fontSize: 24, fontWeight: pw.FontWeight.bold)),
                ),
                pw.SizedBox(height: 20),
                pw.Center(
                  child: pw.Container(
                    height: 170,
                    child: pw.Row(
                      children: [
                        pw.Expanded(
                          child: pw.Column(
                            children: [
                              pw.Text('Image originale'),
                              pw.Expanded(child: pw.Image(image)),
                            ],
                          ),
                        ),
                        pw.SizedBox(width: 8),
                        pw.Expanded(
                          child: pw.Column(
                            children: [
                              pw.Text('Grad-CAM'),
                              pw.Expanded(
                                child: pw.Image(
                                  pw.MemoryImage(
                                    base64Decode(result.gradcamBase64),
                                  ),
                                ),
                              ),
                            ],
                          ),
                        ),
                      ],
                    ),
                  ),
                ),
                pw.SizedBox(height: 20),
                pw.Text('Classe prédite: ${result.displayDisease}',
                    style: pw.TextStyle(
                        fontSize: 18,
                        fontWeight: pw.FontWeight.bold,
                        color: PdfColors.green)),
                pw.SizedBox(height: 10),
                pw.Text(
                    'Confiance: ${(result.confidence * 100).toStringAsFixed(2)}%',
                    style: pw.TextStyle(fontSize: 14)),
                pw.SizedBox(height: 20),
                pw.Text('Plante: ${result.plantName}'),
                pw.Text('Modèle: ${result.modelVersion}'),
                pw.SizedBox(height: 16),
                pw.Text(
                  'Cette prédiction automatique est une aide indicative, '
                  'pas un diagnostic agronomique confirmé.',
                ),
              ],
            ),
          );
        },
      ),
    );

    await Printing.layoutPdf(
      onLayout: (PdfPageFormat format) async => pdf.save(),
      name: 'diagnostic_plante_${DateTime.now().millisecondsSinceEpoch}.pdf',
    );
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: const Color(0xFFFBFBF1),
      appBar: AppBar(
        backgroundColor: Colors.transparent,
        elevation: 0,
        leading: IconButton(
          icon: const Icon(Icons.arrow_back, color: Color(0xFF1C5000)),
          onPressed: () => Navigator.pop(context),
        ),
        title: const Text(
          'Diagnostic des plantes 🍃',
          style: TextStyle(
            color: Color(0xFF1C5000),
            fontWeight: FontWeight.bold,
            fontSize: 18,
          ),
        ),
        centerTitle: true,
      ),
      body: SingleChildScrollView(
        padding: const EdgeInsets.all(16),
        child: Column(
          children: [
            _buildImageCard(),
            if (!_isAnalyzing && diagnosticResult != null) ...[
              const SizedBox(height: 16),
              _buildResultCard(),
              const SizedBox(height: 16),
              _buildGradCamCard(),
              const SizedBox(height: 16),
              _buildPredictionsCard(),
              const SizedBox(height: 16),
              _buildRecommendationsCard(),
              const SizedBox(height: 24),
              _buildActionButtons(),
            ],
            if (!_isAnalyzing && _errorMessage != null) ...[
              const SizedBox(height: 16),
              _buildErrorCard(),
            ],
          ],
        ),
      ),
    );
  }

  Widget _buildImageCard() {
    return Container(
      decoration: BoxDecoration(
        color: Colors.white,
        borderRadius: BorderRadius.circular(20),
        boxShadow: [
          BoxShadow(color: Colors.black.withOpacity(0.05), blurRadius: 10)
        ],
      ),
      padding: const EdgeInsets.all(12),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              const Icon(Icons.image_outlined, color: Colors.green, size: 20),
              const SizedBox(width: 8),
              const Text(
                'Image sélectionnée',
                style: TextStyle(
                    fontWeight: FontWeight.bold, color: Color(0xFF1C5000)),
              ),
              const Spacer(),
            ],
          ),
          const SizedBox(height: 12),
          Stack(
            children: [
              ClipRRect(
                borderRadius: BorderRadius.circular(15),
                child: Image.file(
                  File(widget.imagePath),
                  width: double.infinity,
                  height: 200,
                  fit: BoxFit.cover,
                ),
              ),
              if (_isAnalyzing)
                AnimatedBuilder(
                  animation: _controller,
                  builder: (context, child) {
                    return Positioned(
                      top: _controller.value * 180,
                      left: 0,
                      right: 0,
                      child: Container(
                        height: 2,
                        decoration: BoxDecoration(
                          boxShadow: [
                            BoxShadow(
                              color: Colors.green.withOpacity(0.5),
                              blurRadius: 10,
                              spreadRadius: 2,
                            ),
                          ],
                          gradient: const LinearGradient(
                            colors: [
                              Colors.transparent,
                              Colors.green,
                              Colors.transparent
                            ],
                          ),
                        ),
                      ),
                    );
                  },
                ),
              if (_isAnalyzing)
                Positioned.fill(
                  child: Container(
                    decoration: BoxDecoration(
                      color: Colors.black.withOpacity(0.1),
                      borderRadius: BorderRadius.circular(15),
                    ),
                    child: const Center(
                      child: Column(
                        mainAxisSize: MainAxisSize.min,
                        children: [
                          CircularProgressIndicator(color: Colors.white),
                          SizedBox(height: 12),
                          Text(
                            'Analyse en cours...',
                            style: TextStyle(
                                color: Colors.white,
                                fontWeight: FontWeight.bold),
                          ),
                        ],
                      ),
                    ),
                  ),
                ),
            ],
          ),
        ],
      ),
    );
  }

  Widget _buildResultCard() {
    final result = diagnosticResult!;
    final resultColor = result.isHealthy ? Colors.green : Colors.deepOrange;

    return Container(
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: Colors.white,
        borderRadius: BorderRadius.circular(20),
        boxShadow: [
          BoxShadow(color: Colors.black.withOpacity(0.05), blurRadius: 10)
        ],
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              const Icon(Icons.analytics_outlined,
                  color: Colors.green, size: 20),
              const SizedBox(width: 8),
              const Text('Résultat du diagnostic',
                  style: TextStyle(
                      fontWeight: FontWeight.bold, color: Color(0xFF1C5000))),
            ],
          ),
          const SizedBox(height: 16),
          Row(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Container(
                padding: const EdgeInsets.all(10),
                decoration: BoxDecoration(
                  color: resultColor.withOpacity(0.1),
                  shape: BoxShape.circle,
                ),
                child: Icon(
                  result.isHealthy
                      ? Icons.check_circle_outline
                      : Icons.eco_outlined,
                  color: resultColor,
                  size: 30,
                ),
              ),
              const SizedBox(width: 16),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      result.isHealthy
                          ? 'Classe prédite - plante saine'
                          : 'Classe prédite',
                      style: TextStyle(
                          color: resultColor,
                          fontSize: 12,
                          fontWeight: FontWeight.bold),
                    ),
                    Text(
                      result.displayDisease,
                      style: const TextStyle(
                        fontSize: 18,
                        fontWeight: FontWeight.bold,
                        color: Color(0xFF1C5000),
                      ),
                    ),
                    const SizedBox(height: 8),
                    Row(
                      children: [
                        const Text('Confiance',
                            style: TextStyle(color: Colors.grey, fontSize: 12)),
                        const Spacer(),
                        Text(
                          '${(result.confidence * 100).toStringAsFixed(2)}%',
                          style: const TextStyle(
                            color: Colors.green,
                            fontWeight: FontWeight.bold,
                          ),
                        ),
                      ],
                    ),
                    const SizedBox(height: 4),
                    LinearProgressIndicator(
                      value: result.confidence.clamp(0.0, 1.0),
                      backgroundColor: Colors.grey[200],
                      color: Colors.green,
                      borderRadius: BorderRadius.circular(5),
                    ),
                  ],
                ),
              ),
            ],
          ),
          const Divider(height: 32),
          Text(
            'Plante: ${result.plantName}  ·  Modèle: ${result.modelVersion}',
            style: const TextStyle(color: Colors.grey, fontSize: 13),
          ),
          const SizedBox(height: 4),
          Text(
            'Temps d’inférence: ${result.latencyMs.toStringAsFixed(1)} ms',
            style: const TextStyle(color: Colors.grey, fontSize: 12),
          ),
        ],
      ),
    );
  }

  Widget _buildPredictionsCard() {
    final predictions = diagnosticResult!.predictions;
    return Container(
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
        color: Colors.white,
        borderRadius: BorderRadius.circular(20),
        boxShadow: [
          BoxShadow(color: Colors.black.withOpacity(0.05), blurRadius: 10)
        ],
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              const Icon(Icons.bar_chart_outlined,
                  color: Colors.green, size: 20),
              const SizedBox(width: 8),
              const Text('Autres prédictions',
                  style: TextStyle(
                      fontWeight: FontWeight.bold, color: Color(0xFF1C5000))),
            ],
          ),
          const SizedBox(height: 12),
          ...predictions.skip(1).map(
                (prediction) => Padding(
                  padding: const EdgeInsets.only(bottom: 10),
                  child: Row(
                    children: [
                      Expanded(child: Text(prediction.displayLabel)),
                      const SizedBox(width: 12),
                      Text(
                          '${(prediction.confidence * 100).toStringAsFixed(1)}%'),
                    ],
                  ),
                ),
              ),
        ],
      ),
    );
  }

  Widget _buildGradCamCard() {
    return Container(
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
        color: Colors.white,
        borderRadius: BorderRadius.circular(20),
        boxShadow: [
          BoxShadow(color: Colors.black.withOpacity(0.05), blurRadius: 10)
        ],
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const Row(
            children: [
              Icon(Icons.whatshot_outlined, color: Colors.deepOrange, size: 20),
              SizedBox(width: 8),
              Text(
                'Visualisation Grad-CAM',
                style: TextStyle(
                  fontWeight: FontWeight.bold,
                  color: Color(0xFF1C5000),
                ),
              ),
            ],
          ),
          const SizedBox(height: 12),
          ClipRRect(
            borderRadius: BorderRadius.circular(15),
            child: Image.memory(
              base64Decode(diagnosticResult!.gradcamBase64),
              width: double.infinity,
              height: 220,
              fit: BoxFit.contain,
            ),
          ),
          const SizedBox(height: 8),
          const Text(
            'Les couleurs chaudes indiquent les zones ayant le plus contribué '
            'à la prédiction; elles ne délimitent pas précisément une lésion.',
            style: TextStyle(fontSize: 12, color: Colors.black54),
          ),
        ],
      ),
    );
  }

  Widget _buildRecommendationsCard() {
    return Container(
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: const Color(0xFFF1F8E9),
        borderRadius: BorderRadius.circular(20),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const Row(
            children: [
              Icon(Icons.tips_and_updates_outlined,
                  color: Colors.green, size: 20),
              SizedBox(width: 8),
              Text('Conseil',
                  style: TextStyle(
                      fontWeight: FontWeight.bold, color: Colors.green)),
            ],
          ),
          const SizedBox(height: 12),
          const Text(
            'Le Grad-CAM visualise les zones qui influencent la classification, '
            'mais ne constitue pas une délimitation exacte de la maladie ni '
            'une recommandation de traitement.',
            style: TextStyle(fontSize: 13, color: Colors.black87),
          ),
        ],
      ),
    );
  }

  Widget _buildErrorCard() {
    return Padding(
      padding: const EdgeInsets.all(16),
      child: Container(
        padding: const EdgeInsets.all(16),
        decoration: BoxDecoration(
          color: Colors.white,
          borderRadius: BorderRadius.circular(16),
        ),
        child: Column(
          children: [
            const Icon(Icons.cloud_off_outlined,
                color: Colors.deepOrange, size: 36),
            const SizedBox(height: 8),
            const Text(
              'Impossible de contacter le service de diagnostic.',
              textAlign: TextAlign.center,
              style: TextStyle(fontWeight: FontWeight.bold),
            ),
            const SizedBox(height: 8),
            Text(_errorMessage!, textAlign: TextAlign.center),
            const SizedBox(height: 12),
            ElevatedButton.icon(
              onPressed: _retryAnalysis,
              icon: const Icon(Icons.refresh),
              label: const Text('Réessayer'),
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildActionButtons() {
    return Column(
      children: [
        OutlinedButton.icon(
          onPressed: () {
            Navigator.pop(context);
            ImageHelper.showImageSourceDialog(context);
          },
          icon: const Icon(Icons.cloud_upload_outlined),
          label: const Text('Diagnostiquer une autre image'),
          style: OutlinedButton.styleFrom(
            minimumSize: const Size(double.infinity, 50),
            foregroundColor: const Color(0xFF1C5000),
            side: const BorderSide(color: Colors.grey, width: 0.5),
            shape:
                RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
          ),
        ),
        const SizedBox(height: 12),
        ElevatedButton.icon(
          onPressed: _saveAsPdf,
          icon: const Icon(Icons.save_outlined, color: Colors.white),
          label: const Text('Enregistrer le résultat',
              style: TextStyle(color: Colors.white)),
          style: ElevatedButton.styleFrom(
            backgroundColor: const Color(0xFF388E3C),
            minimumSize: const Size(double.infinity, 50),
            shape:
                RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
          ),
        ),
      ],
    );
  }
}
