from urllib.parse import urlencode

from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.urls import reverse

from config import BASE_URL
from core.models import Notification, UserNotification
from scholar_form.models import SelectionApplication, SelectionStageControl, SelectionStageEvent, UserInfo


Step = UserInfo.SelectionStep
STAGE_ROUTES = {
    Step.FORM: "apply",
    Step.TEST: "candidate_testing_list",
    Step.ML: "motivation_letter",
    Step.VIDEO: "my_video_page",
    Step.INTERVIEW_PREP: "preparation",
    Step.AFTER_INTERVIEW: "preparation",
}


class SelectionStagesPaused(Exception):
    pass


def selection_application_for(request, user):
    applications = user.selection_applications.filter(selection_id__isnull=False)
    application_id = request.POST.get("application_id") or request.GET.get("application_id")
    if application_id:
        try:
            application_id = int(application_id)
        except ValueError as exc:
            raise Http404 from exc
        if not 0 < application_id <= 2**63 - 1:
            raise Http404
        return get_object_or_404(applications, pk=application_id)
    return applications.filter(selection_id=SelectionApplication.SEASON_ID).first()


def application_url(route, application, **kwargs):
    return f"{reverse(route, kwargs=kwargs)}?{urlencode({'application_id': application.pk})}"


@transaction.atomic
def transition_application(application, new_step, actor, *, test=None, notification_message=None):
    control = SelectionStageControl.lock()
    if control.paused:
        raise SelectionStagesPaused

    application = SelectionApplication.objects.select_for_update().get(pk=application.pk)
    event = None
    old_step = application.selection_step
    requested_step = new_step
    if test is not None:
        test.selection_application = application
        test.save()
        if old_step != Step.FORM:
            new_step = old_step

    if old_step != new_step:
        application.selection_step = new_step
        application.save(update_fields=["selection_step"])
        event = SelectionStageEvent.objects.create(
            application=application, actor=actor, previous_step=old_step, new_step=new_step,
        )

    if event or test is not None:
        message = notification_message or f"Теперь ты на этапе отбора: {application.get_selection_step_display()}."
        url = application_url(STAGE_ROUTES[requested_step], application)
        notification = Notification.objects.create(
            message=f"{message}\nОтбор: {application.selection}\nСсылка: {BASE_URL.rstrip('/')}{url}",
            sender=actor,
        )
        UserNotification.objects.create(notification=notification, recipient_id=application.user_id)

    return event
