import csv
import io
import math
import mimetypes
import os
import sys
import unicodedata
import wave
import zipfile
from array import array
from pathlib import PurePosixPath
from uuid import uuid4

from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.core.paginator import Paginator
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

PROMPTS_PATH = settings.BASE_DIR / "record" / "data" / "prompts.txt"
CSV_PATH = settings.BASE_DIR / "record" / "data" / "recordings.csv"
RECORDINGS_DIR = settings.MEDIA_ROOT / "recordings"
SESSION_PROMPTS_KEY = "recording_prompts"
SESSION_PROMPT_INDEX_KEY = "recording_prompt_index"
SESSION_PROMPT_FILE_KEY = "recording_prompt_file"
SESSION_PROMPT_SET_ID_KEY = "recording_prompt_set_id"
SESSION_COMPLETED_KEY = "recording_completed_prompts"
SESSION_SKIPPED_KEY = "recording_skipped_prompts"
SESSION_RECORDINGS_KEY = "recording_prompt_files"
SESSION_PENDING_CSV_KEY = "recording_pending_csv"
SESSION_RESUME_STATE_KEY = "recording_resume_state"
MAX_PROMPT_FILE_SIZE = 50 * 1024 * 1024
CSV_PREVIEW_ROWS = 5
WAV_SAMPLE_RATE = 16000
MIN_RECORDING_SECONDS = 0.7
SILENCE_RMS_THRESHOLD = 0.002
SILENCE_PEAK_THRESHOLD = 0.015
RECORDINGS_PER_PAGE = 12
PROMPT_SESSION_KEYS = (
    SESSION_PROMPTS_KEY,
    SESSION_PROMPT_INDEX_KEY,
    SESSION_PROMPT_FILE_KEY,
    SESSION_PROMPT_SET_ID_KEY,
    SESSION_COMPLETED_KEY,
    SESSION_SKIPPED_KEY,
    SESSION_RECORDINGS_KEY,
)


def parse_prompts(content):
    return [line.strip() for line in content.splitlines() if line.strip()]


def parse_csv_for_preview(content):
    try:
        dialect = csv.Sniffer().sniff(content[:8192], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel

    try:
        parsed_rows = list(csv.reader(io.StringIO(content, newline=""), dialect))
    except csv.Error as error:
        raise ValueError(f"Could not parse CSV: {error}") from error

    rows = [row for row in parsed_rows if any(cell.strip() for cell in row)]
    if not rows:
        raise ValueError("The CSV file is empty.")

    header = rows[0]
    if not header:
        raise ValueError("The CSV file has no columns.")
    if any(len(row) > len(header) for row in rows[1:]):
        raise ValueError("A CSV row has more values than the header.")

    columns = []
    used_names = {}
    for index, value in enumerate(header):
        raw_name = value.strip() or f"Column {index + 1}"
        base_name = raw_name[:120] + ("…" if len(raw_name) > 120 else "")
        occurrence = used_names.get(base_name, 0) + 1
        used_names[base_name] = occurrence
        columns.append(base_name if occurrence == 1 else f"{base_name} ({occurrence})")

    data_rows = [row + [""] * (len(columns) - len(row)) for row in rows[1:]]
    if not data_rows:
        raise ValueError("The CSV file has headers but no data rows.")
    return columns, data_rows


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
    request.session.pop(SESSION_RESUME_STATE_KEY, None)
    request.session[SESSION_PROMPTS_KEY] = prompts
    request.session[SESSION_PROMPT_INDEX_KEY] = 0
    request.session[SESSION_PROMPT_FILE_KEY] = filename
    request.session[SESSION_PROMPT_SET_ID_KEY] = uuid4().hex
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
    prompt_set_id = request.session.get(SESSION_PROMPT_SET_ID_KEY)
    if not isinstance(prompt_set_id, str) or not prompt_set_id:
        prompt_set_id = uuid4().hex
        request.session[SESSION_PROMPT_SET_ID_KEY] = prompt_set_id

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
        "prompt_set_id": prompt_set_id,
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


def read_recording_rows():
    ensure_csv_header()
    with CSV_PATH.open("r", encoding="utf-8", newline="") as csv_file:
        reader = csv.DictReader(csv_file)
        return [
            {
                "prompt": (row.get("prompt") or "").strip(),
                "audio_filename": (row.get("audio_filename") or "").strip(),
            }
            for row in reader
            if (row.get("audio_filename") or "").strip()
        ]


def write_recording_rows(rows):
    CSV_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary_csv = CSV_PATH.with_suffix(".tmp")
    with temporary_csv.open("w", encoding="utf-8", newline="") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=["prompt", "audio_filename"])
        writer.writeheader()
        writer.writerows(rows)
    os.replace(temporary_csv, CSV_PATH)


