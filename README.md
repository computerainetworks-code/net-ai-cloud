# net.AI (NES 312) - v3

* chat_server/  chat, quizzes, diagrams, and the pre-recorded video catalog (video_manifest.json).
  The chat never generates videos. It picks the matching pre-recorded video.
* flutter_app/  one app for Linux, Windows, Android. Three separate players:
  chat card player, My Videos player, Videos tab player.
* videos/       pre-recorded MP4 (+ optional SRT) named by section id, delivered on the USB.

Deploy: push to main. Render redeploys chat_server.
Run: cd flutter_app && flutter pub get && flutter run -d linux
