from django.contrib import admin
from django.urls import path
from django.conf import settings
from django.conf.urls.static import static
from django.contrib.auth import views as auth_views
from monitoring import views

urlpatterns = [
    path('admin/', admin.site.urls),

    # Login / Logout
    path('login/', auth_views.LoginView.as_view(template_name="registration/login.html"), name="login"),
    path('logout/', auth_views.LogoutView.as_view(), name="logout"),

    # Dashboard + Violations
    path('', views.dashboard, name="dashboard"),
    path('dashboard/', views.dashboard, name="dashboard"),
    path('violations/', views.violations_list, name="violations"),

    # PDF Export
    path('violation/<int:pk>/pdf/', views.violation_pdf, name="violation_pdf"),

    # Camera Pages
    path('camera-A/', views.camera_a_page, name="camera_A"),
    path('camera-B/', views.camera_b_page, name="camera_B"),

    # API Endpoints
    path('api/captureA/', views.capture_a, name="capture_a"),
    path('api/captureB/', views.capture_b, name="capture_b"),
]

urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