def safe_recording_path(relative_path):
    normalized = relative_path.replace("\\", "/")
    path = PurePosixPath(normalized)
    if path.parent != PurePosixPath("recordings") or path.name != path.name.strip():
        return None
    return RECORDINGS_DIR / path.name


def recording_entry(row, include_duration=False):
    relative_path = row["audio_filename"]
    file_path = safe_recording_path(relative_path)
    filename = PurePosixPath(relative_path.replace("\\", "/")).name
    extension = os.path.splitext(filename)[1].lower()
    exists = bool(file_path and file_path.is_file())
    if not exists:
        status = "missing"
    elif extension == ".wav":
        status = "ready"
    else:
        status = "legacy"

    duration = None
    if include_duration and exists and extension == ".wav":
        try:
            with wave.open(str(file_path), "rb") as wav_file:
                duration = wav_file.getnframes() / wav_file.getframerate()
        except (EOFError, wave.Error, ZeroDivisionError):
            status = "invalid"

    return {
        **row,
        "filename": filename,
        "format": extension.lstrip(".").upper() or "Unknown",
        "exists": exists,
        "status": status,
        "duration": duration,
        "size": file_path.stat().st_size if exists else None,
    }


def find_recording_row(filename):
    if not filename or PurePosixPath(filename).name != filename:
        raise Http404("Recording not found")
    for row in read_recording_rows():
        if PurePosixPath(row["audio_filename"].replace("\\", "/")).name == filename:
            return row
    raise Http404("Recording not found")


def forget_recordings_in_session(request, deleted_paths):
    recordings = request.session.get(SESSION_RECORDINGS_KEY)
    if isinstance(recordings, dict):
        request.session[SESSION_RECORDINGS_KEY] = {
            key: value for key, value in recordings.items() if value not in deleted_paths
        }

    resume_state = request.session.get(SESSION_RESUME_STATE_KEY)
    if isinstance(resume_state, dict):
        resumed_recordings = resume_state.get(SESSION_RECORDINGS_KEY)
        if isinstance(resumed_recordings, dict):
            resume_state[SESSION_RECORDINGS_KEY] = {
                key: value
                for key, value in resumed_recordings.items()
                if value not in deleted_paths
            }
            request.session[SESSION_RESUME_STATE_KEY] = resume_state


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
    extension = os.path.splitext(upload.name)[1].lower()
    if extension not in {".txt", ".csv"}:
        return JsonResponse({"error": "The prompt file must be .txt or .csv."}, status=400)
    if upload.size > MAX_PROMPT_FILE_SIZE:
        return JsonResponse({"error": "The prompt file must be 50 MB or smaller."}, status=400)

    try:
        content = upload.read().decode("utf-8-sig")
    except UnicodeDecodeError:
        return JsonResponse({"error": "Save the text file with UTF-8 encoding."}, status=400)

    if extension == ".csv":
        try:
            columns, rows = parse_csv_for_preview(content)
        except ValueError as error:
            return JsonResponse({"error": str(error)}, status=400)

        request.session[SESSION_PENDING_CSV_KEY] = {
            "filename": upload.name,
            "columns": columns,
            "rows": rows,
        }
        preview_rows = [
            [value[:160] + ("…" if len(value) > 160 else "") for value in row]
            for row in rows[:CSV_PREVIEW_ROWS]
        ]
        return JsonResponse(
            {
                "requires_column_selection": True,
                "filename": upload.name,
                "columns": columns,
                "preview_rows": preview_rows,
                "row_count": len(rows),
            }
        )

    prompts = parse_prompts(content)
    if not prompts:
        return JsonResponse({"error": "The text file has no non-empty prompts."}, status=400)
    request.session.pop(SESSION_PENDING_CSV_KEY, None)
    set_prompt_session(request, prompts, upload.name)
    return JsonResponse(get_prompt_state(request))


