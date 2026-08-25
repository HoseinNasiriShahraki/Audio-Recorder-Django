import csv
import io
import math
import os
import sys
import wave
import zipfile
from array import array
from uuid import uuid4

from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_http_methods

PROMPTS_PATH = settings.BASE_DIR / "record" / "data" / "prompts.txt"
CSV_PATH = settings.BASE_DIR / "record" / "data" / "recordings.csv"
RECORDINGS_DIR = settings.MEDIA_ROOT / "recordings"
SESSION_PROMPTS_KEY = "recording_prompts"
SESSION_PROMPT_INDEX_KEY = "recording_prompt_index"
SESSION_PROMPT_FILE_KEY = "recording_prompt_file"
SESSION_COMPLETED_KEY = "recording_completed_prompts"
SESSION_SKIPPED_KEY = "recording_skipped_prompts"
SESSION_RECORDINGS_KEY = "recording_prompt_files"
MAX_PROMPT_FILE_SIZE = 15 * 1024 * 1024
WAV_SAMPLE_RATE = 16000
MIN_RECORDING_SECONDS = 0.7
SILENCE_RMS_THRESHOLD = 0.002
SILENCE_PEAK_THRESHOLD = 0.015


def parse_prompts(content):
    return [line.strip() for line in content.splitlines() if line.strip()]


def load_prompts():
    try:
        content = PROMPTS_PATH.read_text(encoding="utf-8")
    except FileNotFoundError:
        return [
            "sample",
            "recording",
            "prompt",
            "dataset",
            "audio",
            "microphone",
            "voice",
            "practice",
            "example",
            "words",
        ]

    prompts = parse_prompts(content)
    return prompts or ["sample recording prompt"]


def set_prompt_session(request, prompts, filename="Default prompts"):
    request.session[SESSION_PROMPTS_KEY] = prompts
    request.session[SESSION_PROMPT_INDEX_KEY] = 0
    request.session[SESSION_PROMPT_FILE_KEY] = filename
    request.session[SESSION_COMPLETED_KEY] = []
    request.session[SESSION_SKIPPED_KEY] = []
    request.session[SESSION_RECORDINGS_KEY] = {}


def normalize_prompt_indices(values, total):
    if not isinstance(values, list):
        return []
    return sorted({value for value in values if isinstance(value, int) and 0 <= value < total})


def get_prompt_state(request):
    prompts = request.session.get(SESSION_PROMPTS_KEY)
    if not isinstance(prompts, list) or not prompts:
        prompts = load_prompts()
        set_prompt_session(request, prompts)

    index = request.session.get(SESSION_PROMPT_INDEX_KEY, 0)
    if not isinstance(index, int):
        index = 0
    index = max(0, min(index, len(prompts)))
    request.session[SESSION_PROMPT_INDEX_KEY] = index

    total = len(prompts)
    completed = normalize_prompt_indices(
        request.session.get(SESSION_COMPLETED_KEY), total
    )
    if SESSION_COMPLETED_KEY not in request.session and index:
        completed = list(range(index))
    skipped = normalize_prompt_indices(
        request.session.get(SESSION_SKIPPED_KEY), total
    )
    skipped = [value for value in skipped if value not in completed]
    request.session[SESSION_COMPLETED_KEY] = completed
    request.session[SESSION_SKIPPED_KEY] = skipped

    processed = len(completed) + len(skipped)
    complete = index >= total
    if complete:
        prompt_status = "complete"
    elif index in completed:
        prompt_status = "recorded"
    elif index in skipped:
        prompt_status = "skipped"
    else:
        prompt_status = "pending"

    return {
        "prompt": "" if complete else prompts[index],
        "completed": len(completed),
        "skipped": len(skipped),
        "remaining": total - processed,
        "total": total,
        "progress": round((processed / total) * 100),
        "complete": complete,
        "all_processed": processed == total,
        "index": index,
        "current_number": total if complete else index + 1,
        "prompt_status": prompt_status,
        "previous_available": index > 0,
        "filename": request.session.get(
            SESSION_PROMPT_FILE_KEY, "Default prompts"
        ),
    }


