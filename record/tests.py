import csv
import io
import math
import shutil
import tempfile
import wave
from array import array
import zipfile
from pathlib import Path
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from record.views import load_prompts


class RecordViewsTests(TestCase):
    def setUp(self):
        self.temp_dir = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def make_wav(self, duration=1.0, amplitude=0.2, sample_rate=16000):
        samples = array(
            "h",
            (
                int(amplitude * 32767 * math.sin(2 * math.pi * 440 * index / sample_rate))
                for index in range(int(duration * sample_rate))
            ),
        )
        output = io.BytesIO()
        with wave.open(output, "wb") as wav_file:
            wav_file.setnchannels(1)
            wav_file.setsampwidth(2)
            wav_file.setframerate(sample_rate)
            wav_file.writeframes(samples.tobytes())
        return output.getvalue()

    def import_prompts(self, content):
        prompt_file = SimpleUploadedFile(
            "prompts.txt", content.encode("utf-8"), content_type="text/plain"
        )
        return self.client.post(
            reverse("record:import_prompts"), {"prompt_file": prompt_file}
        )

    def test_record_page_renders_prompt(self):
        prompts_path = self.temp_dir / "prompts.txt"
        prompts_path.write_text("alpha beta gamma delta epsilon\n", encoding="utf-8")
        with patch("record.views.PROMPTS_PATH", prompts_path):
            response = self.client.get(reverse("record:page"))
        self.assertContains(response, "alpha beta")
        self.assertContains(response, 'id="promptText" lang="fa" dir="rtl"')
        self.assertContains(response, "Import TXT / CSV")
        self.assertContains(response, 'id="csvPreviewPanel"')
        self.assertContains(response, 'role="progressbar"')
        self.assertContains(response, 'id="waveform"')
        self.assertContains(response, "Re-record")

    def test_load_prompts_uses_non_empty_lines_and_preserves_commas(self):
        prompts_path = self.temp_dir / "prompts.txt"
        prompts_path.write_text(
            "first prompt, with a comma\n\nsecond prompt, also complete\n",
            encoding="utf-8",
        )

        with patch("record.views.PROMPTS_PATH", prompts_path):
            prompts = load_prompts()

        self.assertEqual(
            prompts,
            ["first prompt, with a comma", "second prompt, also complete"],
        )

    def test_save_recording_writes_csv_and_file(self):
        csv_path = self.temp_dir / "recordings.csv"
        recordings_dir = self.temp_dir / "recordings"
        audio = SimpleUploadedFile(
            "test.wav", self.make_wav(), content_type="audio/wav"
        )
        import_response = self.import_prompts("alpha beta\n")
        self.assertEqual(import_response.status_code, 200)

        with patch("record.views.CSV_PATH", csv_path), patch(
                "record.views.RECORDINGS_DIR", recordings_dir
        ):
            response = self.client.post(
                reverse("record:save"),
                {"prompt": "alpha beta", "audio": audio},
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        saved_name = payload["audio_filename"].split("/")[-1]
        self.assertTrue((recordings_dir / saved_name).exists())

        with csv_path.open("r", encoding="utf-8") as csv_file:
            rows = list(csv.reader(csv_file))
        self.assertEqual(rows[0], ["prompt", "audio_filename"])
        self.assertEqual(rows[1][0], "alpha beta")
        self.assertTrue(rows[1][1].endswith(".wav"))
        self.assertEqual(payload["completed"], 1)
        self.assertEqual(payload["remaining"], 0)
        self.assertTrue(payload["complete"])

    def test_prompt_identity_uses_server_text_and_stale_identity_resyncs(self):
        csv_path = self.temp_dir / "recordings.csv"
        recordings_dir = self.temp_dir / "recordings"
        first_state = self.import_prompts("canonical prompt\n").json()

        with patch("record.views.CSV_PATH", csv_path), patch(
            "record.views.RECORDINGS_DIR", recordings_dir
        ):
            save_response = self.client.post(
                reverse("record:save"),
                {
                    "prompt": "browser text changed unexpectedly",
                    "prompt_index": first_state["index"],
                    "prompt_set_id": first_state["prompt_set_id"],
                    "audio": SimpleUploadedFile(
                        "valid.wav", self.make_wav(), content_type="audio/wav"
                    ),
                },
            )

        self.assertEqual(save_response.status_code, 200)
        with csv_path.open("r", encoding="utf-8") as csv_file:
            rows = list(csv.reader(csv_file))
        self.assertEqual(rows[1][0], "canonical prompt")

        current_state = self.import_prompts("new prompt set\n").json()
        stale_response = self.client.post(
            reverse("record:save"),
            {
                "prompt": "canonical prompt",
                "prompt_index": first_state["index"],
                "prompt_set_id": first_state["prompt_set_id"],
                "audio": SimpleUploadedFile(
                    "stale.wav", self.make_wav(), content_type="audio/wav"
                ),
            },
        )

        self.assertEqual(stale_response.status_code, 409)
        conflict = stale_response.json()
        self.assertEqual(conflict["prompt_state"]["prompt"], "new prompt set")
        self.assertEqual(
            conflict["prompt_state"]["prompt_set_id"],
            current_state["prompt_set_id"],
        )

    def test_imported_prompts_keep_file_order(self):
        prompt_file = SimpleUploadedFile(
            "prompts.txt",
            "first prompt, complete\n\nsecond prompt.\n".encode("utf-8"),
            content_type="text/plain",
        )

        response = self.client.post(
            reverse("record:import_prompts"), {"prompt_file": prompt_file}
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["prompt"], "first prompt, complete")
        self.assertEqual(payload["completed"], 0)
        self.assertEqual(payload["remaining"], 2)
        self.assertEqual(payload["total"], 2)

        current_response = self.client.get(reverse("record:next"))
        self.assertEqual(current_response.json()["prompt"], "first prompt, complete")

    def test_csv_import_previews_columns_then_uses_selected_column(self):
        csv_file = SimpleUploadedFile(
            "dataset.csv",
            "id,text,speaker\n1,\"hello, world\",a\n2,second prompt,b\n".encode("utf-8"),
            content_type="text/csv",
        )

        preview_response = self.client.post(
            reverse("record:import_prompts"), {"prompt_file": csv_file}
        )

        self.assertEqual(preview_response.status_code, 200)
        preview = preview_response.json()
        self.assertTrue(preview["requires_column_selection"])
        self.assertEqual(preview["columns"], ["id", "text", "speaker"])
        self.assertEqual(preview["row_count"], 2)
        self.assertEqual(preview["preview_rows"][0][1], "hello, world")

        selection_response = self.client.post(
            reverse("record:select_csv_prompt_column"), {"column_index": 1}
        )

        self.assertEqual(selection_response.status_code, 200)
        selected = selection_response.json()
        self.assertEqual(selected["prompt"], "hello, world")
        self.assertEqual(selected["total"], 2)
        self.assertEqual(selected["filename"], "dataset.csv · text")

        self.client.post(reverse("record:skip_prompt"))
        self.assertEqual(
            self.client.get(reverse("record:next")).json()["prompt"],
            "second prompt",
        )

    def test_csv_import_rejects_an_empty_selected_column(self):
        csv_file = SimpleUploadedFile(
            "dataset.csv",
            "text,empty\nfirst,\nsecond,\n".encode("utf-8"),
            content_type="text/csv",
        )
        self.client.post(
            reverse("record:import_prompts"), {"prompt_file": csv_file}
        )

        response = self.client.post(
            reverse("record:select_csv_prompt_column"), {"column_index": 1}
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("no prompt text", response.json()["error"])

    def test_skip_and_previous_preserve_prompt_order(self):
        self.import_prompts("first\nsecond\nthird\n")

        skipped = self.client.post(reverse("record:skip_prompt")).json()
        self.assertEqual(skipped["prompt"], "second")
        self.assertEqual(skipped["skipped"], 1)
        self.assertEqual(skipped["remaining"], 2)

        previous = self.client.post(reverse("record:previous_prompt")).json()
        self.assertEqual(previous["prompt"], "first")
        self.assertEqual(previous["prompt_status"], "skipped")
        self.assertEqual(previous["current_number"], 1)

    def test_rejects_short_and_silent_wav_files(self):
        self.import_prompts("quality check\n")
        short_audio = SimpleUploadedFile(
            "short.wav", self.make_wav(duration=0.2), content_type="audio/wav"
        )
        short_response = self.client.post(
            reverse("record:save"),
            {"prompt": "quality check", "audio": short_audio},
        )
        self.assertEqual(short_response.status_code, 400)
        self.assertIn("at least", short_response.json()["error"])

        silent_audio = SimpleUploadedFile(
            "silent.wav",
            self.make_wav(duration=1.0, amplitude=0),
            content_type="audio/wav",
        )
        silent_response = self.client.post(
            reverse("record:save"),
            {"prompt": "quality check", "audio": silent_audio},
        )
        self.assertEqual(silent_response.status_code, 400)
        self.assertIn("silent", silent_response.json()["error"])

    def test_re_recording_a_completed_prompt_replaces_old_audio(self):
        csv_path = self.temp_dir / "recordings.csv"
        recordings_dir = self.temp_dir / "recordings"
        self.import_prompts("replace me\n")

        with patch("record.views.CSV_PATH", csv_path), patch(
            "record.views.RECORDINGS_DIR", recordings_dir
        ):
            first_response = self.client.post(
                reverse("record:save"),
                {
                    "prompt": "replace me",
                    "audio": SimpleUploadedFile(
                        "first.wav", self.make_wav(amplitude=0.1), content_type="audio/wav"
                    ),
                },
            )
            self.client.post(reverse("record:previous_prompt"))
            second_response = self.client.post(
                reverse("record:save"),
                {
                    "prompt": "replace me",
                    "audio": SimpleUploadedFile(
                        "second.wav", self.make_wav(amplitude=0.3), content_type="audio/wav"
                    ),
                },
            )

        self.assertEqual(first_response.status_code, 200)
        self.assertEqual(second_response.status_code, 200)
        self.assertEqual(len(list(recordings_dir.glob("*.wav"))), 1)
        with csv_path.open("r", encoding="utf-8") as csv_file:
            rows = list(csv.reader(csv_file))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1][1], second_response.json()["audio_filename"])

    def test_dataset_zip_downloads_csv_and_audio(self):
        csv_path = self.temp_dir / "recordings.csv"
        recordings_dir = self.temp_dir / "recordings"
        recordings_dir.mkdir(parents=True, exist_ok=True)
        (recordings_dir / "sample.webm").write_bytes(b"audio")
        with csv_path.open("w", encoding="utf-8", newline="") as csv_file:
            writer = csv.writer(csv_file)
            writer.writerow(["prompt", "audio_filename"])
            writer.writerow(["hello world", "recordings/sample.webm"])

        with patch("record.views.CSV_PATH", csv_path), patch(
            "record.views.RECORDINGS_DIR", recordings_dir
        ):
            response = self.client.get(reverse("record:dataset_zip"))

        self.assertEqual(response.status_code, 200)
        archive = zipfile.ZipFile(io.BytesIO(response.content))
        self.assertIn("recordings.csv", archive.namelist())
        self.assertIn("recordings/sample.webm", archive.namelist())

    def test_recordings_panel_lists_searches_and_streams_audio(self):
        csv_path = self.temp_dir / "recordings.csv"
        recordings_dir = self.temp_dir / "recordings"
        recordings_dir.mkdir(parents=True, exist_ok=True)
        filename = "sample.wav"
        (recordings_dir / filename).write_bytes(self.make_wav())
        with csv_path.open("w", encoding="utf-8", newline="") as csv_file:
            writer = csv.writer(csv_file)
            writer.writerow(["prompt", "audio_filename"])
            writer.writerow(["a searchable prompt", f"recordings/{filename}"])

        with patch("record.views.CSV_PATH", csv_path), patch(
            "record.views.RECORDINGS_DIR", recordings_dir
        ):
            panel_response = self.client.get(reverse("record:recordings_panel"))
            search_response = self.client.get(
                reverse("record:recordings_panel"), {"q": "searchable"}
            )
            empty_search_response = self.client.get(
                reverse("record:recordings_panel"), {"q": "not-found"}
            )
            file_response = self.client.get(
                reverse("record:recording_file", args=[filename])
            )

        self.assertContains(panel_response, "Recording library")
        self.assertContains(panel_response, "a searchable prompt")
        self.assertContains(panel_response, "1.0 sec")
        self.assertContains(search_response, "a searchable prompt")
        self.assertContains(empty_search_response, "No recordings match")
        self.assertEqual(file_response.status_code, 200)
        self.assertEqual(file_response["Content-Type"], "audio/x-wav")

    def test_recordings_panel_deletes_audio_and_csv_row(self):
        csv_path = self.temp_dir / "recordings.csv"
        recordings_dir = self.temp_dir / "recordings"
        recordings_dir.mkdir(parents=True, exist_ok=True)
        filename = "delete-me.wav"
        file_path = recordings_dir / filename
        file_path.write_bytes(self.make_wav())
        with csv_path.open("w", encoding="utf-8", newline="") as csv_file:
            writer = csv.writer(csv_file)
            writer.writerow(["prompt", "audio_filename"])
            writer.writerow(["delete me", f"recordings/{filename}"])

        with patch("record.views.CSV_PATH", csv_path), patch(
            "record.views.RECORDINGS_DIR", recordings_dir
        ):
            response = self.client.post(
                reverse("record:delete_recording", args=[filename])
            )

        self.assertEqual(response.status_code, 302)
        self.assertFalse(file_path.exists())
        with csv_path.open("r", encoding="utf-8") as csv_file:
            self.assertEqual(list(csv.reader(csv_file)), [["prompt", "audio_filename"]])

    def test_recordings_panel_bulk_deletes_only_selected_rows(self):
        csv_path = self.temp_dir / "recordings.csv"
        recordings_dir = self.temp_dir / "recordings"
        recordings_dir.mkdir(parents=True, exist_ok=True)
        filenames = ["first.wav", "keep.wav", "third.wav"]
        for filename in filenames:
            (recordings_dir / filename).write_bytes(self.make_wav())
        with csv_path.open("w", encoding="utf-8", newline="") as csv_file:
            writer = csv.writer(csv_file)
            writer.writerow(["prompt", "audio_filename"])
            for filename in filenames:
                writer.writerow([filename, f"recordings/{filename}"])

        with patch("record.views.CSV_PATH", csv_path), patch(
            "record.views.RECORDINGS_DIR", recordings_dir
        ):
            panel_response = self.client.get(reverse("record:recordings_panel"))
            response = self.client.post(
                reverse("record:bulk_delete_recordings"),
                {"filenames": ["first.wav", "third.wav", "not-referenced.wav"]},
            )

        self.assertContains(panel_response, "Select all on this page")
        self.assertContains(panel_response, 'class="recording-checkbox"', count=3)
        self.assertRedirects(
            response,
            f"{reverse('record:recordings_panel')}?deleted_count=2",
            fetch_redirect_response=False,
        )
        self.assertFalse((recordings_dir / "first.wav").exists())
        self.assertTrue((recordings_dir / "keep.wav").exists())
        self.assertFalse((recordings_dir / "third.wav").exists())
        with csv_path.open("r", encoding="utf-8") as csv_file:
            rows = list(csv.reader(csv_file))
        self.assertEqual(
            rows,
            [["prompt", "audio_filename"], ["keep.wav", "recordings/keep.wav"]],
        )

    def test_panel_rerecord_replaces_file_then_restores_prompt_progress(self):
        csv_path = self.temp_dir / "recordings.csv"
        recordings_dir = self.temp_dir / "recordings"
        recordings_dir.mkdir(parents=True, exist_ok=True)
        old_filename = "old.wav"
        (recordings_dir / old_filename).write_bytes(self.make_wav(amplitude=0.1))
        with csv_path.open("w", encoding="utf-8", newline="") as csv_file:
            writer = csv.writer(csv_file)
            writer.writerow(["prompt", "audio_filename"])
            writer.writerow(["old panel prompt", f"recordings/{old_filename}"])

        self.import_prompts("current first\ncurrent second\n")
        self.client.post(reverse("record:skip_prompt"))

        with patch("record.views.CSV_PATH", csv_path), patch(
            "record.views.RECORDINGS_DIR", recordings_dir
        ):
            rerecord_response = self.client.post(
                reverse("record:rerecord_recording", args=[old_filename])
            )
            recorder_response = self.client.get(reverse("record:page"))
            save_response = self.client.post(
                reverse("record:save"),
                {
                    "prompt": "old panel prompt",
                    "audio": SimpleUploadedFile(
                        "replacement.wav",
                        self.make_wav(amplitude=0.3),
                        content_type="audio/wav",
                    ),
                },
            )

        self.assertRedirects(rerecord_response, reverse("record:page"))
        self.assertContains(recorder_response, "old panel prompt")
        self.assertEqual(save_response.status_code, 200)
        payload = save_response.json()
        self.assertTrue(payload["returned_from_rerecord"])
        self.assertEqual(payload["prompt"], "current second")
        self.assertFalse((recordings_dir / old_filename).exists())
        self.assertEqual(len(list(recordings_dir.glob("*.wav"))), 1)