@require_http_methods(["POST"])
def select_csv_prompt_column(request):
    pending_csv = request.session.get(SESSION_PENDING_CSV_KEY)
    if not isinstance(pending_csv, dict):
        return JsonResponse({"error": "Import a CSV file first."}, status=409)

    try:
        column_index = int(request.POST.get("column_index", ""))
    except ValueError:
        return JsonResponse({"error": "Choose a valid CSV column."}, status=400)

    columns = pending_csv.get("columns", [])
    rows = pending_csv.get("rows", [])
    if not 0 <= column_index < len(columns):
        return JsonResponse({"error": "Choose a valid CSV column."}, status=400)

    prompts = [
        row[column_index].strip()
        for row in rows
        if column_index < len(row) and row[column_index].strip()
    ]
    if not prompts:
        return JsonResponse({"error": "The selected column has no prompt text."}, status=400)

    filename = pending_csv.get("filename", "Imported CSV")
    source_name = f"{filename} · {columns[column_index]}"
    request.session.pop(SESSION_PENDING_CSV_KEY, None)
    set_prompt_session(request, prompts, source_name)
    return JsonResponse(get_prompt_state(request))


@require_http_methods(["POST"])
def save_recording_view(request):
    submitted_prompt = request.POST.get("prompt", "")
    upload = request.FILES.get("audio")
    if upload is None:
        return JsonResponse({"error": "Missing audio."}, status=400)

    state = get_prompt_state(request)
    if state["complete"]:
        return JsonResponse(
            {
                "error": "All prompts are already complete.",
                "prompt_state": state,
            },
            status=409,
        )

    submitted_set_id = request.POST.get("prompt_set_id", "")
    submitted_index = request.POST.get("prompt_index", "")
    has_prompt_identity = bool(submitted_set_id or submitted_index)
    identity_matches = (
        submitted_set_id == state["prompt_set_id"]
        and submitted_index == str(state["index"])
    )
    normalized_submitted_prompt = unicodedata.normalize("NFC", submitted_prompt).strip()
    normalized_current_prompt = unicodedata.normalize("NFC", state["prompt"]).strip()
    legacy_prompt_matches = (
        not has_prompt_identity
        and normalized_submitted_prompt
        and normalized_submitted_prompt == normalized_current_prompt
    )
    if not identity_matches and not legacy_prompt_matches:
        return JsonResponse(
            {
                "error": "The prompt session changed. The recorder has been refreshed.",
                "prompt_state": state,
            },
            status=409,
        )

    prompt_text = state["prompt"]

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
    resume_state = request.session.pop(SESSION_RESUME_STATE_KEY, None)
    returned_from_rerecord = isinstance(resume_state, dict)
    if returned_from_rerecord:
        resumed_recordings = resume_state.get(SESSION_RECORDINGS_KEY)
        if isinstance(resumed_recordings, dict) and old_filename:
            resume_state[SESSION_RECORDINGS_KEY] = {
                key: filename if value == old_filename else value
                for key, value in resumed_recordings.items()
            }
        for key in PROMPT_SESSION_KEYS:
            request.session.pop(key, None)
        for key, value in resume_state.items():
            if key in PROMPT_SESSION_KEYS:
                request.session[key] = value

    next_state = get_prompt_state(request)
    next_state["audio_filename"] = filename
    next_state["returned_from_rerecord"] = returned_from_rerecord
    return JsonResponse(next_state)


