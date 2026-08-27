from django.urls import path

from . import views

app_name = "record"

urlpatterns = [
    path("", views.record_page, name="page"),
    path("next/", views.next_prompt, name="next"),
    path("prompts/previous/", views.previous_prompt, name="previous_prompt"),
    path("prompts/skip/", views.skip_prompt, name="skip_prompt"),
    path("prompts/import/", views.import_prompts, name="import_prompts"),
    path(
        "prompts/import/csv/select/",
        views.select_csv_prompt_column,
        name="select_csv_prompt_column",
    ),
    path("save/", views.save_recording_view, name="save"),
    path("recordings/", views.recordings_panel, name="recordings_panel"),
    path("recordings/delete-selected/", views.bulk_delete_recordings, name="bulk_delete_recordings"),
    path("recordings/<str:filename>/file/", views.recording_file, name="recording_file"),
    path("recordings/<str:filename>/delete/", views.delete_recording, name="delete_recording"),
    path("recordings/<str:filename>/re-record/", views.rerecord_recording, name="rerecord_recording"),
    path("dataset.zip", views.dataset_zip, name="dataset_zip"),
]
