# Rise & Remember renderer

GitHub Actions job that turns a script sent by n8n into finished videos using only free tools:
Edge TTS (voice), Wikimedia Commons public-domain images, Pollinations (AI images), Pixabay (backup stock),
ffmpeg and Pillow. Shorts render at 1080x1920 / 60 fps, long videos at 1920x1080 / 30 fps.

- `data/topics.json` is the topic list. Add your own titles (exact Wikipedia article names).
- `data/used_topics.json` is updated automatically so topics never repeat.
- Put royalty-free `.mp3` tracks (YouTube Audio Library) in `assets/music/` for quiet background music.

See SETUP.md (shipped alongside) for the full setup.
