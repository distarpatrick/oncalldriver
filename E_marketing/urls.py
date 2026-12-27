"""URL configuration for the On Call Driver project."""
import posixpath

from django.conf import settings
from django.contrib import admin
from django.http import Http404
from django.urls import include, path, re_path
from django.views.generic import RedirectView
from django.views.static import serve

from payment.services import FINANCE_ROLES


def media(request, path):
    """User uploads. Old payment receipts are only for finance staff."""
    path = posixpath.normpath(path.replace("\\", "/")).lstrip("/")
    if path.lower().split("/")[0] == "payments":
        user = request.user
        if not (user.is_authenticated and user.role in FINANCE_ROLES):
            raise Http404
    return serve(request, path, document_root=settings.MEDIA_ROOT)


urlpatterns = [
    path('payments/', include('payment.urls')),
    path('', include('homepage.urls')),
    path('accounts/login/', RedirectView.as_view(pattern_name='homepage:auth', query_string=True)),
    # Django built-in auth views (password reset, login/out helpers)
    path('accounts/', include('django.contrib.auth.urls')),
    path(settings.ADMIN_URL, admin.site.urls),
]

if settings.SERVE_MEDIA:
    # For larger sites move media to object storage and set DJANGO_SERVE_MEDIA=false.
    urlpatterns += [re_path(r'^media/(?P<path>.*)$', media)]
