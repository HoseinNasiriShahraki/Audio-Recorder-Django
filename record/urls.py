from django.urls import path

from . import views

app_name = "record"

urlpatterns = [
    path("", views.record_page, name="page"),
    path("next/", views.next_prompt, name="next"),
    path("prompts/import/", views.import_prompts, name="import_prompts"),
    path("save/", views.save_recording_view, name="save"),
    path("dataset.zip", views.dataset_zip, name="dataset_zip"),
]
