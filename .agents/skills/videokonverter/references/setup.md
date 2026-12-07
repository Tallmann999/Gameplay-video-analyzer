# Настройка инструмента

1. Установите Python 3.10+, [FFmpeg и FFprobe](https://ffmpeg.org/download.html), затем Python-зависимости из корня репозитория.

   ```bash
   python -m pip install -r requirements.txt
   python .agents/skills/videokonverter/scripts/video.py doctor
   ```

2. Для локального распознавания установите [whisper.cpp](https://github.com/ggml-org/whisper.cpp/blob/master/README.md) и многоязычную модель, например `ggml-base.bin`. Добавьте программы в PATH и задайте `VIDEO_WHISPER_MODEL` с путём к модели. Портативный набор по пути `~/.codex/media-analysis-runtime` распознаётся автоматически. Без Whisper можно передать SRT с таймкодами видео. Скрипты обработки видео и распознавания выполняются локально. Для анализа Codex читает выбранные кадры и текст.
3. Откройте корень клона в Codex. Если навык не появился, начните новый чат в этой папке или попросите открыть `.agents/skills/videokonverter/SKILL.md`. [Расположение навыков Codex](https://learn.chatgpt.com/docs/build-skills#where-codex-loads-local-skills)

## Выбор дорожки

В OBS удобно записывать микрофон отдельно и назвать дорожку Mic. Если дорожки смешаны, расшифровка может включать голоса из игры. Узнать номера дорожек и вручную подготовить материалы можно командами ниже.

```bash
python .agents/skills/videokonverter/scripts/video.py probe "запись.mp4"
python .agents/skills/videokonverter/scripts/video.py prepare "запись.mp4" --out output/session --audio-track 1 --language ru
```

Номер `--audio-track 1` означает вторую аудиодорожку. Для отдельного файла используйте `--voice "голос.wav"`. Если голосовой файл начинается на третьей секунде видео, добавьте `--voice-offset 3`. Для готовой расшифровки передайте `--srt "субтитры.srt"`.

Для нестандартной установки доступны `VIDEO_RUNTIME`, `VIDEO_FFMPEG`, `VIDEO_FFPROBE`, `VIDEO_WHISPER` и `VIDEO_WHISPER_MODEL`. Если для схем нужен другой шрифт, задайте `VIDEO_FONT` с путём к TTF с кириллицей.
