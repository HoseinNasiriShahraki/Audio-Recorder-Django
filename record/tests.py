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
        self.assertContains(response, "Import text file")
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
