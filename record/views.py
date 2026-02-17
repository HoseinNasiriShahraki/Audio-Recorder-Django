import csv
import io
import os
import random
import zipfile
from uuid import uuid4

from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.http import HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_http_methods

PROMPTS_PATH = settings.BASE_DIR / "record" / "data" / "prompts.txt"
CSV_PATH = settings.BASE_DIR / "record" / "data" / "recordings.csv"
RECORDINGS_DIR = settings.MEDIA_ROOT / "recordings"


def load_words():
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

    words = [word.strip() for word in content.split() if word.strip()]
    return words or ["sample", "recording", "prompt"]


def get_prompt():
    words = load_words()
    target_count = random.randint(5, 10)
    if len(words) >= target_count:
        chosen = random.sample(words, target_count)
    else:
        chosen = random.choices(words, k=target_count)
    return " ".join(chosen)


def ensure_csv_header():
    if CSV_PATH.exists():
        return
    CSV_PATH.parent.mkdir(parents=True, exist_ok=True)
    with CSV_PATH.open("w", encoding="utf-8", newline="") as csv_file:
        writer = csv.writer(csv_file)
        writer.writerow(["prompt", "audio_filename"])


def save_recording(upload, prompt_text):
    RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
    ensure_csv_header()
    ext = os.path.splitext(upload.name)[1] or ".webm"
    filename = f"{uuid4().hex}{ext}"
    storage = FileSystemStorage(location=RECORDINGS_DIR)
    saved_name = storage.save(filename, upload)
    relative_path = f"recordings/{saved_name}"
    with CSV_PATH.open("a", encoding="utf-8", newline="") as csv_file:
        writer = csv.writer(csv_file)
        writer.writerow([prompt_text, relative_path])
    return relative_path


@require_http_methods(["GET"])
def record_page(request):
    prompt = get_prompt()
    return render(request, "record/record.html", {"prompt": prompt})


@require_http_methods(["GET"])
def next_prompt(request):
    return JsonResponse({"prompt": get_prompt()})


@require_http_methods(["POST"])
def save_recording_view(request):
    prompt_text = request.POST.get("prompt", "").strip()
    upload = request.FILES.get("audio")
    if not prompt_text:
        return HttpResponseBadRequest("Missing prompt")
    if upload is None:
        return HttpResponseBadRequest("Missing audio")
    filename = save_recording(upload, prompt_text)
    return JsonResponse({"filename": filename})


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
