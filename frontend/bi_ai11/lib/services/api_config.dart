class ApiConfig {
  static const String gpsApi = "http://192.168.1.127:5000";
  static const String cropApi = "http://192.168.1.127:5001";
  static const String agendaApi = "http://192.168.1.127:8000";
  static const String diseaseApi = String.fromEnvironment(
    'DISEASE_API_URL',
    defaultValue: 'http://192.168.43.80:8000',
  );
  static const String backendApi = String.fromEnvironment(
    'FARMPULSE_API_URL',
    defaultValue: diseaseApi,
  );
}
