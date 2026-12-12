from django.urls import path

from . import views

app_name = "horses"

urlpatterns = [
    path("", views.horse_list, name="horse_list"),
    path("create/", views.horse_create, name="horse_create"),
    path("<int:pk>/", views.horse_detail, name="horse_detail"),
    path("<int:pk>/update/", views.horse_update, name="horse_update"),
    path("<int:pk>/delete/", views.horse_delete, name="horse_delete"),
    path("<int:pk>/update-pasture/", views.update_horse_pasture, name="update_horse_pasture"),
    path("<int:horse_pk>/farrier/create/", views.farrier_record_create, name="farrier_record_create"),
    path("farrier/<int:pk>/update/", views.farrier_record_update, name="farrier_record_update"),
    path("farrier/<int:pk>/delete/", views.farrier_record_delete, name="farrier_record_delete"),
    
    # Pastures & Kanban Board
    path("pastures/", views.pasture_board, name="pasture_board"),
    path("pastures/create/", views.pasture_create, name="pasture_create"),
    path("pastures/<int:pk>/update/", views.pasture_update, name="pasture_update"),
    path("pastures/<int:pk>/delete/", views.pasture_delete, name="pasture_delete"),
    
    # Saddles
    path("saddles/", views.saddle_list, name="saddle_list"),
    path("saddles/create/", views.saddle_create, name="saddle_create"),
    path("saddles/<int:pk>/", views.saddle_detail, name="saddle_detail"),
    path("saddles/<int:pk>/update/", views.saddle_update, name="saddle_update"),
    path("saddles/<int:pk>/delete/", views.saddle_delete, name="saddle_delete"),
    path("saddles/<int:saddle_pk>/maintenance/create/", views.saddle_maintenance_log_create, name="saddle_maintenance_log_create"),
    path("saddles/maintenance/<int:pk>/delete/", views.saddle_maintenance_log_delete, name="saddle_maintenance_log_delete"),
    
    # Medical History
    path("<int:horse_pk>/medical/create/", views.medical_record_create, name="medical_record_create"),
    path("medical/<int:pk>/", views.medical_record_detail, name="medical_record_detail"),
    path("medical/<int:pk>/update/", views.medical_record_update, name="medical_record_update"),
    path("medical/<int:pk>/delete/", views.medical_record_delete, name="medical_record_delete"),
    
    # Care Steps
    path("medical/<int:record_pk>/care/create/", views.care_step_create, name="care_step_create"),
    path("care/<int:pk>/update/", views.care_step_update, name="care_step_update"),
    path("care/<int:pk>/delete/", views.care_step_delete, name="care_step_delete"),
]