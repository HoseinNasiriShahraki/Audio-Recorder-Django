# Audio Recording Dataset Helper

This Django app serves a lightweight recording page for building speech datasets. It shows one prompt from the configured text file, records audio in the browser, and appends the prompt + saved filename to a CSV file.

## Screenshots

### Recorder

The recording workspace includes ordered prompts, progress tracking, a live waveform, audio quality checks, preview, and keyboard shortcuts.

![Audio recording workspace](docs/screenshots/recorder.png)

### Recording library

The dataset catalog provides playback, search, quality metadata, downloads, re-recording, and single or multi-select deletion.

![Recording library](docs/screenshots/recording-library.png)

## Quick start

1. Install dependencies (see `requirements.txt`).
2. Run migrations and start the dev server:

```
python manage.py migrate
python manage.py runserver
```

3. Open `http://127.0.0.1:8000/` and start recording.

## Prompts and output

- Prompts are loaded from `record/data/prompts.txt`, one non-empty line per prompt.
- A user can import a UTF-8 `.txt` or `.csv` prompt file from the recording page. CSV imports show the columns and first five rows, then let the user choose which column contains prompt text. Imported prompts and progress are kept in that browser session.
- Prompts are presented in file order, and progress advances after each recording is saved successfully.
- Recordings can be previewed and re-recorded before saving. Previous and Skip controls are available without changing prompt order.
- Recordings shorter than 0.7 seconds or detected as silence are rejected in both the browser and server.
- Recordings are resampled in the browser and validated by the server as 16-bit mono WAV at 16 kHz before being saved under `media/recordings/`.
- Keyboard shortcuts: Space starts/stops, Enter saves a valid preview, R re-records, P goes back, and S skips.
- Metadata is appended to `record/data/recordings.csv` with columns: `prompt`, `audio_filename`.
- The recordings library at `http://127.0.0.1:8000/recordings/` provides search, pagination, playback, duration and format status, individual downloads, single or multi-select deletion, and re-recording while preserving current prompt progress.
- Download everything as a single archive from `http://127.0.0.1:8000/dataset.zip`.

## Docker

Build the image:

```bash
docker build -t audio-recording-app .
```

Run the container (mount volumes to persist recordings + CSV):

```bash
docker run --rm -p 8000:8000 \
	-v "${PWD}/media:/app/media" \
	-v "${PWD}/record/data:/app/record/data" \
	audio-recording-app
```

Database migrations run automatically when the container starts. The
`record/data` volume also persists the SQLite session database used for imported
prompts and progress. Without these volumes, recordings, metadata, and session
progress will be lost when the container is removed.

Multi-arch image example (amd64 + arm64):

```bash
docker buildx build --platform linux/amd64,linux/arm64 \
	-t your-registry/audio-recording-app:latest --push .
```

## Notes

- The recording page uses the browser `MediaRecorder` API, so HTTPS is required outside localhost.
- Update `record/data/prompts.txt` to use your own prompts, with one complete prompt per line.
