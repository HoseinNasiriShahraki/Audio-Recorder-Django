# Audio Recording Dataset Helper

This Django app serves a lightweight recording page for building speech datasets. It shows a short prompt (5–10 words), records audio in the browser, and appends the prompt + saved filename to a CSV file.

## Quick start

1. Install dependencies (see `requirements.txt`).
2. Run migrations and start the dev server:

```
python manage.py migrate
python manage.py runserver
```

3. Open `http://127.0.0.1:8000/` and start recording.

## Prompts and output

- Prompts are loaded from `record/data/prompts.txt`.
- Recordings are saved under `media/recordings/`.
- Metadata is appended to `record/data/recordings.csv` with columns: `prompt`, `audio_filename`.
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

	Without those volumes, recordings and the CSV live inside the container at
	`/app/media/recordings` and `/app/record/data/recordings.csv` and will be lost
	when the container is removed.

Multi-arch image example (amd64 + arm64):

```bash
docker buildx build --platform linux/amd64,linux/arm64 \
	-t your-registry/audio-recording-app:latest --push .
```

## Notes

- The recording page uses the browser `MediaRecorder` API, so HTTPS is required outside localhost.
- Update `record/data/prompts.txt` to use your own word list.
