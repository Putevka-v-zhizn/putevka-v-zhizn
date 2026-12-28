from django.conf import settings
from django.http import Http404, HttpResponse, HttpResponseForbidden
from django.shortcuts import redirect
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET


@require_GET
@never_cache
def mailpit_auth(request):
    domain = settings.QA_ADMIN_DOMAIN
    if not domain or not request.is_secure() or request.get_host() != domain:
        raise Http404

    # Caddy forwards the original method while issuing a GET for authorization.
    method = request.headers.get("X-Forwarded-Method")
    origin = request.headers.get("Origin")
    if not method or (
        (origin is not None or method not in {"GET", "HEAD"})
        and origin != f"https://{domain}"
    ):
        return HttpResponseForbidden()

    user = request.user
    if not user.is_authenticated:
        return redirect(f"{reverse('admin:login')}?next=/mailpit/")
    if not (user.is_active and user.is_staff and user.is_superuser):
        return HttpResponseForbidden()
    return HttpResponse(status=204)
