from django.urls import path
from . import views

urlpatterns = [
    path('', views.dashboard, name='dashboard'),
    path('trade/', views.trade_list, name='trade_list'),
    path('trade/create/', views.trade_create, name='trade_create'),
    path('trade/edit/<int:pk>/', views.trade_edit, name='trade_edit'),
    path('trade/delete/<int:pk>/', views.trade_delete, name='trade_delete'),
    path('category/create/', views.category_create, name='category_create'),
    path('category/list/', views.category_list, name='category_list'),
    path('category/edit/<int:pk>/', views.category_edit, name='category_edit'),
    path('category/delete/<int:pk>/', views.category_delete, name='category_delete'),
    path('asset/list/', views.asset_list, name='asset_list'),
    path('asset/create/', views.asset_create, name='asset_create'),
    path('asset/edit/<int:pk>/', views.asset_edit, name='asset_edit'),
    path('asset/delete/<int:pk>/', views.asset_delete, name='asset_delete'),
]
