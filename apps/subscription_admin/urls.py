from django.urls import path

from . import views

urlpatterns = [
    path('staff/', views.StaffSubscriptionListView.as_view(), name='staff-subscription-list'),
    path('staff/bulk-archive/', views.StaffSubscriptionBulkArchiveView.as_view(),
         name='staff-subscription-bulk-archive'),
    path('staff/<str:plan>/<int:pk>/', views.StaffSubscriptionDetailView.as_view(), name='staff-subscription-detail'),
    path('staff/<str:plan>/<int:pk>/use-callout/', views.UseCalloutView.as_view(),
         name='staff-subscription-use-callout'),
    path('staff/<str:plan>/<int:pk>/callout-uses/<int:use_id>/undo/', views.UndoCalloutView.as_view(),
         name='staff-subscription-undo-callout'),
    path('staff/<str:plan>/<int:pk>/archive/', views.StaffSubscriptionArchiveView.as_view(),
         name='staff-subscription-archive'),
    path('staff/<str:plan>/<int:pk>/unarchive/', views.StaffSubscriptionUnarchiveView.as_view(),
         name='staff-subscription-unarchive'),
]
