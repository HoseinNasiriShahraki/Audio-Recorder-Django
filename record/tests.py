import csv
import io
import shutil
import tempfile
import zipfile
from pathlib import Path
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse


class RecordViewsTests(TestCase):
    def setUp(self):
        self.temp_dir = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_record_page_renders_prompt(self):
        with patch("record.views.get_prompt", return_value="alpha beta gamma delta epsilon"):
            response = self.client.get(reverse("record:page"))
        self.assertContains(response, "alpha beta")

    def test_save_recording_writes_csv_and_file(self):
        csv_path = self.temp_dir / "recordings.csv"
        recordings_dir = self.temp_dir / "recordings"
        audio = SimpleUploadedFile(
            "test.webm", b"fakeaudio", content_type="audio/webm")

        with patch("record.views.CSV_PATH", csv_path), patch(
                "record.views.RECORDINGS_DIR", recordings_dir
        ):
            response = self.client.post(
                reverse("record:save"),
                {"prompt": "alpha beta", "audio": audio},
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        saved_name = payload["filename"].split("/")[-1]
        self.assertTrue((recordings_dir / saved_name).exists())

        with csv_path.open("r", encoding="utf-8") as csv_file:
            rows = list(csv.reader(csv_file))
        self.assertEqual(rows[0], ["prompt", "audio_filename"])
        self.assertEqual(rows[1][0], "alpha beta")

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