def ensure_csv_header():
    if CSV_PATH.exists():
        return
    CSV_PATH.parent.mkdir(parents=True, exist_ok=True)
    with CSV_PATH.open("w", encoding="utf-8", newline="") as csv_file:
        writer = csv.writer(csv_file)
        writer.writerow(["prompt", "audio_filename"])


def validate_wav_upload(upload):
    try:
        upload.seek(0)
        with wave.open(upload, "rb") as wav_file:
            channels = wav_file.getnchannels()
            sample_width = wav_file.getsampwidth()
            sample_rate = wav_file.getframerate()
            frame_count = wav_file.getnframes()
            if channels != 1 or sample_width != 2 or sample_rate != WAV_SAMPLE_RATE:
                return "Audio must be 16-bit mono WAV at 16 kHz."

            duration = frame_count / sample_rate
            if duration < MIN_RECORDING_SECONDS:
                return f"Recording must be at least {MIN_RECORDING_SECONDS:.1f} seconds."

            sample_count = 0
            square_sum = 0
            peak = 0
            while True:
                chunk = wav_file.readframes(4096)
                if not chunk:
                    break
                samples = array("h")
                samples.frombytes(chunk)
                if sys.byteorder == "big":
                    samples.byteswap()
                sample_count += len(samples)
                square_sum += sum(sample * sample for sample in samples)
                peak = max(peak, max((abs(sample) for sample in samples), default=0))
    except (EOFError, wave.Error):
        return "Audio must be a valid WAV file."
    finally:
        upload.seek(0)

    rms = math.sqrt(square_sum / sample_count) / 32768 if sample_count else 0
    normalized_peak = peak / 32768
    if rms < SILENCE_RMS_THRESHOLD and normalized_peak < SILENCE_PEAK_THRESHOLD:
        return "Recording is silent or too quiet. Please record again."
    return None


def save_recording(upload, prompt_text, replace_filename=None):
    RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
    ensure_csv_header()
    filename = f"{uuid4().hex}.wav"
    storage = FileSystemStorage(location=RECORDINGS_DIR)
    saved_name = storage.save(filename, upload)
    relative_path = f"recordings/{saved_name}"
    if replace_filename:
        with CSV_PATH.open("r", encoding="utf-8", newline="") as csv_file:
            rows = list(csv.reader(csv_file))
        replaced = False
        for row in rows:
            if len(row) >= 2 and row[1] == replace_filename:
                row[:] = [prompt_text, relative_path]
                replaced = True
                break
        if not replaced:
            rows.append([prompt_text, relative_path])
        temporary_csv = CSV_PATH.with_suffix(".tmp")
        with temporary_csv.open("w", encoding="utf-8", newline="") as csv_file:
            csv.writer(csv_file).writerows(rows)
        os.replace(temporary_csv, CSV_PATH)

        old_recording = RECORDINGS_DIR / os.path.basename(replace_filename)
        old_recording.unlink(missing_ok=True)
    else:
        with CSV_PATH.open("a", encoding="utf-8", newline="") as csv_file:
            writer = csv.writer(csv_file)
            writer.writerow([prompt_text, relative_path])
    return relative_path


@require_http_methods(["GET"])
def record_page(request):
    state = get_prompt_state(request)
    return render(
        request,
        "record/record.html",
        {"prompt": state["prompt"], "prompt_state": state},
    )


@require_http_methods(["GET"])
def next_prompt(request):
    return JsonResponse(get_prompt_state(request))


@require_http_methods(["POST"])
def previous_prompt(request):
    state = get_prompt_state(request)
    if state["index"] > 0:
        request.session[SESSION_PROMPT_INDEX_KEY] = state["index"] - 1
    return JsonResponse(get_prompt_state(request))


