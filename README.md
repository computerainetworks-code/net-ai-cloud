# net.AI — Computer Networks (NES 312) AI assistant

Three parts, each independent:

| Folder | What it is | Where it runs |
|---|---|---|
| `chat_server/` | Chat (`/ask`), voice-to-text (`/transcribe`), quiz (`/quiz`), Mermaid diagrams | https://net-ai.onrender.com |
| `video_server/` | Video generation (`/video/jobs`) — separate server so it doesn't slow the chat | https://net-ai-backend.onrender.com |
| `flutter_app/` | One app for Linux, Windows and Android (UI only; all heavy work is on the servers) | your device |

Features (as required by the course guide): Socratic AI tutor, RAG over the course books (Pinecone),
Mermaid diagrams, quiz generator, video generator, voice input, mobile + PC apps.

## 1. Keys
Copy `.env.example` to `.env` inside each server folder and fill the keys
(`Google_API_KEY`, `Google_API_KEY2`, `Google_API_KEY3`, `Groq_API_KEY`, `PINECONE_API_KEY`, `PINECONE_INDEX_NAME`).
Gemini is primary; Groq is only a fallback. On Render, put the same names under *Environment*.

## 2. Run the servers locally
```bash
cd chat_server  && python3 -m venv venv && source venv/bin/activate && pip install -r requirements.txt \
                && uvicorn app:app --port 8000
cd video_server && python3 -m venv venv && source venv/bin/activate && pip install -r requirements.txt \
                && uvicorn video_service:app --port 10000      # needs ffmpeg + Arabic font (fonts-noto-core)
```
## 3. Deploy on Render
* `chat_server`: Web Service, Python, build `pip install -r requirements.txt`, start `uvicorn app:app --host 0.0.0.0 --port $PORT`.
* `video_server`: Web Service, **Runtime = Docker** (the Dockerfile installs ffmpeg and Arabic fonts — without them video generation fails).
* First request after idle takes ~1 min (free tier wakes up).

## 4. Run the app
```bash
cd flutter_app
./setup_platforms.sh            # first time only
flutter run -d linux            # or -d windows / -d <android>
# against local servers:
flutter run -d linux --dart-define=CHAT_URL=http://127.0.0.1:8000 --dart-define=VIDEO_URL=http://127.0.0.1:10000
```
On Android emulator use `http://10.0.2.2:8000` instead of 127.0.0.1.