@require_http_methods(["GET"])
def recordings_panel(request):
    rows = read_recording_rows()
    entries = [recording_entry(row) for row in reversed(rows)]
    stats = {
        "total": len(entries),
        "wav": sum(entry["status"] == "ready" for entry in entries),
        "legacy": sum(entry["status"] == "legacy" for entry in entries),
        "missing": sum(not entry["exists"] for entry in entries),
    }

    search_query = request.GET.get("q", "").strip()
    if search_query:
        normalized_query = search_query.casefold()
        entries = [
            entry
            for entry in entries
            if normalized_query in entry["prompt"].casefold()
            or normalized_query in entry["filename"].casefold()
        ]

    paginator = Paginator(entries, RECORDINGS_PER_PAGE)
    page_obj = paginator.get_page(request.GET.get("page"))
    page_obj.object_list = [
        recording_entry(
            {
                "prompt": entry["prompt"],
                "audio_filename": entry["audio_filename"],
            },
            include_duration=True,
        )
        for entry in page_obj.object_list
    ]
    try:
        deleted_count = max(0, int(request.GET.get("deleted_count", "0")))
    except ValueError:
        deleted_count = 0
    return render(
        request,
        "record/recordings.html",
        {
            "page_obj": page_obj,
            "stats": stats,
            "search_query": search_query,
            "deleted_count": deleted_count,
            "selection_required": request.GET.get("selection_required") == "1",
        },
    )


@require_http_methods(["GET"])
def recording_file(request, filename):
    row = find_recording_row(filename)
    file_path = safe_recording_path(row["audio_filename"])
    if file_path is None or not file_path.is_file():
        raise Http404("Recording file is missing")
    content_type = (
        "audio/webm"
        if filename.lower().endswith(".webm")
        else mimetypes.guess_type(filename)[0] or "application/octet-stream"
    )
    return FileResponse(
        file_path.open("rb"),
        content_type=content_type,
        as_attachment=request.GET.get("download") == "1",
        filename=filename,
    )


@require_http_methods(["POST"])
def delete_recording(request, filename):
    row_to_delete = find_recording_row(filename)
    rows = read_recording_rows()
    remaining_rows = [
        row for row in rows if row["audio_filename"] != row_to_delete["audio_filename"]
    ]
    write_recording_rows(remaining_rows)
    file_path = safe_recording_path(row_to_delete["audio_filename"])
    if file_path and file_path.is_file():
        file_path.unlink()
    forget_recordings_in_session(request, {row_to_delete["audio_filename"]})
    return redirect(f"{reverse('record:recordings_panel')}?deleted_count=1")


@require_http_methods(["POST"])
def bulk_delete_recordings(request):
    selected_filenames = {
        filename
        for filename in request.POST.getlist("filenames")
        if filename and PurePosixPath(filename).name == filename
    }
    if not selected_filenames:
        return redirect(
            f"{reverse('record:recordings_panel')}?selection_required=1"
        )

    rows = read_recording_rows()
    deleted_rows = [
        row
        for row in rows
        if PurePosixPath(row["audio_filename"].replace("\\", "/")).name
        in selected_filenames
    ]
    deleted_paths = {row["audio_filename"] for row in deleted_rows}
    if not deleted_paths:
        return redirect(
            f"{reverse('record:recordings_panel')}?selection_required=1"
        )

    write_recording_rows(
        [row for row in rows if row["audio_filename"] not in deleted_paths]
    )
    for row in deleted_rows:
        file_path = safe_recording_path(row["audio_filename"])
        if file_path and file_path.is_file():
            file_path.unlink()
    forget_recordings_in_session(request, deleted_paths)
    return redirect(
        f"{reverse('record:recordings_panel')}?deleted_count={len(deleted_rows)}"
    )


@require_http_methods(["POST"])
def rerecord_recording(request, filename):
    row = find_recording_row(filename)
    existing_resume_state = request.session.get(SESSION_RESUME_STATE_KEY)
    if isinstance(existing_resume_state, dict):
        resume_state = existing_resume_state
    else:
        resume_state = {
            key: request.session[key]
            for key in PROMPT_SESSION_KEYS
            if key in request.session
        }

    set_prompt_session(request, [row["prompt"]], f"Re-record · {filename}")
    request.session[SESSION_RECORDINGS_KEY] = {"0": row["audio_filename"]}
    request.session[SESSION_RESUME_STATE_KEY] = resume_state
    return redirect("record:page")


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