@require_http_methods(["POST"])
def skip_prompt(request):
    state = get_prompt_state(request)
    if state["complete"]:
        return JsonResponse(state)

    completed = request.session[SESSION_COMPLETED_KEY]
    skipped = request.session[SESSION_SKIPPED_KEY]
    if state["index"] not in completed and state["index"] not in skipped:
        skipped.append(state["index"])
        request.session[SESSION_SKIPPED_KEY] = skipped
    request.session[SESSION_PROMPT_INDEX_KEY] = state["index"] + 1
    return JsonResponse(get_prompt_state(request))


@require_http_methods(["POST"])
def import_prompts(request):
    upload = request.FILES.get("prompt_file")
    if upload is None:
        return JsonResponse({"error": "Choose a text file first."}, status=400)
    if not upload.name.lower().endswith(".txt"):
        return JsonResponse({"error": "The prompt file must be a .txt file."}, status=400)
    if upload.size > MAX_PROMPT_FILE_SIZE:
        return JsonResponse({"error": "The prompt file must be 15 MB or smaller."}, status=400)

    try:
        content = upload.read().decode("utf-8-sig")
    except UnicodeDecodeError:
        return JsonResponse({"error": "Save the text file with UTF-8 encoding."}, status=400)

    prompts = parse_prompts(content)
    if not prompts:
        return JsonResponse({"error": "The text file has no non-empty prompts."}, status=400)

    set_prompt_session(request, prompts, upload.name)
    return JsonResponse(get_prompt_state(request))


@require_http_methods(["POST"])
def save_recording_view(request):
    prompt_text = request.POST.get("prompt", "").strip()
    upload = request.FILES.get("audio")
    if not prompt_text:
        return JsonResponse({"error": "Missing prompt."}, status=400)
    if upload is None:
        return JsonResponse({"error": "Missing audio."}, status=400)

    state = get_prompt_state(request)
    if state["complete"]:
        return JsonResponse({"error": "All prompts are already complete."}, status=409)
    if prompt_text != state["prompt"]:
        return JsonResponse({"error": "The displayed prompt is no longer current."}, status=409)

    audio_error = validate_wav_upload(upload)
    if audio_error:
        return JsonResponse({"error": audio_error}, status=400)

    recordings = request.session.get(SESSION_RECORDINGS_KEY, {})
    if not isinstance(recordings, dict):
        recordings = {}
    old_filename = recordings.get(str(state["index"]))
    filename = save_recording(upload, prompt_text, old_filename)
    recordings[str(state["index"])] = filename
    request.session[SESSION_RECORDINGS_KEY] = recordings

    completed = request.session[SESSION_COMPLETED_KEY]
    if state["index"] not in completed:
        completed.append(state["index"])
        request.session[SESSION_COMPLETED_KEY] = completed
    skipped = request.session[SESSION_SKIPPED_KEY]
    if state["index"] in skipped:
        skipped.remove(state["index"])
        request.session[SESSION_SKIPPED_KEY] = skipped

    request.session[SESSION_PROMPT_INDEX_KEY] = state["index"] + 1
    next_state = get_prompt_state(request)
    next_state["audio_filename"] = filename
    return JsonResponse(next_state)


@require_http_methods(["GET"])
def dataset_zip(request):
    ensure_csv_header()
    zip_buffer = io.BytesIO()
    with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        if CSV_PATH.exists():
            archive.write(CSV_PATH, arcname="recordings.csv")
        if RECORDINGS_DIR.exists():
            for root, _, files in os.walk(RECORDINGS_DIR):
                for filename in files:
                    file_path = os.path.join(root, filename)
                    arcname = os.path.join("recordings", filename)
                    archive.write(file_path, arcname=arcname)

    response = HttpResponse(zip_buffer.getvalue(),
                            content_type="application/zip")
    response["Content-Disposition"] = "attachment; filename=dataset.zip"
    return response
