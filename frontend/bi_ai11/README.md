# FarmPulse

FarmPulse is a smart agriculture application designed for Tunisian farmers. It combines artificial intelligence and business intelligence to help farmers monitor crops, optimize resources, and improve productivity sustainably.

## Overview

This Flutter project includes a mobile application for crop monitoring, disease detection, yield prediction, GPS-based recommendations, notifications, and BI-powered insights.

## Features

- Interactive dashboard for crop and field monitoring
- AI-powered plant disease detection and prediction tools
- GPS and recommendation workflows for farm operations
- Farmer-focused analytics and report generation
- Cross-platform Flutter interface for Android and iOS
- Firebase integration for authentication and data storage

## Technology stack

- Frontend: Flutter
- Backend/services: Firebase, Python APIs
- AI/ML: TensorFlow, scikit-learn, and related models
- BI: dashboards and reporting flows
- Data sources: images, field metadata, and agronomic datasets

## Getting Started

This project is a Flutter application. To run it locally:

1. Install Flutter and ensure it is available on your PATH.
2. Install dependencies:
   ```bash
   flutter pub get
   ```
3. Run the app:
   ```bash
   flutter run
   ```

## Plant diagnosis API

The diagnostic screen uploads the selected image to the FastAPI `/predict`
endpoint. Start the API from the repository root with the exported ONNX model
and `models/model.json` available. Load the root `.env` so the weather and
chat endpoints can read their server-side keys:

```powershell
uvicorn backend.app.main:app --reload --host 0.0.0.0 --port 8000 --env-file .env
```

The default API address `http://10.0.2.2:8000` is for the Android emulator.
For a physical Android device, use the computer's current LAN IP and keep
both devices on the same Wi-Fi. Allow inbound TCP port 8000 from the local
subnet in Windows Firewall. The FastAPI process must bind to `0.0.0.0`.

```powershell
# Physical Android device
flutter run --dart-define=DISEASE_API_URL=http://YOUR_PC_LAN_IP:8000

# Android emulator
flutter run --dart-define=DISEASE_API_URL=http://10.0.2.2:8000
```

The API returns the predicted PlantVillage class, top-three confidence scores,
and a Grad-CAM overlay as `gradcam_base64`. The backend needs the matching
PyTorch checkpoint (`models/best.pt`) as well as the ONNX model and metadata.
On this CPU setup, image analysis can take tens of seconds. The app allows up
to two minutes for a prediction. The overlay highlights image regions
influencing the predicted class; it is not a precise lesion segmentation or
treatment recommendation.

## Chatbot Groq setup

Keep the Groq API key on the FastAPI server; do not pass it with
`--dart-define` or put it in Flutter source. Create a Git-ignored `.env` file
in the repository root with:

```dotenv
GROQ_API_KEY=gsk_your_key_here
FIREBASE_PROJECT_ID=farmpulse-45a83
```

For local development, start FastAPI from the repository root:

```powershell
uvicorn backend.app.main:app --reload --host 0.0.0.0 --port 8000 --env-file .env
```

For Docker, Compose reads the same root `.env` file; rebuild the API after the
proxy change:

```powershell
docker compose up --build api
```

The Flutter chatbot sends the signed-in Firebase user's ID token to FastAPI
`/chat`. The API verifies that token before forwarding the conversation to
Groq, so the user must be signed in. If the backend IP differs from the
configured default, pass it to Flutter (Android emulator example):

```powershell
flutter run --dart-define=FARMPULSE_API_URL=http://10.0.2.2:8000
```

If Firestore denies chat-history access, the chatbot continues with an
in-memory conversation, but that history will not persist. To enable saved
history, merge these rules into the existing Firestore rules and publish them;
do not replace unrelated rules:

```text
match /users/{userId}/chats/{chatId} {
  allow read, create, update, delete: if request.auth != null
    && request.auth.uid == userId;

  match /messages/{messageId} {
    allow read, create, update, delete: if request.auth != null
      && request.auth.uid == userId;
  }
}
```

For more information, see the official Flutter documentation:

- [Lab: Write your first Flutter app](https://docs.flutter.dev/get-started/codelab)
- [Cookbook: Useful Flutter samples](https://docs.python -m venv venvflutter.dev/cookbook)
- [Flutter online documentation](https://docs.flutter.dev/)

## Dataset

- PlantVillage dataset for crop disease detection
- Additional project data links may be added here as needed

## License

MIT License © 2026 FarmPulse Team
