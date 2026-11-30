from django.contrib import admin
from django.urls import path, include

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/", include("menu.urls")),
    path("api/", include("orders.urls")),
     path("api/", include("accounts.urls")),
     path("api/", include("pos.urls")),
     path("api/", include("inventory.urls")),
    path("api/cor/", include("cor.urls")),
    path("api/shangyaki/", include("shangyaki.urls")),
]
