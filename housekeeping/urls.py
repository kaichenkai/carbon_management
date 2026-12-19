from django.urls import path
from . import views

urlpatterns = [
    # Dashboard
    path('', views.dashboard, name='housekeeping_dashboard'),
    path('export/', views.dashboard_export, name='housekeeping_dashboard_export'),

    # Coefficient library
    path('items/', views.item_list, name='housekeeping_item_list'),
    path('items/create/', views.item_create, name='housekeeping_item_create'),
    path('items/<int:pk>/edit/', views.item_edit, name='housekeeping_item_edit'),
    path('items/<int:pk>/toggle/', views.item_toggle, name='housekeeping_item_toggle'),
    path('items/export/', views.item_export, name='housekeeping_item_export'),
    path('items/template/', views.item_template, name='housekeeping_item_template'),
    path('items/import/', views.item_import, name='housekeeping_item_import'),

    # Room standard model
    path('room-models/', views.room_model, name='housekeeping_room_model'),
    path('room-models/cell/', views.room_model_cell_save, name='housekeeping_model_cell_save'),
    path('room-models/baselines.json', views.room_model_baselines_json, name='housekeeping_model_baselines'),

    # Monthly actual consumption
    path('monthly/', views.monthly, name='housekeeping_monthly'),
    path('monthly/record/add/', views.monthly_record_add, name='housekeeping_record_add'),
    path('monthly/batch/', views.monthly_batch, name='housekeeping_monthly_batch'),
    path('monthly/record/<int:pk>/delete/', views.monthly_record_delete, name='housekeeping_record_delete'),
    path('monthly/<int:pk>/confirm/', views.monthly_confirm, name='housekeeping_monthly_confirm'),
    path('monthly/<int:pk>/unconfirm/', views.monthly_unconfirm, name='housekeeping_monthly_unconfirm'),
    path('monthly/annual-export/', views.annual_export, name='housekeeping_annual_export'),
    path('monthly/template/', views.monthly_template, name='housekeeping_monthly_template'),
    path('monthly/import/', views.monthly_import, name='housekeeping_monthly_import'),
    path('monthly/<int:pk>/export/', views.monthly_export, name='housekeeping_monthly_export'),
]
