from functools import wraps

from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.db import transaction
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect

from scholar_form.models import SelectionStageControl, UserInfo
from scholar_form.services.selection_stages import selection_application_for


STEP_ORDER = [
    UserInfo.SelectionStep.FORM,
    UserInfo.SelectionStep.TEST,
    UserInfo.SelectionStep.ML,
    UserInfo.SelectionStep.VIDEO,
    UserInfo.SelectionStep.INTERVIEW_PREP,
    UserInfo.SelectionStep.AFTER_INTERVIEW,
]


def step_index(step: str) -> int:
    return STEP_ORDER.index(step)


def require_test_writes_enabled(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if request.method != "POST":
            return view(request, *args, **kwargs)
        with transaction.atomic():
            if SelectionStageControl.lock().paused:
                return HttpResponse("Запись тестов приостановлена.", status=503)
            return view(request, *args, **kwargs)

    return wrapped


def require_selection_step(required_step):
    def decorator(view_func):
        @wraps(view_func)
        def _wrapped_view(request, *args, **kwargs):
            if not request.user.is_authenticated:
                if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                    return JsonResponse(
                        {
                            "ok": False,
                            "errors": {"non_field_errors": ["Требуется авторизация."]},
                        },
                        status=401,
                    )
                return redirect_to_login(request.get_full_path())

            application = selection_application_for(request, request.user)
            if (
                application is None
                or application.selection_step not in STEP_ORDER
                or step_index(required_step) > step_index(application.selection_step)
            ):
                messages.warning(request, "Сначала завершите предыдущий этап.")
                return redirect("form_step_entry")

            request.selection_application = application
            return view_func(request, *args, **kwargs)

        return _wrapped_view

    return decorator
