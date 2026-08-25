import csv
import io
import os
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
SESSION_PROMPTS_KEY = "recording_prompts"
SESSION_PROMPT_INDEX_KEY = "recording_prompt_index"
SESSION_PROMPT_FILE_KEY = "recording_prompt_file"
MAX_PROMPT_FILE_SIZE = 15 * 1024 * 1024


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
    complete = index >= total
    return {
        "prompt": "" if complete else prompts[index],
        "completed": index,
        "remaining": total - index,
        "total": total,
        "progress": round((index / total) * 100),
        "complete": complete,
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
        return HttpResponseBadRequest("Missing prompt")
    if upload is None:
        return HttpResponseBadRequest("Missing audio")

    state = get_prompt_state(request)
    if state["complete"]:
        return JsonResponse({"error": "All prompts are already complete."}, status=409)
    if prompt_text != state["prompt"]:
        return JsonResponse({"error": "The displayed prompt is no longer current."}, status=409)

    filename = save_recording(upload, prompt_text)
    request.session[SESSION_PROMPT_INDEX_KEY] = state["completed"] + 1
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
